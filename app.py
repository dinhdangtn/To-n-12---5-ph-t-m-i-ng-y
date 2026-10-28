
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, jsonify
)
import sqlite3
import os
import secrets
import random
import re
from functools import wraps
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse

from tex_import import parse_ex_test

try:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.errors import UniqueViolation
except ImportError:
    psycopg = None
    dict_row = None

    class UniqueViolation(Exception):
        pass


BASE = os.path.dirname(__file__)
DB = os.environ.get(
    'TOAN12_DB_PATH',
    os.path.join(BASE, 'toan12.db')
)
DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()

if os.environ.get('RENDER') and not DATABASE_URL:
    raise RuntimeError(
        'Thiếu DATABASE_URL trên Render. '
        'Hãy cấu hình PostgreSQL Supabase trước khi khởi động app.'
    )


app = Flask(__name__)
app.secret_key = os.environ.get(
    'SECRET_KEY',
    'dev-only-change-this-secret'
)

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.environ.get('COOKIE_SECURE', '0') == '1',
    MAX_CONTENT_LENGTH=8 * 1024 * 1024,
)


class DBConnection:
    """Lớp kết nối tương thích SQLite và PostgreSQL."""

    def __init__(self, raw, is_postgres=False):
        self.raw = raw
        self.is_postgres = is_postgres

    def execute(self, sql, params=()):
        if self.is_postgres:
            sql = sql.replace('?', '%s')
        return self.raw.execute(sql, params)

    def executemany(self, sql, params):
        if self.is_postgres:
            sql = sql.replace('?', '%s')
            with self.raw.cursor() as cur:
                cur.executemany(sql, params)
        else:
            self.raw.executemany(sql, params)

    def __getattr__(self, name):
        return getattr(self.raw, name)


def _postgres_url():
    url = DATABASE_URL

    if url.startswith('postgres://'):
        url = 'postgresql://' + url[len('postgres://'):]

    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.setdefault('sslmode', 'require')

    return urlunparse(parsed._replace(query=urlencode(query)))


def db():
    if DATABASE_URL:
        if psycopg is None:
            raise RuntimeError(
                'Cần cài psycopg để kết nối PostgreSQL. '
                'Chạy pip install -r requirements.txt.'
            )

        raw = psycopg.connect(
            _postgres_url(),
            row_factory=dict_row,
            connect_timeout=10
        )

        return DBConnection(raw, is_postgres=True)

    raw = sqlite3.connect(DB, timeout=15)
    raw.row_factory = sqlite3.Row
    raw.execute('PRAGMA foreign_keys = ON')

    return DBConnection(raw, is_postgres=False)


def ensure_map_id_column(con):
    """Bổ sung cột map_id an toàn, không xóa dữ liệu cũ."""

    if con.is_postgres:
        con.execute("""
            ALTER TABLE questions
            ADD COLUMN IF NOT EXISTS map_id TEXT
        """)
    else:
        columns = [
            row['name']
            for row in con.execute(
                'PRAGMA table_info(questions)'
            ).fetchall()
        ]

        if 'map_id' not in columns:
            con.execute(
                'ALTER TABLE questions ADD COLUMN map_id TEXT'
            )


def extract_map_id(raw):
    """
    Đọc Map ID được đánh dấu trong file LaTeX.

    Ví dụ:
        [2D3Y-2]

    Chỉ chấp nhận một Map ID trong file.
    Không có mã hoặc có nhiều mã khác nhau thì báo lỗi.
    """

    # Mã gồm: chữ số + chữ + chữ số + chữ,
    # tùy chọn thêm hậu tố dạng bài như -2.
    pattern = re.compile(
        r'(?<![A-Za-z0-9])'
        r'\[(\d+[A-Za-z]\d+[A-Za-z](?:-\d+)?)\]'
        r'(?![A-Za-z0-9])'
    )

    found = pattern.findall(raw)
    unique_ids = list(dict.fromkeys(
        value.upper() for value in found
    ))

    if not unique_ids:
        raise ValueError(
            'Không tìm thấy Map ID trong file .tex. '
            'Hãy kiểm tra mã có dạng [2D3Y-2].'
        )

    if len(unique_ids) > 1:
        raise ValueError(
            'File .tex chứa nhiều Map ID khác nhau: '
            + ', '.join(unique_ids)
            + '. Mỗi file nhập phải sử dụng chung một Map ID.'
        )

    return unique_ids[0]


