from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify
import sqlite3
import os
import secrets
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


# =========================================================
# CẤU HÌNH
# =========================================================

BASE = os.path.dirname(__file__)

DB = os.environ.get(
    'TOAN12_DB_PATH',
    os.path.join(BASE, 'toan12.db')
)

DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()

if os.environ.get('RENDER') and not DATABASE_URL:
    raise RuntimeError(
        'Thiếu DATABASE_URL trên Render. '
        'Hãy cấu hình PostgreSQL Supabase trước khi khởi động app '
        'để tránh lưu dữ liệu vào ổ đĩa tạm.'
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

    # Cho phép upload nhiều file .tex.
    # 8 MB là đủ cho nhiều file đề LaTeX thông thường.
    MAX_CONTENT_LENGTH=8 * 1024 * 1024,
)


# =========================================================
# DATABASE CONNECTION
# =========================================================

class DBConnection:
    """
    Wrapper nhỏ để dùng chung SQLite và PostgreSQL.
    """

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

        return self.raw.executemany(sql, params)

    def __getattr__(self, name):
        return getattr(self.raw, name)


def _postgres_url():
    """
    Chuẩn hóa DATABASE_URL cho PostgreSQL/Supabase.
    """

    url = DATABASE_URL

    if url.startswith('postgres://'):
        url = 'postgresql://' + url[len('postgres://'):]

    parsed = urlparse(url)

    query = dict(
        parse_qsl(
            parsed.query,
            keep_blank_values=True
        )
    )

    # Supabase yêu cầu TLS.
    query.setdefault('sslmode', 'require')

    return urlunparse(
        parsed._replace(
            query=urlencode(query)
        )
    )


def db():
    """
    Tạo kết nối database.
    """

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

        return DBConnection(
            raw,
            is_postgres=True
        )

    # SQLite chạy local
    raw = sqlite3.connect(
        DB,
        timeout=15
    )

    raw.row_factory = sqlite3.Row

    raw.execute(
        'PRAGMA foreign_keys = ON'
    )

    return DBConnection(
        raw,
        is_postgres=False
    )


# =========================================================
# KHỞI TẠO DATABASE
# =========================================================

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
          difficulty TEXT NOT NULL DEFAULT 'Thông hiểu'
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
        '''

        for statement in schema.split(';'):

            if statement.strip():
                con.execute(statement)

    else:

        con.executescript(
            '''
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
            '''
        )

    # -----------------------------------------------------
    # Tạo chuyên đề mẫu nếu database chưa có
    # -----------------------------------------------------

    if con.execute(
        'SELECT COUNT(*) AS n FROM topics'
    ).fetchone()['n'] == 0:

        con.executemany(
            'INSERT INTO topics(name) VALUES (?)',
            [
                ('Hàm số',),
                ('Nguyên hàm – Tích phân',),
                ('Oxyz',),
                ('Xác suất',)
            ]
        )

    # -----------------------------------------------------
    # Tạo học sinh mẫu nếu database chưa có
    # -----------------------------------------------------

    if con.execute(
        'SELECT COUNT(*) AS n FROM students'
    ).fetchone()['n'] == 0:

        con.executemany(
            '''
            INSERT INTO students(code,name,class_name)
            VALUES (?,?,?)
            ''',
            [
                (
                    'T12C3-K7P4X9',
                    'Nguyễn Văn An',
                    '12C3'
                ),
                (
                    'T12C3-M2Q8L1',
                    'Trần Minh Bình',
                    '12C3'
                ),
                (
                    'T12C4-P4A7Z6',
                    'Lê Hoàng Chi',
                    '12C4'
                )
            ]
        )

    # -----------------------------------------------------
    # Tạo câu hỏi mẫu nếu database chưa có
    # -----------------------------------------------------

    if con.execute(
        'SELECT COUNT(*) AS n FROM questions'
    ).fetchone()['n'] == 0:

        topics = {
            r['name']: r['id']
            for r in con.execute(
                'SELECT * FROM topics'
            )
        }

        qs = [

            (
                topics['Hàm số'],
                'Cho hàm số f(x)=x³−3x²+2. Số điểm cực trị của hàm số là?',
                '0',
                '1',
                '2',
                '3',
                'C',
                "f'(x)=3x(x−2), có hai nghiệm phân biệt và đổi dấu qua mỗi nghiệm nên hàm số có 2 điểm cực trị.",
                'Nhận biết'
            ),

            (
                topics['Hàm số'],
                'Giá trị nhỏ nhất của hàm số f(x)=x²−4x+5 trên R là?',
                '0',
                '1',
                '2',
                '4',
                'B',
                'f(x)=(x−2)²+1 nên giá trị nhỏ nhất là 1.',
                'Thông hiểu'
            ),

            (
                topics['Nguyên hàm – Tích phân'],
                'Một nguyên hàm của f(x)=2x+3 là?',
                'x²+3x+C',
                '2x²+3x+C',
                'x²+3+C',
                '2x+3x+C',
                'A',
                '∫(2x+3)dx=x²+3x+C.',
                'Nhận biết'
            ),

            (
                topics['Nguyên hàm – Tích phân'],
                'Tính ∫₀¹ 2x dx bằng?',
                '0',
                '1',
                '2',
                '4',
                'B',
                'Nguyên hàm của 2x là x²; x²|₀¹=1.',
                'Nhận biết'
            ),

            (
                topics['Oxyz'],
                'Trong không gian Oxyz, mặt phẳng x+2y−z+3=0 có một vectơ pháp tuyến là?',
                '(1;2;−1)',
                '(1;−2;−1)',
                '(2;1;−1)',
                '(1;2;1)',
                'A',
                'Các hệ số của x,y,z tạo thành vectơ pháp tuyến (1;2;−1).',
                'Nhận biết'
            ),

            (
                topics['Xác suất'],
                'Một hộp có 3 bi đỏ và 2 bi xanh. Lấy ngẫu nhiên 1 bi. Xác suất lấy được bi đỏ là?',
                '2/5',
                '3/5',
                '1/2',
                '3/2',
                'B',
                'Có 3 kết quả đỏ trên tổng 5 viên bi nên xác suất là 3/5.',
                'Nhận biết'
            )
        ]

        con.executemany(
            '''
            INSERT INTO questions(
                topic_id,
                question,
                option_a,
                option_b,
                option_c,
                option_d,
                answer,
                explanation,
                difficulty
            )
            VALUES (?,?,?,?,?,?,?,?,?)
            ''',
            qs
        )

    con.commit()
    con.close()


# =========================================================
# DECORATOR - HỌC SINH
# =========================================================

def student_required(f):

    @wraps(f)
    def w(*a, **kw):

        if 'student_id' not in session:
            return redirect(
                url_for('login')
            )

        return f(*a, **kw)

    return w


# =========================================================
# DECORATOR - GIÁO VIÊN
# =========================================================

def teacher_required(f):

    @wraps(f)
    def w(*a, **kw):

        if not session.get('teacher'):
            return redirect(
                url_for('teacher_login')
            )

        return f(*a, **kw)

    return w


# =========================================================
# HEALTH CHECK
# =========================================================

@app.route('/health')
def health():

    try:

        con = db()

        con.execute(
            'SELECT 1'
        )

        con.close()

        return jsonify(
            status='ok',
            database='connected'
        ), 200

    except Exception:

        app.logger.exception(
            'Health check failed'
        )

        return jsonify(
            status='error',
            database='unavailable'
        ), 503


# =========================================================
# TRANG CHỦ HỌC SINH
# =========================================================

@app.route('/')
def home():

    if session.get('student_id'):
        return redirect(
            url_for('student_home')
        )

    return render_template(
        'login.html'
    )


# =========================================================
# ĐĂNG NHẬP HỌC SINH
# =========================================================

@app.route('/login', methods=['GET', 'POST'])
def login():

    if request.method == 'GET':
        return redirect(
            url_for('home')
        )

    code = request.form.get(
        'code',
        ''
    ).strip().upper()

    con = db()

    s = con.execute(
        '''
        SELECT *
        FROM students
        WHERE code=?
          AND active=1
        ''',
        (code,)
    ).fetchone()

    con.close()

    if not s:

        flash(
            'Mã học sinh không hợp lệ hoặc đã bị khóa.',
            'error'
        )

        return redirect(
            url_for('home')
        )

    session['student_id'] = s['id']
    session['student_name'] = s['name']
    session['class_name'] = s['class_name']

    return redirect(
        url_for('student_home')
    )


# =========================================================
# ĐĂNG XUẤT HỌC SINH
# =========================================================

@app.route('/logout')
def logout():

    session.clear()

    return redirect(
        url_for('home')
    )


# =========================================================
# TRANG HỌC SINH
# =========================================================

@app.route('/student')
@student_required
def student_home():

    con = db()

    topics = con.execute(
        '''
        SELECT
            t.*,
            COUNT(q.id) AS n
        FROM topics t
        LEFT JOIN questions q
            ON q.topic_id=t.id
        GROUP BY t.id
        '''
    ).fetchall()

    stats = con.execute(
        '''
        SELECT
            COUNT(*) AS total,
            COALESCE(SUM(is_correct),0) AS correct
        FROM attempts
        WHERE student_id=?
        ''',
        (session['student_id'],)
    ).fetchone()

    wrong = con.execute(
        '''
        SELECT
            COUNT(DISTINCT question_id) AS n
        FROM attempts
        WHERE student_id=?
          AND is_correct=0
        ''',
        (session['student_id'],)
    ).fetchone()['n']

    con.close()

    return render_template(
        'student_home.html',
        topics=topics,
        stats=stats,
        wrong=wrong
    )


# =========================================================
# LUYỆN TẬP
# =========================================================

@app.route('/practice/<int:topic_id>')
@student_required
def practice(topic_id):

    con = db()

    topic = con.execute(
        '''
        SELECT *
        FROM topics
        WHERE id=?
        ''',
        (topic_id,)
    ).fetchone()

    qs = con.execute(
        '''
        SELECT *
        FROM questions
        WHERE topic_id=?
        ORDER BY RANDOM()
        LIMIT 10
        ''',
        (topic_id,)
    ).fetchall()

    con.close()

    if not qs:

        flash(
            'Chuyên đề này chưa có câu hỏi.',
            'error'
        )

        return redirect(
            url_for('student_home')
        )

    return render_template(
        'practice.html',
        topic=topic,
        questions=qs
    )


# =========================================================
# NỘP BÀI
# =========================================================

@app.route('/submit', methods=['POST'])
@student_required
def submit():

    ids = request.form.getlist('qid')

    con = db()

    results = []

    for qid in ids:

        q = con.execute(
            '''
            SELECT *
            FROM questions
            WHERE id=?
            ''',
            (qid,)
        ).fetchone()

        sel = request.form.get(
            'q_' + qid,
            ''
        )

        if q:

            ok = int(
                sel == q['answer']
            )

            con.execute(
                '''
                INSERT INTO attempts(
                    student_id,
                    question_id,
                    selected,
                    is_correct
                )
                VALUES(?,?,?,?)
                ''',
                (
                    session['student_id'],
                    qid,
                    sel,
                    ok
                )
            )

            results.append(
                (
                    q,
                    sel,
                    ok
                )
            )

    con.commit()
    con.close()

    return render_template(
        'result.html',
        results=results
    )


# =========================================================
# CÂU SAI
# =========================================================

@app.route('/wrong')
@student_required
def wrong():

    con = db()

    rows = con.execute(
        '''
        SELECT
            q.*,
            MAX(a.created_at) AS last_time
        FROM questions q
        JOIN attempts a
            ON a.question_id=q.id
        WHERE a.student_id=?
          AND a.is_correct=0
        GROUP BY q.id
        ORDER BY last_time DESC
        ''',
        (session['student_id'],)
    ).fetchall()

    con.close()

    return render_template(
        'wrong.html',
        rows=rows
    )


# =========================================================
# ĐĂNG NHẬP GIÁO VIÊN
# =========================================================

@app.route(
    '/teacher/login',
    methods=['GET', 'POST']
)
def teacher_login():

    if request.method == 'POST':

        if request.form.get(
            'password'
        ) == os.environ.get(
            'TEACHER_PASSWORD',
            'admin123'
        ):

            session['teacher'] = True

            return redirect(
                url_for('dashboard')
            )

        flash(
            'Mật khẩu không đúng.',
            'error'
        )

    return render_template(
        'teacher_login.html'
    )


# =========================================================
# DASHBOARD GIÁO VIÊN
# =========================================================

@app.route('/teacher')
@teacher_required
def dashboard():

    search = request.args.get(
        'search',
        ''
    ).strip()

    topic_id = request.args.get(
        'topic_id',
        ''
    ).strip()

    con = db()

    # -----------------------------------------------------
    # DANH SÁCH HỌC SINH
    # -----------------------------------------------------

    students = con.execute(
        '''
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
        LEFT JOIN attempts a
            ON a.student_id=s.id
        GROUP BY s.id
        ORDER BY s.class_name, s.name
        '''
    ).fetchall()

    # -----------------------------------------------------
    # DANH SÁCH CHUYÊN ĐỀ
    # -----------------------------------------------------

    topics = con.execute(
        '''
        SELECT
            t.*,
            COUNT(q.id) AS n
        FROM topics t
        LEFT JOIN questions q
            ON q.topic_id=t.id
        GROUP BY t.id
        ORDER BY t.name
        '''
    ).fetchall()

    # -----------------------------------------------------
    # TỔNG SỐ CÂU HỎI
    # -----------------------------------------------------

    totals = con.execute(
        '''
        SELECT COUNT(*) AS questions
        FROM questions
        '''
    ).fetchone()['questions']

    # -----------------------------------------------------
    # DANH SÁCH CÂU HỎI
    # -----------------------------------------------------

    sql = '''
        SELECT
            q.*,
            t.name AS topic_name
        FROM questions q
        LEFT JOIN topics t
            ON t.id=q.topic_id
        WHERE 1=1
    '''

    params = []

    # Tìm kiếm
    if search:

        like = f'%{search}%'

        sql += '''
            AND (
                q.question LIKE ?
                OR q.option_a LIKE ?
                OR q.option_b LIKE ?
                OR q.option_c LIKE ?
                OR q.option_d LIKE ?
                OR q.explanation LIKE ?
            )
        '''

        params.extend(
            [like] * 6
        )

    # Lọc chuyên đề
    if topic_id:

        try:

            int(topic_id)

            sql += '''
                AND q.topic_id=?
            '''

            params.append(
                topic_id
            )

        except ValueError:

            topic_id = ''

    sql += '''
        ORDER BY q.id DESC
    '''

    questions = con.execute(
        sql,
        tuple(params)
    ).fetchall()

    con.close()

    return render_template(
        'dashboard.html',
        students=students,
        topics=topics,
        total_questions=totals,
        questions=questions
    )


# =========================================================
# THÊM HỌC SINH
# =========================================================

@app.route(
    '/teacher/students/add',
    methods=['POST']
)
@teacher_required
def add_student():

    name = request.form.get(
        'name',
        ''
    ).strip()

    cls = request.form.get(
        'class_name',
        ''
    ).strip()

    code = request.form.get(
        'code',
        ''
    ).strip().upper()

    if not code:

        code = (
            'T' +
            secrets.token_hex(5).upper()
        )

    if not name or not cls:

        flash(
            'Vui lòng nhập họ tên và lớp.',
            'error'
        )

        return redirect(
            url_for('dashboard')
        )

    con = db()

    try:

        con.execute(
            '''
            INSERT INTO students(
                code,
                name,
                class_name
            )
            VALUES(?,?,?)
            ''',
            (
                code,
                name,
                cls
            )
        )

        con.commit()

        flash(
            'Đã thêm học sinh.',
            'success'
        )

    except (
        sqlite3.IntegrityError,
        UniqueViolation
    ):

        con.rollback()

        flash(
            'Mã học sinh đã tồn tại.',
            'error'
        )

    con.close()

    return redirect(
        url_for('dashboard')
    )


# =========================================================
# KHÓA / MỞ KHÓA HỌC SINH
# =========================================================

@app.route(
    '/teacher/students/<int:sid>/toggle'
)
@teacher_required
def toggle_student(sid):

    con = db()

    con.execute(
        '''
        UPDATE students
        SET active=1-active
        WHERE id=?
        ''',
        (sid,)
    )

    con.commit()
    con.close()

    return redirect(
        url_for('dashboard')
    )


# =========================================================
# NHẬP NHIỀU FILE LATEX
# =========================================================

@app.route(
    '/teacher/questions/import-tex',
    methods=['POST']
)
@teacher_required
def import_tex_questions():

    # -----------------------------------------------------
    # LẤY NHIỀU FILE
    # -----------------------------------------------------

    uploads = request.files.getlist(
        'tex_file'
    )

    topic_id = request.form.get(
        'topic_id',
        ''
    ).strip()

    difficulty = request.form.get(
        'difficulty',
        'Thông hiểu'
    ).strip()

    # -----------------------------------------------------
    # KIỂM TRA FILE
    # -----------------------------------------------------

    valid_uploads = [
        upload
        for upload in uploads
        if upload
        and upload.filename
        and upload.filename.lower().endswith('.tex')
    ]

    if not valid_uploads:

        flash(
            'Vui lòng chọn ít nhất một file có phần mở rộng .tex.',
            'error'
        )

        return redirect(
            url_for('dashboard')
        )

    # -----------------------------------------------------
    # KIỂM TRA CHUYÊN ĐỀ
    # -----------------------------------------------------

    con = db()

    topic = con.execute(
        '''
        SELECT id
        FROM topics
        WHERE id=?
        ''',
        (topic_id,)
    ).fetchone()

    if not topic:

        con.close()

        flash(
            'Vui lòng chọn chuyên đề hợp lệ.',
            'error'
        )

        return redirect(
            url_for('dashboard')
        )

    # -----------------------------------------------------
    # BIẾN THỐNG KÊ
    # -----------------------------------------------------

    total_files = len(valid_uploads)

    success_files = 0
    total_questions = 0

    file_errors = []
    question_errors = []

    # -----------------------------------------------------
    # XỬ LÝ TỪNG FILE
    # -----------------------------------------------------

    try:

        for upload in valid_uploads:

            filename = upload.filename.strip()

            # ---------------------------------------------
            # ĐỌC FILE
            # ---------------------------------------------

            try:

                raw = upload.read().decode(
                    'utf-8-sig'
                )

            except UnicodeDecodeError:

                file_errors.append(
                    f'{filename}: không đọc được UTF-8.'
                )

                continue

            # ---------------------------------------------
            # PARSE LATEX
            # ---------------------------------------------

            try:

                questions, errors = parse_ex_test(
                    raw
                )

            except Exception as exc:

                app.logger.exception(
                    'Lỗi parse file %s',
                    filename
                )

                file_errors.append(
                    f'{filename}: lỗi khi đọc cú pháp LaTeX.'
                )

                continue

            # ---------------------------------------------
            # FILE KHÔNG CÓ CÂU HỎI
            # ---------------------------------------------

            if not questions:

                detail = ''

                if errors:
                    detail = ' ' + ' '.join(
                        errors[:2]
                    )

                file_errors.append(
                    f'{filename}: không tìm thấy câu hỏi.{detail}'
                )

                continue

            # ---------------------------------------------
            # GHI CÂU HỎI VÀO DATABASE
            # ---------------------------------------------

            file_inserted = 0

            for q in questions:

                try:

                    con.execute(
                        '''
                        INSERT INTO questions(
                            topic_id,
                            question,
                            option_a,
                            option_b,
                            option_c,
                            option_d,
                            answer,
                            explanation,
                            difficulty
                        )
                        VALUES(?,?,?,?,?,?,?,?,?)
                        ''',
                        (
                            topic_id,
                            q['question'],
                            q['option_a'],
                            q['option_b'],
                            q['option_c'],
                            q['option_d'],
                            q['answer'],
                            q['explanation'],
                            difficulty
                        )
                    )

                    file_inserted += 1
                    total_questions += 1

                except Exception as exc:

                    app.logger.exception(
                        'Lỗi thêm câu hỏi từ file %s',
                        filename
                    )

                    question_errors.append(
                        f'{filename}: {str(exc)}'
                    )

            # ---------------------------------------------
            # FILE CÓ ÍT NHẤT 1 CÂU ĐƯỢC NHẬP
            # ---------------------------------------------

            if file_inserted > 0:

                success_files += 1

            # ---------------------------------------------
            # THÔNG BÁO LỖI PARSER
            # ---------------------------------------------

            if errors:

                for error in errors[:5]:

                    question_errors.append(
                        f'{filename}: {error}'
                    )

        # -------------------------------------------------
        # COMMIT TOÀN BỘ
        # -------------------------------------------------

        con.commit()

    except Exception:

        # Nếu có lỗi hệ thống bất ngờ:
        # không để dữ liệu nhập dở dang.
        con.rollback()

        app.logger.exception(
            'Lỗi khi nhập nhiều file .tex'
        )

        con.close()

        flash(
            'Có lỗi hệ thống khi nhập file. '
            'Dữ liệu nhập trong lần này đã được hoàn tác.',
            'error'
        )

        return redirect(
            url_for('dashboard')
        )

    con.close()

    # =====================================================
    # TẠO THÔNG BÁO KẾT QUẢ
    # =====================================================

    if total_questions > 0:

        message = (
            f'Đã nhập {total_questions} câu hỏi '
            f'từ {success_files}/{total_files} file .tex.'
        )

        if file_errors:

            message += (
                f' Có {len(file_errors)} file lỗi.'
            )

        if question_errors:

            message += (
                f' Có {len(question_errors)} cảnh báo/câu chưa nhập.'
            )

        flash(
            message,
            'success'
        )

    else:

        message = (
            f'Không nhập được câu hỏi nào '
            f'từ {total_files} file .tex.'
        )

        flash(
            message,
            'error'
        )

    # -----------------------------------------------------
    # GHI LOG CHI TIẾT RA SERVER LOG
    # Không hiển thị quá dài trên giao diện.
    # -----------------------------------------------------

    if file_errors:

        app.logger.warning(
            'Lỗi file LaTeX: %s',
            ' | '.join(file_errors)
        )

    if question_errors:

        app.logger.warning(
            'Lỗi câu hỏi LaTeX: %s',
            ' | '.join(question_errors)
        )

    return redirect(
        url_for('dashboard')
    )


# =========================================================
# THÊM CÂU HỎI THỦ CÔNG
# =========================================================

@app.route(
    '/teacher/questions/add',
    methods=['POST']
)
@teacher_required
def add_question():

    data = [
        request.form.get(
            k,
            ''
        ).strip()

        for k in [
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
    ]

    if not all(data[:7]):

        flash(
            'Thiếu dữ liệu câu hỏi.',
            'error'
        )

        return redirect(
            url_for('dashboard')
        )

    con = db()

    con.execute(
        '''
        INSERT INTO questions(
            topic_id,
            question,
            option_a,
            option_b,
            option_c,
            option_d,
            answer,
            explanation,
            difficulty
        )
        VALUES(?,?,?,?,?,?,?,?,?)
        ''',
        data
    )

    con.commit()
    con.close()

    flash(
        'Đã thêm câu hỏi.',
        'success'
    )

    return redirect(
        url_for('dashboard')
    )


# =========================================================
# ĐĂNG XUẤT GIÁO VIÊN
# =========================================================

@app.route('/teacher/logout')
def teacher_logout():

    session.pop(
        'teacher',
        None
    )

    return redirect(
        url_for('teacher_login')
    )


# =========================================================
# KHỞI TẠO DATABASE
# =========================================================
#
# Quan trọng với Gunicorn trên Render:
# init_db() phải được chạy ngay khi app được import.
# =========================================================

try:

    init_db()

except Exception:

    app.logger.exception(
        'Database initialization failed'
    )

    if os.environ.get('RENDER'):
        raise


# =========================================================
# CHẠY LOCAL
# =========================================================

if __name__ == '__main__':

    app.run(
        host='0.0.0.0',
        port=int(
            os.environ.get(
                'PORT',
                '5000'
            )
        ),
        debug=False
    )