def init_db():
    con = db()

    if con.is_postgres:
        schema = '''
        CREATE TABLE IF NOT EXISTS students (
          id BIGSERIAL PRIMARY KEY,
          code TEXT UNIQUE NOT NULL,
          name TEXT NOT NULL,
          class_name TEXT NOT NULL,
          active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS topics (
          id BIGSERIAL PRIMARY KEY,
          name TEXT UNIQUE NOT NULL
        );

        CREATE TABLE IF NOT EXISTS questions (
          id BIGSERIAL PRIMARY KEY,
          topic_id BIGINT NOT NULL REFERENCES topics(id),
          question TEXT NOT NULL,
          option_a TEXT NOT NULL,
          option_b TEXT NOT NULL,
          option_c TEXT NOT NULL,
          option_d TEXT NOT NULL,
          answer TEXT NOT NULL CHECK(answer IN ('A','B','C','D')),
          explanation TEXT NOT NULL DEFAULT '',
          difficulty TEXT NOT NULL DEFAULT 'Thông hiểu',
          map_id TEXT
        );

        CREATE TABLE IF NOT EXISTS attempts (
          id BIGSERIAL PRIMARY KEY,
          student_id BIGINT NOT NULL REFERENCES students(id),
          question_id BIGINT NOT NULL REFERENCES questions(id),
          selected TEXT NOT NULL,
          is_correct INTEGER NOT NULL,
          created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS assignments (
          id BIGSERIAL PRIMARY KEY,
          title TEXT NOT NULL,
          topic_id BIGINT NOT NULL REFERENCES topics(id),
          question_count INTEGER NOT NULL DEFAULT 10,
          class_name TEXT NOT NULL,
          created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS random_practice_history (
          id BIGSERIAL PRIMARY KEY,
          student_id BIGINT NOT NULL REFERENCES students(id),
          question_id BIGINT NOT NULL REFERENCES questions(id),
          used_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(student_id, question_id)
        );
        '''

        for statement in schema.split(';'):
            if statement.strip():
                con.execute(statement)

    else:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS students (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          code TEXT UNIQUE NOT NULL,
          name TEXT NOT NULL,
          class_name TEXT NOT NULL,
          active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS topics (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          name TEXT UNIQUE NOT NULL
        );

        CREATE TABLE IF NOT EXISTS questions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          topic_id INTEGER NOT NULL,
          question TEXT NOT NULL,
          option_a TEXT NOT NULL,
          option_b TEXT NOT NULL,
          option_c TEXT NOT NULL,
          option_d TEXT NOT NULL,
          answer TEXT NOT NULL CHECK(answer IN ('A','B','C','D')),
          explanation TEXT NOT NULL DEFAULT '',
          difficulty TEXT NOT NULL DEFAULT 'Thông hiểu',
          map_id TEXT,
          FOREIGN KEY(topic_id) REFERENCES topics(id)
        );

        CREATE TABLE IF NOT EXISTS attempts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          student_id INTEGER NOT NULL,
          question_id INTEGER NOT NULL,
          selected TEXT NOT NULL,
          is_correct INTEGER NOT NULL,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(student_id) REFERENCES students(id),
          FOREIGN KEY(question_id) REFERENCES questions(id)
        );

        CREATE TABLE IF NOT EXISTS assignments (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          title TEXT NOT NULL,
          topic_id INTEGER NOT NULL,
          question_count INTEGER NOT NULL DEFAULT 10,
          class_name TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(topic_id) REFERENCES topics(id)
        );

        CREATE TABLE IF NOT EXISTS random_practice_history (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          student_id INTEGER NOT NULL,
          question_id INTEGER NOT NULL,
          used_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(student_id, question_id),
          FOREIGN KEY(student_id) REFERENCES students(id),
          FOREIGN KEY(question_id) REFERENCES questions(id)
        );
        ''')

    # Hỗ trợ cả cơ sở dữ liệu đã tồn tại từ phiên bản cũ.
    ensure_map_id_column(con)

    topic_count = con.execute(
        'SELECT COUNT(*) AS n FROM topics'
    ).fetchone()['n']

    if topic_count == 0:
        con.executemany(
            'INSERT INTO topics(name) VALUES (?)',
            [
                ('Hàm số',),
                ('Nguyên hàm – Tích phân',),
                ('Oxyz',),
                ('Xác suất',)
            ]
        )

    student_count = con.execute(
        'SELECT COUNT(*) AS n FROM students'
    ).fetchone()['n']

    if student_count == 0:
        con.executemany(
            'INSERT INTO students(code,name,class_name) VALUES (?,?,?)',
            [
                ('T12C3-K7P4X9', 'Nguyễn Văn An', '12C3'),
                ('T12C3-M2Q8L1', 'Trần Minh Bình', '12C3'),
                ('T12C4-P4A7Z6', 'Lê Hoàng Chi', '12C4')
            ]
        )

    question_count = con.execute(
        'SELECT COUNT(*) AS n FROM questions'
    ).fetchone()['n']

    if question_count == 0:
        topics = {
            r['name']: r['id']
            for r in con.execute('SELECT * FROM topics').fetchall()
        }

        questions = [
            (
                topics['Hàm số'],
                'Cho hàm số $f(x)=x^3-3x^2+2$. Số điểm cực trị của hàm số là?',
                '0', '1', '2', '3', 'C',
                "$f'(x)=3x(x-2)$, có hai nghiệm phân biệt và đổi dấu qua mỗi nghiệm nên hàm số có 2 điểm cực trị.",
                'Nhận biết'
            ),
            (
                topics['Hàm số'],
                'Giá trị nhỏ nhất của hàm số $f(x)=x^2-4x+5$ trên $\\mathbb{R}$ là?',
                '0', '1', '2', '4', 'B',
                '$f(x)=(x-2)^2+1$ nên giá trị nhỏ nhất là 1.',
                'Thông hiểu'
            ),
            (
                topics['Nguyên hàm – Tích phân'],
                'Một nguyên hàm của $f(x)=2x+3$ là?',
                '$x^2+3x+C$', '$2x^2+3x+C$', '$x^2+3+C$', '$2x+3x+C$', 'A',
                '$\\int(2x+3)\\,dx=x^2+3x+C$.',
                'Nhận biết'
            ),
            (
                topics['Nguyên hàm – Tích phân'],
                'Tính $\\int_0^1 2x\\,dx$ bằng?',
                '0', '1', '2', '4', 'B',
                'Nguyên hàm của $2x$ là $x^2$; $x^2\\big|_0^1=1$.',
                'Nhận biết'
            ),
            (
                topics['Oxyz'],
                'Trong không gian $Oxyz$, mặt phẳng $x+2y-z+3=0$ có một vectơ pháp tuyến là?',
                '$(1;2;-1)$', '$(1;-2;-1)$', '$(2;1;-1)$', '$(1;2;1)$', 'A',
                'Các hệ số của $x,y,z$ tạo thành vectơ pháp tuyến $(1;2;-1)$.',
                'Nhận biết'
            ),
            (
                topics['Xác suất'],
                'Một hộp có 3 bi đỏ và 2 bi xanh. Lấy ngẫu nhiên 1 bi. Xác suất lấy được bi đỏ là?',
                '$\\frac{2}{5}$', '$\\frac{3}{5}$', '$\\frac{1}{2}$', '$\\frac{3}{2}$', 'B',
                'Có 3 kết quả đỏ trên tổng 5 viên bi nên xác suất là $\\frac{3}{5}$.',
                'Nhận biết'
            )
        ]

        con.executemany(
            '''
            INSERT INTO questions(
                topic_id, question, option_a, option_b,
                option_c, option_d, answer, explanation, difficulty
            )
            VALUES (?,?,?,?,?,?,?,?,?)
            ''',
            questions
        )

    con.commit()
    con.close()


def student_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if 'student_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)

    return wrapper


def teacher_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get('teacher'):
            return redirect(url_for('teacher_login'))
        return f(*args, **kwargs)

    return wrapper


@app.route('/health')
def health():
    try:
        con = db()
        con.execute('SELECT 1')
        con.close()

        return jsonify(
            status='ok',
            database='connected'
        ), 200

    except Exception:
        app.logger.exception('Health check failed')

        return jsonify(
            status='error',
            database='unavailable'
        ), 503


@app.route('/')
def home():
    if session.get('student_id'):
        return redirect(url_for('student_home'))

    return render_template('login.html')


@app.route('/login', methods=['POST'])
def login():
    code = request.form.get('code', '').strip().upper()

    con = db()
    student = con.execute(
        'SELECT * FROM students WHERE code=? AND active=1',
        (code,)
    ).fetchone()
    con.close()

    if not student:
        flash(
            'Mã học sinh không hợp lệ hoặc đã bị khóa.',
            'error'
        )
        return redirect(url_for('home'))

    session['student_id'] = student['id']
    session['student_name'] = student['name']
    session['class_name'] = student['class_name']

    return redirect(url_for('student_home'))


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('home'))


@app.route('/student')
@student_required
def student_home():
    con = db()

    topics = con.execute('''
        SELECT t.*, COUNT(q.id) n
        FROM topics t
        LEFT JOIN questions q ON q.topic_id=t.id
        GROUP BY t.id
        ORDER BY t.name
    ''').fetchall()

    stats = con.execute('''
        SELECT
            COUNT(*) total,
            COALESCE(SUM(is_correct),0) correct
        FROM attempts
        WHERE student_id=?
    ''', (session['student_id'],)).fetchone()

    wrong_count = con.execute('''
        SELECT COUNT(DISTINCT question_id) n
        FROM attempts
        WHERE student_id=? AND is_correct=0
    ''', (session['student_id'],)).fetchone()['n']

    con.close()

    return render_template(
        'student_home.html',
        topics=topics,
        stats=stats,
        wrong=wrong_count
    )


@app.route('/practice/<int:topic_id>')
@student_required
def practice(topic_id):
    con = db()

    topic = con.execute(
        'SELECT * FROM topics WHERE id=?',
        (topic_id,)
    ).fetchone()

    if not topic:
        con.close()
        flash('Chủ đề không tồn tại.', 'error')
        return redirect(url_for('student_home'))

    questions = con.execute('''
        SELECT *
        FROM questions
        WHERE topic_id=?
        ORDER BY RANDOM()
        LIMIT 10
    ''', (topic_id,)).fetchall()

    con.close()

    if not questions:
        flash('Chuyên đề này chưa có câu hỏi.', 'error')
        return redirect(url_for('student_home'))

    return render_template(
        'practice.html',
        topic=topic,
        questions=questions
    )


@app.route('/practice-random', methods=['GET', 'POST'])
@student_required
def practice_random():
    con = db()
    student_id = session['student_id']

    topics = con.execute('''
        SELECT t.id, t.name, COUNT(q.id) AS question_count
        FROM topics t
        LEFT JOIN questions q ON q.topic_id=t.id
        GROUP BY t.id
        ORDER BY t.name
    ''').fetchall()

    if request.method == 'GET':
        con.close()
        return render_template(
            'practice_random_setup.html',
            topics=topics
        )

    mode = request.form.get('mode', 'single')

    if mode == 'single':
        try:
            topic_id = int(request.form.get('topic_id', ''))
        except (TypeError, ValueError):
            con.close()
            flash('Vui lòng chọn một chủ đề hợp lệ.', 'error')
            return redirect(url_for('practice_random'))

        topic = con.execute(
            'SELECT id, name FROM topics WHERE id=?',
            (topic_id,)
        ).fetchone()

        if not topic:
            con.close()
            flash('Chủ đề không tồn tại.', 'error')
            return redirect(url_for('practice_random'))

        questions = con.execute('''
            SELECT q.*
            FROM questions q
            WHERE q.topic_id=?
              AND NOT EXISTS (
                  SELECT 1
                  FROM random_practice_history h
                  WHERE h.student_id=?
                    AND h.question_id=q.id
              )
            ORDER BY RANDOM()
            LIMIT 10
        ''', (topic_id, student_id)).fetchall()

        if len(questions) < 10:
            con.close()
            flash(
                f'Chủ đề "{topic["name"]}" chỉ còn {len(questions)} '
                'câu chưa được luyện ngẫu nhiên. Cần ít nhất 10 câu '
                'chưa dùng để tạo đề mới mà không lặp lại.',
                'error'
            )
            return redirect(url_for('practice_random'))

        title = 'Luyện tập ngẫu nhiên – ' + topic['name']

    elif mode == 'four':
        if len(topics) != 4:
            con.close()
            flash(
                'Chế độ chia đều yêu cầu có đúng 4 chủ đề. '
                f'Hiện tại hệ thống có {len(topics)} chủ đề.',
                'error'
            )
            return redirect(url_for('practice_random'))

        counts = [3, 3, 2, 2]
        random.shuffle(counts)

        questions = []
        shortage = []

        for topic, count in zip(topics, counts):
            rows = con.execute('''
                SELECT q.*
                FROM questions q
                WHERE q.topic_id=?
                  AND NOT EXISTS (
                      SELECT 1
                      FROM random_practice_history h
                      WHERE h.student_id=?
                        AND h.question_id=q.id
                  )
                ORDER BY RANDOM()
                LIMIT ?
            ''', (topic['id'], student_id, count)).fetchall()

            if len(rows) < count:
                shortage.append(
                    f'{topic["name"]}: cần {count}, '
                    f'còn {len(rows)} câu chưa dùng'
                )

            questions.extend(rows)

        if shortage:
            con.close()
            flash(
                'Chưa đủ câu hỏi chưa sử dụng để tạo đề 4 chủ đề. '
                + '; '.join(shortage),
                'error'
            )
            return redirect(url_for('practice_random'))

        random.shuffle(questions)
        title = 'Luyện tập ngẫu nhiên – 4 chủ đề'

    else:
        con.close()
        flash('Chế độ luyện tập không hợp lệ.', 'error')
        return redirect(url_for('practice_random'))

    try:
        con.executemany(
            '''
            INSERT INTO random_practice_history(student_id, question_id)
            VALUES (?, ?)
            ''',
            [
                (student_id, q['id'])
                for q in questions
            ]
        )
        con.commit()

    except Exception:
        con.rollback()
        app.logger.exception(
            'Không thể lưu lịch sử luyện tập ngẫu nhiên'
        )
        con.close()
        flash('Không thể tạo đề lúc này. Vui lòng thử lại.', 'error')
        return redirect(url_for('practice_random'))

    con.close()

    topic_for_template = {
        'id': 0,
        'name': title
    }

    return render_template(
        'practice.html',
        topic=topic_for_template,
        questions=questions
    )


@app.route('/submit', methods=['POST'])
@student_required
def submit():
    question_ids = request.form.getlist('qid')

    con = db()
    results = []

    for question_id in question_ids:
        question = con.execute(
            'SELECT * FROM questions WHERE id=?',
            (question_id,)
        ).fetchone()

        selected = request.form.get('q_' + question_id, '')

        if question:
            correct = int(selected == question['answer'])

            con.execute('''
                INSERT INTO attempts(
                    student_id, question_id, selected, is_correct
                )
                VALUES(?,?,?,?)
            ''', (
                session['student_id'],
                question_id,
                selected,
                correct
            ))

            results.append((question, selected, correct))

    con.commit()
    con.close()

    return render_template('result.html', results=results)


@app.route('/wrong')
@student_required
def wrong():
    con = db()

    rows = con.execute('''
        SELECT q.*, MAX(a.created_at) last_time
        FROM questions q
        JOIN attempts a ON a.question_id=q.id
        WHERE a.student_id=? AND a.is_correct=0
        GROUP BY q.id
        ORDER BY last_time DESC
    ''', (session['student_id'],)).fetchall()

    con.close()

    return render_template('wrong.html', rows=rows)


@app.route('/teacher/login', methods=['GET', 'POST'])
def teacher_login():
    if request.method == 'POST':
        password = request.form.get('password')

        if password == os.environ.get('TEACHER_PASSWORD', 'admin123'):
            session['teacher'] = True
            return redirect(url_for('dashboard'))

        flash('Mật khẩu không đúng.', 'error')

    return render_template('teacher_login.html')


@app.route('/teacher')
@teacher_required
def dashboard():
    con = db()

    students = con.execute('''
        SELECT
            s.*,
            COUNT(a.id) AS attempts,
            COALESCE(
                ROUND(
                    100.0 * SUM(a.is_correct)
                    / NULLIF(COUNT(a.id), 0),
                    1
                ),
                0
            ) AS accuracy
        FROM students s
        LEFT JOIN attempts a ON a.student_id=s.id
        GROUP BY s.id
        ORDER BY s.class_name, s.name
    ''').fetchall()

    topics = con.execute('''
        SELECT t.*, COUNT(q.id) AS n
        FROM topics t
        LEFT JOIN questions q ON q.topic_id=t.id
        GROUP BY t.id
        ORDER BY t.name
    ''').fetchall()

    total_questions = con.execute(
        'SELECT COUNT(*) AS total FROM questions'
    ).fetchone()['total']

    search = request.args.get('search', '').strip()
    topic_id = request.args.get('topic_id', '').strip()

    sql = '''
        SELECT q.*, t.name AS topic_name
        FROM questions q
        LEFT JOIN topics t ON t.id=q.topic_id
        WHERE 1=1
    '''
    params = []

    if search:
        sql += '''
            AND (
                LOWER(q.question) LIKE LOWER(?)
                OR LOWER(q.option_a) LIKE LOWER(?)
                OR LOWER(q.option_b) LIKE LOWER(?)
                OR LOWER(q.option_c) LIKE LOWER(?)
                OR LOWER(q.option_d) LIKE LOWER(?)
                OR LOWER(COALESCE(q.map_id, '')) LIKE LOWER(?)
            )
        '''
        keyword = '%' + search + '%'
        params.extend([keyword] * 6)

    if topic_id:
        try:
            selected_topic_id = int(topic_id)
            sql += ' AND q.topic_id=?'
            params.append(selected_topic_id)
        except ValueError:
            topic_id = ''

    sql += ' ORDER BY q.id DESC'

    questions = con.execute(sql, tuple(params)).fetchall()
    con.close()

    return render_template(
        'dashboard.html',
        students=students,
        topics=topics,
        total_questions=total_questions,
        questions=questions,
        search=search,
        selected_topic_id=topic_id
    )


@app.route('/teacher/students/add', methods=['POST'])
@teacher_required
def add_student():
    name = request.form.get('name', '').strip()
    class_name = request.form.get('class_name', '').strip()
    code = (
        request.form.get('code', '').strip().upper()
        or ('T' + secrets.token_hex(5).upper())
    )

    if not name or not class_name:
        flash('Vui lòng nhập họ tên và lớp.', 'error')
        return redirect(url_for('dashboard'))

    con = db()

    try:
        con.execute(
            'INSERT INTO students(code,name,class_name) VALUES(?,?,?)',
            (code, name, class_name)
        )
        con.commit()
        flash('Đã thêm học sinh.', 'success')

    except (sqlite3.IntegrityError, UniqueViolation):
        con.rollback()
        flash('Mã học sinh đã tồn tại.', 'error')

    finally:
        con.close()

    return redirect(url_for('dashboard'))


@app.route('/teacher/students/<int:sid>/toggle')
@teacher_required
def toggle_student(sid):
    con = db()

    con.execute(
        'UPDATE students SET active=1-active WHERE id=?',
        (sid,)
    )

    con.commit()
    con.close()

    return redirect(url_for('dashboard'))


@app.route('/teacher/questions/import-tex', methods=['POST'])
@teacher_required
def import_tex_questions():
    upload = request.files.get('tex_file')
    topic_id = request.form.get('topic_id', '').strip()
    difficulty = request.form.get(
        'difficulty',
        'Thông hiểu'
    ).strip()

    if (
        not upload
        or not upload.filename
        or not upload.filename.lower().endswith('.tex')
    ):
        flash('Vui lòng chọn một file có phần mở rộng .tex.', 'error')
        return redirect(url_for('dashboard'))

    try:
        raw = upload.read().decode('utf-8-sig')
    except UnicodeDecodeError:
        flash(
            'Không đọc được file. Hãy lưu file .tex theo mã hóa UTF-8.',
            'error'
        )
        return redirect(url_for('dashboard'))

    # Đọc Map ID đã đánh dấu trong file LaTeX.
    try:
        map_id = extract_map_id(raw)
    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('dashboard'))

    questions, errors = parse_ex_test(raw)

    if not questions:
        message = 'Không nhập được câu hỏi. ' + ' '.join(errors[:3])
        flash(message, 'error')
        return redirect(url_for('dashboard'))

    con = db()

    topic = con.execute(
        'SELECT id FROM topics WHERE id=?',
        (topic_id,)
    ).fetchone()

    if not topic:
        con.close()
        flash('Vui lòng chọn chuyên đề hợp lệ.', 'error')
        return redirect(url_for('dashboard'))

    try:
        for question in questions:
            con.execute('''
                INSERT INTO questions(
                    topic_id, question, option_a, option_b,
                    option_c, option_d, answer, explanation,
                    difficulty, map_id
                )
                VALUES(?,?,?,?,?,?,?,?,?,?)
            ''', (
                topic_id,
                question['question'],
                question['option_a'],
                question['option_b'],
                question['option_c'],
                question['option_d'],
                question['answer'],
                question['explanation'],
                difficulty,
                map_id
            ))

        con.commit()

    except Exception:
        con.rollback()
        app.logger.exception('Không thể nhập câu hỏi từ LaTeX')
        flash(
            'Đã xảy ra lỗi khi lưu câu hỏi. Không hoàn tất đợt nhập này.',
            'error'
        )
        con.close()
        return redirect(url_for('dashboard'))

    con.close()

    message = (
        f'Đã nhập thành công {len(questions)} câu hỏi '
        f'với Map ID [{map_id}].'
    )

    if errors:
        message += (
            f' Có {len(errors)} lỗi cần kiểm tra trong file nguồn.'
        )

    flash(message, 'success' if not errors else 'error')

    return redirect(url_for('dashboard'))


@app.route('/teacher/questions/add', methods=['POST'])
@teacher_required
def add_question():
    keys = [
        'topic_id',
        'question',
        'option_a',
        'option_b',
        'option_c',
        'option_d',
        'answer',
        'explanation',
        'difficulty'
    ]

    data = [
        request.form.get(key, '').strip()
        for key in keys
    ]

    (
        topic_id, question, option_a, option_b,
        option_c, option_d, answer
    ) = data[:7]

    if not all(data[:7]):
        flash('Vui lòng điền đầy đủ câu hỏi và bốn phương án.', 'error')
        return redirect(url_for('dashboard'))

    if answer not in ('A', 'B', 'C', 'D'):
        flash('Đáp án đúng không hợp lệ.', 'error')
        return redirect(url_for('dashboard'))

    con = db()

    topic = con.execute(
        'SELECT id FROM topics WHERE id=?',
        (topic_id,)
    ).fetchone()

    if not topic:
        con.close()
        flash('Vui lòng chọn chuyên đề hợp lệ.', 'error')
        return redirect(url_for('dashboard'))

    try:
        con.execute('''
            INSERT INTO questions(
                topic_id, question, option_a, option_b,
                option_c, option_d, answer, explanation, difficulty
            )
            VALUES(?,?,?,?,?,?,?,?,?)
        ''', data)

        con.commit()
        flash('Đã thêm câu hỏi thành công.', 'success')

    except Exception:
        con.rollback()
        app.logger.exception('Không thể thêm câu hỏi')
        flash('Không thể lưu câu hỏi. Vui lòng kiểm tra dữ liệu.', 'error')

    finally:
        con.close()

    return redirect(url_for('dashboard'))


@app.route('/teacher/logout')
def teacher_logout():
    session.pop('teacher', None)
    return redirect(url_for('teacher_login'))


# Khởi tạo cơ sở dữ liệu khi ứng dụng được nạp,
# phù hợp cả môi trường chạy trực tiếp và máy chủ WSGI.
try:
    init_db()
except Exception:
    app.logger.exception('Không thể khởi tạo cơ sở dữ liệu')
    raise


if __name__ == '__main__':
    app.run(
        host='0.0.0.0',
        port=int(os.environ.get('PORT', '5000')),
        debug=False
    )
