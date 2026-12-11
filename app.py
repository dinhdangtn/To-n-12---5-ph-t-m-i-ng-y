from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, jsonify
)
import sqlite3
import os
import secrets
import random
import uuid
import html
import json
import logging
from functools import wraps
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse, urljoin

from tex_import import parse_ex_test, prepare_content

try:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.errors import UniqueViolation
except ImportError:
    psycopg = None
    dict_row = None

    class UniqueViolation(Exception):
        pass

try:
    from supabase import create_client
except ImportError:
    create_client = None


# =========================================================
# CẤU HÌNH
# =========================================================

BASE = os.path.dirname(__file__)

DB = os.environ.get(
    'TOAN12_DB_PATH',
    os.path.join(BASE, 'toan12.db')
)

DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()
SUPABASE_URL = os.environ.get('SUPABASE_URL', '').strip()
SUPABASE_SERVICE_ROLE_KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY', '').strip()
SUPABASE_BUCKET = os.environ.get('SUPABASE_STORAGE_BUCKET', 'question-images').strip()
SIGNED_URL_TTL = int(os.environ.get('SIGNED_URL_TTL', '86400'))

if os.environ.get('RENDER') and not DATABASE_URL:
    raise RuntimeError(
        'Thiếu DATABASE_URL trên Render. '
        'Hãy cấu hình PostgreSQL trước khi khởi động ứng dụng.'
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


# =========================================================
# SUPABASE STORAGE
# =========================================================

supabase_client = None

if SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY and create_client:
    try:
        supabase_client = create_client(
            SUPABASE_URL,
            SUPABASE_SERVICE_ROLE_KEY
        )
        app.logger.info('Supabase Storage client initialized.')
    except Exception:
        app.logger.exception('Không khởi tạo được Supabase Storage client.')
elif SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY:
    app.logger.warning(
        'Thiếu thư viện supabase hoặc thiếu một trong hai biến môi trường Storage.'
    )


def _signed_url_from_response(response):
    """Chuẩn hóa các dạng response signed URL của supabase-py."""
    value = None

    if isinstance(response, dict):
        value = (
            response.get('signedURL')
            or response.get('signedUrl')
            or response.get('signed_url')
            or response.get('signedURL'.lower())
        )
    else:
        value = (
            getattr(response, 'signed_url', None)
            or getattr(response, 'signedURL', None)
            or getattr(response, 'signedUrl', None)
        )
        if value is None and hasattr(response, 'model_dump'):
            try:
                data = response.model_dump()
                value = (
                    data.get('signedURL')
                    or data.get('signedUrl')
                    or data.get('signed_url')
                )
            except Exception:
                value = None

    if not value:
        return None

    value = str(value)
    if value.startswith('http://') or value.startswith('https://'):
        return value

    # Một số phiên bản SDK có thể trả về đường dẫn tương đối.
    storage_base = SUPABASE_URL.rstrip('/') + '/storage/v1/'
    return urljoin(storage_base, value.lstrip('/'))


def upload_png_asset(question_id, asset):
    """Upload PNG bytes to the private Supabase bucket and return its object path."""
    if supabase_client is None:
        raise RuntimeError(
            'Supabase Storage chưa được cấu hình. Kiểm tra SUPABASE_URL '
            'và SUPABASE_SERVICE_ROLE_KEY trên Render.'
        )

    png_bytes = asset.get('png_bytes')
    if not isinstance(png_bytes, (bytes, bytearray)) or not png_bytes:
        raise ValueError('Dữ liệu PNG không hợp lệ hoặc đang trống.')

    if not bytes(png_bytes).startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('Dữ liệu tải lên không phải ảnh PNG hợp lệ.')

    object_path = f'questions/{question_id}/{uuid.uuid4().hex}.png'

    supabase_client.storage.from_(SUPABASE_BUCKET).upload(
        object_path,
        bytes(png_bytes),
        {
            'content-type': 'image/png',
            'cache-control': '3600',
            'upsert': 'false',
        }
    )

    return object_path


def create_asset_signed_url(storage_path):
    if supabase_client is None:
        return None

    response = supabase_client.storage.from_(SUPABASE_BUCKET).create_signed_url(
        storage_path,
        SIGNED_URL_TTL
    )
    return _signed_url_from_response(response)


def remove_uploaded_objects(paths):
    """Best-effort cleanup if a database transaction fails after an upload."""
    if not paths or supabase_client is None:
        return
    try:
        supabase_client.storage.from_(SUPABASE_BUCKET).remove(paths)
    except Exception:
        app.logger.exception('Không xóa được các ảnh PNG tải lên dở dang.')


# =========================================================
# DATABASE CONNECTION
# =========================================================

class DBConnection:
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
                'Kiểm tra requirements.txt.'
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


# =========================================================
# DATABASE MIGRATIONS / ASSET TABLE
# =========================================================

def ensure_asset_schema(con):
    """Additive migration: preserve old question rows and add image metadata."""
    if con.is_postgres:
        con.execute(
            "ALTER TABLE questions ADD COLUMN IF NOT EXISTS "
            "source_tex TEXT NOT NULL DEFAULT ''"
        )

        con.execute('''
            CREATE TABLE IF NOT EXISTS question_assets (
                id BIGSERIAL PRIMARY KEY,
                question_id BIGINT NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
                marker TEXT NOT NULL,
                storage_path TEXT NOT NULL,
                field_name TEXT NOT NULL DEFAULT 'question',
                layout TEXT NOT NULL DEFAULT 'block',
                alt_text TEXT NOT NULL DEFAULT 'Hình minh họa',
                source_latex TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(question_id, marker)
            )
        ''')
    else:
        columns = {
            row['name']
            for row in con.execute('PRAGMA table_info(questions)').fetchall()
        }

        if 'source_tex' not in columns:
            con.execute(
                "ALTER TABLE questions ADD COLUMN "
                "source_tex TEXT NOT NULL DEFAULT ''"
            )

        con.execute('''
            CREATE TABLE IF NOT EXISTS question_assets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question_id INTEGER NOT NULL,
                marker TEXT NOT NULL,
                storage_path TEXT NOT NULL,
                field_name TEXT NOT NULL DEFAULT 'question',
                layout TEXT NOT NULL DEFAULT 'block',
                alt_text TEXT NOT NULL DEFAULT 'Hình minh họa',
                source_latex TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(question_id, marker),
                FOREIGN KEY(question_id) REFERENCES questions(id) ON DELETE CASCADE
            )
        ''')


def _row_to_dict(row):
    if row is None:
        return None
    return dict(row)


def _replace_asset_marker(value, marker, replacement):
    if value is None:
        return value
    return str(value).replace(marker, replacement)


def save_question_assets(con, question_id, question_data, uploaded_paths=None):
    """Upload assets, store object paths, and revert failed markers to original TeX."""
    uploaded_paths = uploaded_paths if uploaded_paths is not None else []
    assets = question_data.get('assets') or []
    field_keys = (
        'question', 'option_a', 'option_b', 'option_c', 'option_d', 'explanation'
    )
    rendered_fields = {key: question_data.get(key, '') or '' for key in field_keys}
    saved_count = 0
    warnings = []

    for asset in assets:
        marker = asset.get('marker', '')
        original_latex = asset.get('source_latex', '')
        if not marker:
            continue

        try:
            storage_path = upload_png_asset(question_id, asset)
            uploaded_paths.append(storage_path)

            con.execute(
                '''
                INSERT INTO question_assets(
                    question_id, marker, storage_path,
                    field_name, layout, alt_text, source_latex
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    question_id,
                    marker,
                    storage_path,
                    asset.get('field_name', 'question'),
                    asset.get('layout', 'block'),
                    asset.get('alt_text', 'Hình minh họa'),
                    original_latex,
                )
            )
            saved_count += 1

        except Exception as exc:
            app.logger.exception(
                'Không lưu được ảnh PNG cho câu hỏi id=%s', question_id
            )
            warnings.append(str(exc)[:250])
            # Do not leave an unresolved marker in the database.
            for key in field_keys:
                rendered_fields[key] = _replace_asset_marker(
                    rendered_fields[key], marker, original_latex
                )

    con.execute(
        '''
        UPDATE questions
        SET question=?, option_a=?, option_b=?, option_c=?, option_d=?, explanation=?
        WHERE id=?
        ''',
        (
            rendered_fields['question'],
            rendered_fields['option_a'],
            rendered_fields['option_b'],
            rendered_fields['option_c'],
            rendered_fields['option_d'],
            rendered_fields['explanation'],
            question_id,
        )
    )

    return saved_count, warnings


def insert_question_with_assets(con, topic_id, question_data, difficulty):
    """Insert one question, then upload and register all PNG assets it references."""
    uploaded_paths = []

    try:
        if con.is_postgres:
            cursor = con.execute(
                '''
                INSERT INTO questions(
                    topic_id, question,
                    option_a, option_b, option_c, option_d,
                    answer, explanation, difficulty, source_tex
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                ''',
                (
                    topic_id,
                    question_data.get('question', ''),
                    question_data.get('option_a', ''),
                    question_data.get('option_b', ''),
                    question_data.get('option_c', ''),
                    question_data.get('option_d', ''),
                    question_data.get('answer', ''),
                    question_data.get('explanation', ''),
                    difficulty,
                    question_data.get('source_tex', ''),
                )
            )
            question_id = cursor.fetchone()['id']
        else:
            cursor = con.execute(
                '''
                INSERT INTO questions(
                    topic_id, question,
                    option_a, option_b, option_c, option_d,
                    answer, explanation, difficulty, source_tex
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    topic_id,
                    question_data.get('question', ''),
                    question_data.get('option_a', ''),
                    question_data.get('option_b', ''),
                    question_data.get('option_c', ''),
                    question_data.get('option_d', ''),
                    question_data.get('answer', ''),
                    question_data.get('explanation', ''),
                    difficulty,
                    question_data.get('source_tex', ''),
                )
            )
            question_id = cursor.lastrowid

        saved_count, asset_warnings = save_question_assets(
            con,
            question_id,
            question_data,
            uploaded_paths
        )

        return question_id, saved_count, asset_warnings, uploaded_paths

    except Exception:
        remove_uploaded_objects(uploaded_paths)
        raise


def hydrate_questions(rows, con=None):
    """Convert DB rows to dicts and replace private-storage markers with signed img HTML."""
    if not rows:
        return []

    question_dicts = [_row_to_dict(row) for row in rows]
    ids = [row['id'] for row in question_dicts if row and row.get('id') is not None]
    if not ids:
        return question_dicts

    own_connection = con is None
    connection = con or db()
    try:
        placeholders = ','.join(['?'] * len(ids))
        asset_rows = connection.execute(
            f'''
            SELECT question_id, marker, storage_path, alt_text, source_latex
            FROM question_assets
            WHERE question_id IN ({placeholders})
            ''',
            tuple(ids)
        ).fetchall()

        assets_by_question = {}
        for asset_row in asset_rows:
            asset = _row_to_dict(asset_row)
            assets_by_question.setdefault(asset['question_id'], []).append(asset)

        fields = (
            'question', 'option_a', 'option_b', 'option_c', 'option_d', 'explanation'
        )

        for question in question_dicts:
            for asset in assets_by_question.get(question['id'], []):
                marker = asset['marker']
                signed_url = None
                try:
                    signed_url = create_asset_signed_url(asset['storage_path'])
                except Exception:
                    app.logger.exception(
                        'Không tạo được signed URL cho ảnh câu hỏi id=%s',
                        question['id']
                    )

                if signed_url:
                    safe_url = html.escape(signed_url, quote=True)
                    safe_alt = html.escape(asset.get('alt_text') or 'Hình minh họa', quote=True)
                    image_html = (
                        '<img src="' + safe_url + '" alt="' + safe_alt + '" '
                        'loading="lazy" decoding="async" '
                        'style="display:inline-block;max-width:100%;height:auto;'
                        'object-fit:contain;vertical-align:middle;">'
                    )
                    replacement = image_html
                else:
                    # If Storage is temporarily unavailable, display original LaTeX
                    # rather than exposing a broken marker/image URL.
                    replacement = asset.get('source_latex') or ''

                for field in fields:
                    question[field] = _replace_asset_marker(
                        question.get(field, ''), marker, replacement
                    )

            # Inline styles keep \immini responsive in every question field.
            for field in fields:
                question[field] = str(question.get(field, '')).replace(
                    '<div class="immini-layout">',
                    '<div class="immini-layout" style="display:flex;flex-wrap:wrap;'
                    'align-items:center;gap:16px;width:100%;">'
                ).replace(
                    '<div class="immini-text">',
                    '<div class="immini-text" style="flex:1 1 260px;min-width:0;">'
                ).replace(
                    '<div class="immini-figure">',
                    '<div class="immini-figure" style="flex:1 1 220px;'
                    'min-width:0;text-align:center;">'
                )
    finally:
        if own_connection:
            connection.close()

    return question_dicts


def hydrate_result_tuples(results, con=None):
    if not results:
        return []
    questions = [item[0] for item in results]
    hydrated = hydrate_questions(questions, con=con)
    by_id = {question['id']: question for question in hydrated}
    return [
        (by_id.get(_row_to_dict(original)['id'], _row_to_dict(original)), selected, correct)
        for original, selected, correct in results
    ]


# =========================================================
# KHỞI TẠO DATABASE
# =========================================================

def init_db():
    con = db()

    try:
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
                source_tex TEXT NOT NULL DEFAULT ''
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
                source_tex TEXT NOT NULL DEFAULT '',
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
            ''')

        ensure_asset_schema(con)

        # Tạo chuyên đề mặc định nếu chưa có
        if con.execute('SELECT COUNT(*) AS n FROM topics').fetchone()['n'] == 0:
            con.executemany(
                'INSERT INTO topics(name) VALUES (?)',
                [
                    ('Hàm số',),
                    ('Nguyên hàm – Tích phân',),
                    ('Oxyz',),
                    ('Xác suất',)
                ]
            )

        # Tạo học sinh mẫu nếu chưa có
        if con.execute('SELECT COUNT(*) AS n FROM students').fetchone()['n'] == 0:
            con.executemany(
                '''
                INSERT INTO students(code, name, class_name)
                VALUES (?, ?, ?)
                ''',
                [
                    ('T12C3-K7P4X9', 'Nguyễn Văn An', '12C3'),
                    ('T12C3-M2Q8L1', 'Trần Minh Bình', '12C3'),
                    ('T12C4-P4A7Z6', 'Lê Hoàng Chi', '12C4')
                ]
            )

        # Chỉ tạo câu mẫu nếu ngân hàng hoàn toàn trống.
        if con.execute('SELECT COUNT(*) AS n FROM questions').fetchone()['n'] == 0:
            topic_rows = con.execute('SELECT * FROM topics').fetchall()
            topic_map = {r['name']: r['id'] for r in topic_rows}

            qs = [
                (
                    topic_map['Hàm số'],
                    'Cho hàm số f(x)=x³−3x²+2. Số điểm cực trị của hàm số là?',
                    '0', '1', '2', '3', 'C',
                    "f'(x)=3x(x−2), có hai nghiệm phân biệt và đổi dấu qua mỗi nghiệm nên hàm số có 2 điểm cực trị.",
                    'Nhận biết'
                ),
                (
                    topic_map['Hàm số'],
                    'Giá trị nhỏ nhất của hàm số f(x)=x²−4x+5 trên R là?',
                    '0', '1', '2', '4', 'B',
                    'f(x)=(x−2)²+1 nên giá trị nhỏ nhất là 1.',
                    'Thông hiểu'
                ),
                (
                    topic_map['Nguyên hàm – Tích phân'],
                    'Một nguyên hàm của f(x)=2x+3 là?',
                    'x²+3x+C', '2x²+3x+C', 'x²+3+C', '2x+3x+C',
                    'A', '∫(2x+3)dx=x²+3x+C.', 'Nhận biết'
                ),
                (
                    topic_map['Nguyên hàm – Tích phân'],
                    'Tính ∫₀¹ 2x dx bằng?',
                    '0', '1', '2', '4', 'B',
                    'Nguyên hàm của 2x là x²; x²|₀¹=1.', 'Nhận biết'
                ),
                (
                    topic_map['Oxyz'],
                    'Trong không gian Oxyz, mặt phẳng x+2y−z+3=0 có một vectơ pháp tuyến là?',
                    '(1;2;−1)', '(1;−2;−1)', '(2;1;−1)', '(1;2;1)',
                    'A', 'Các hệ số của x,y,z tạo thành vectơ pháp tuyến (1;2;−1).',
                    'Nhận biết'
                ),
                (
                    topic_map['Xác suất'],
                    'Một hộp có 3 bi đỏ và 2 bi xanh. Lấy ngẫu nhiên 1 bi. Xác suất lấy được bi đỏ là?',
                    '2/5', '3/5', '1/2', '3/2', 'B',
                    'Có 3 kết quả đỏ trên tổng 5 viên bi nên xác suất là 3/5.',
                    'Nhận biết'
                )
            ]

            con.executemany(
                '''
                INSERT INTO questions(
                    topic_id, question,
                    option_a, option_b, option_c, option_d,
                    answer, explanation, difficulty
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                qs
            )

        con.commit()

    finally:
        con.close()


# =========================================================
# DECORATORS
# =========================================================

def student_required(f):
    @wraps(f)
    def w(*args, **kwargs):
        if 'student_id' not in session:
            return redirect(url_for('home'))
        return f(*args, **kwargs)
    return w


def teacher_required(f):
    @wraps(f)
    def w(*args, **kwargs):
        if not session.get('teacher'):
            return redirect(url_for('teacher_login'))
        return f(*args, **kwargs)
    return w


# =========================================================
# HEALTH CHECK
# =========================================================

@app.route('/health')
def health():
    try:
        con = db()
        con.execute('SELECT 1')
        con.close()
        return jsonify(status='ok', database='connected'), 200
    except Exception:
        app.logger.exception('Health check failed')
        return jsonify(status='error', database='unavailable'), 503


# =========================================================
# TRANG CHỦ / ĐĂNG NHẬP HỌC SINH
# =========================================================

@app.route('/')
def home():
    if session.get('student_id'):
        return redirect(url_for('student_home'))
    return render_template('login.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'GET':
        return redirect(url_for('home'))

    code = request.form.get('code', '').strip().upper()

    con = db()
    try:
        student = con.execute(
            '''
            SELECT *
            FROM students
            WHERE code=? AND active=1
            ''',
            (code,)
        ).fetchone()
    finally:
        con.close()

    if not student:
        flash('Mã học sinh không hợp lệ hoặc đã bị khóa.', 'error')
        return redirect(url_for('home'))

    session['student_id'] = student['id']
    session['student_name'] = student['name']
    session['class_name'] = student['class_name']

    return redirect(url_for('student_home'))


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('home'))


# =========================================================
# TRANG HỌC SINH
# =========================================================

@app.route('/student')
@student_required
def student_home():
    con = db()

    try:
        topics = con.execute(
            '''
            SELECT t.*, COUNT(q.id) AS n
            FROM topics t
            LEFT JOIN questions q ON q.topic_id=t.id
            GROUP BY t.id
            ORDER BY t.id
            '''
        ).fetchall()

        stats = con.execute(
            '''
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(is_correct), 0) AS correct
            FROM attempts
            WHERE student_id=?
            ''',
            (session['student_id'],)
        ).fetchone()

        wrong_count = con.execute(
            '''
            SELECT COUNT(DISTINCT question_id) AS n
            FROM attempts
            WHERE student_id=? AND is_correct=0
            ''',
            (session['student_id'],)
        ).fetchone()['n']

    finally:
        con.close()

    return render_template(
        'student_home.html',
        topics=topics,
        stats=stats,
        wrong=wrong_count
    )


# =========================================================
# LUYỆN TẬP THEO CHUYÊN ĐỀ
# =========================================================

@app.route('/practice/<int:topic_id>')
@student_required
def practice(topic_id):
    con = db()

    try:
        topic = con.execute(
            'SELECT * FROM topics WHERE id=?',
            (topic_id,)
        ).fetchone()

        if not topic:
            flash('Không tìm thấy chuyên đề.', 'error')
            return redirect(url_for('student_home'))

        question_rows = con.execute(
            '''
            SELECT *
            FROM questions
            WHERE topic_id=?
            ORDER BY RANDOM()
            LIMIT 10
            ''',
            (topic_id,)
        ).fetchall()
        questions = hydrate_questions(question_rows, con=con)

    finally:
        con.close()

    if not questions:
        flash('Chuyên đề này chưa có câu hỏi.', 'error')
        return redirect(url_for('student_home'))

    return render_template(
        'practice.html',
        topic=topic,
        questions=questions
    )


# =========================================================
# LUYỆN TẬP NGẪU NHIÊN
# =========================================================

@app.route('/practice-random')
@student_required
def practice_random():
    student_id = session['student_id']
    selected_topic_id = request.args.get('topic_id', '').strip()

    con = db()

    try:
        topics = con.execute(
            'SELECT id, name FROM topics ORDER BY id'
        ).fetchall()

        if not topics:
            flash('Chưa có chuyên đề nào.', 'error')
            return redirect(url_for('student_home'))

        attempted_rows = con.execute(
            '''
            SELECT DISTINCT question_id
            FROM attempts
            WHERE student_id=?
            ''',
            (student_id,)
        ).fetchall()

        attempted_ids = {row['question_id'] for row in attempted_rows}

        if selected_topic_id:
            try:
                selected_topic_id = int(selected_topic_id)
            except ValueError:
                flash('Chuyên đề không hợp lệ.', 'error')
                return redirect(url_for('student_home'))

            topic = con.execute(
                'SELECT id, name FROM topics WHERE id=?',
                (selected_topic_id,)
            ).fetchone()

            if not topic:
                flash('Không tìm thấy chuyên đề.', 'error')
                return redirect(url_for('student_home'))

            rows = con.execute(
                'SELECT * FROM questions WHERE topic_id=?',
                (selected_topic_id,)
            ).fetchall()

            unseen = [q for q in rows if q['id'] not in attempted_ids]
            seen = [q for q in rows if q['id'] in attempted_ids]

            random.shuffle(unseen)
            random.shuffle(seen)

            selected_questions = (unseen + seen)[:10]
            display_topic = {
                'id': topic['id'],
                'name': 'Luyện tập ngẫu nhiên - ' + topic['name']
            }

        else:
            topic_question_lists = []

            for topic in topics:
                rows = con.execute(
                    'SELECT * FROM questions WHERE topic_id=?',
                    (topic['id'],)
                ).fetchall()

                if rows:
                    unseen = [q for q in rows if q['id'] not in attempted_ids]
                    seen = [q for q in rows if q['id'] in attempted_ids]
                    random.shuffle(unseen)
                    random.shuffle(seen)

                    topic_question_lists.append({
                        'topic': topic,
                        'unseen': unseen,
                        'seen': seen
                    })

            if len(topic_question_lists) < 4:
                flash(
                    'Cần có câu hỏi ở ít nhất 4 chuyên đề để tạo đề kết hợp.',
                    'error'
                )
                return redirect(url_for('student_home'))

            chosen_topics = random.sample(topic_question_lists, 4)
            quotas = [3, 3, 2, 2]

            selected_questions = []
            used_ids = set()

            for item, quota in zip(chosen_topics, quotas):
                candidates = item['unseen'] + item['seen']
                picked_count = 0

                for question in candidates:
                    if question['id'] in used_ids:
                        continue

                    selected_questions.append(question)
                    used_ids.add(question['id'])
                    picked_count += 1

                    if picked_count >= quota:
                        break

            if len(selected_questions) < 10:
                remaining = []
                for item in chosen_topics:
                    remaining.extend(item['unseen'])
                    remaining.extend(item['seen'])

                random.shuffle(remaining)

                for question in remaining:
                    if question['id'] not in used_ids:
                        selected_questions.append(question)
                        used_ids.add(question['id'])

                    if len(selected_questions) >= 10:
                        break

            random.shuffle(selected_questions)

            display_topic = {
                'id': 0,
                'name': 'Luyện tập ngẫu nhiên - Kết hợp 4 chuyên đề'
            }

        questions = hydrate_questions(selected_questions, con=con)

    finally:
        con.close()

    if not questions:
        flash('Ngân hàng chưa có câu hỏi để luyện tập.', 'error')
        return redirect(url_for('student_home'))

    return render_template(
        'practice.html',
        topic=display_topic,
        questions=questions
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

    try:
        for qid in ids:
            question = con.execute(
                'SELECT * FROM questions WHERE id=?',
                (qid,)
            ).fetchone()

            selected = request.form.get('q_' + qid, '')

            if question:
                correct = int(selected == question['answer'])

                con.execute(
                    '''
                    INSERT INTO attempts(
                        student_id, question_id, selected, is_correct
                    )
                    VALUES (?, ?, ?, ?)
                    ''',
                    (
                        session['student_id'],
                        qid,
                        selected,
                        correct
                    )
                )

                results.append((question, selected, correct))

        results = hydrate_result_tuples(results, con=con)
        con.commit()

    except Exception:
        con.rollback()
        app.logger.exception('Lỗi khi lưu bài làm')
        flash('Không thể lưu kết quả. Vui lòng thử lại.', 'error')
        return redirect(url_for('student_home'))

    finally:
        con.close()

    return render_template('result.html', results=results)


# =========================================================
# CÂU SAI
# =========================================================

@app.route('/wrong')
@student_required
def wrong():
    con = db()

    try:
        rows = con.execute(
            '''
            SELECT q.*, MAX(a.created_at) AS last_time
            FROM questions q
            JOIN attempts a ON a.question_id=q.id
            WHERE a.student_id=? AND a.is_correct=0
            GROUP BY q.id
            ORDER BY last_time DESC
            ''',
            (session['student_id'],)
        ).fetchall()
        rows = hydrate_questions(rows, con=con)

    finally:
        con.close()

    return render_template('wrong.html', rows=rows)


# =========================================================
# ĐĂNG NHẬP GIÁO VIÊN
# =========================================================

@app.route('/teacher/login', methods=['GET', 'POST'])
def teacher_login():
    if request.method == 'POST':
        if request.form.get('password') == os.environ.get(
            'TEACHER_PASSWORD', 'admin123'
        ):
            session['teacher'] = True
            return redirect(url_for('dashboard'))

        flash('Mật khẩu không đúng.', 'error')

    return render_template('teacher_login.html')


# =========================================================
# DASHBOARD GIÁO VIÊN
# =========================================================

@app.route('/teacher')
@teacher_required
def dashboard():
    search = request.args.get('search', '').strip()
    topic_id = request.args.get('topic_id', '').strip()

    con = db()

    try:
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
            LEFT JOIN attempts a ON a.student_id=s.id
            GROUP BY s.id
            ORDER BY s.class_name, s.name
            '''
        ).fetchall()

        topics = con.execute(
            '''
            SELECT t.*, COUNT(q.id) AS n
            FROM topics t
            LEFT JOIN questions q ON q.topic_id=t.id
            GROUP BY t.id
            ORDER BY t.name
            '''
        ).fetchall()

        total_questions = con.execute(
            'SELECT COUNT(*) AS questions FROM questions'
        ).fetchone()['questions']

        sql = '''
            SELECT q.*, t.name AS topic_name
            FROM questions q
            LEFT JOIN topics t ON t.id=q.topic_id
            WHERE 1=1
        '''
        params = []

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
            params.extend([like] * 6)

        if topic_id:
            try:
                topic_id = int(topic_id)
                sql += ' AND q.topic_id=?'
                params.append(topic_id)
            except ValueError:
                topic_id = ''

        sql += ' ORDER BY q.id DESC'

        question_rows = con.execute(sql, tuple(params)).fetchall()
        questions = hydrate_questions(question_rows, con=con)

    finally:
        con.close()

    return render_template(
        'dashboard.html',
        students=students,
        topics=topics,
        total_questions=total_questions,
        questions=questions
    )


# =========================================================
# THÊM HỌC SINH
# =========================================================

@app.route('/teacher/students/add', methods=['POST'])
@teacher_required
def add_student():
    name = request.form.get('name', '').strip()
    class_name = request.form.get('class_name', '').strip()
    code = request.form.get('code', '').strip().upper()

    if not code:
        code = 'T' + secrets.token_hex(5).upper()

    if not name or not class_name:
        flash('Vui lòng nhập họ tên và lớp.', 'error')
        return redirect(url_for('dashboard'))

    con = db()

    try:
        con.execute(
            '''
            INSERT INTO students(code, name, class_name)
            VALUES (?, ?, ?)
            ''',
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


# =========================================================
# KHÓA / MỞ KHÓA HỌC SINH
# =========================================================

@app.route('/teacher/students/<int:sid>/toggle')
@teacher_required
def toggle_student(sid):
    con = db()

    try:
        con.execute(
            'UPDATE students SET active=1-active WHERE id=?',
            (sid,)
        )
        con.commit()
    finally:
        con.close()

    return redirect(url_for('dashboard'))


# =========================================================
# NHẬP NHIỀU FILE LATEX
# =========================================================

@app.route('/teacher/questions/import-tex', methods=['POST'])
@teacher_required
def import_tex_questions():
    uploads = request.files.getlist('tex_file')
    topic_id = request.form.get('topic_id', '').strip()
    difficulty = request.form.get('difficulty', 'Thông hiểu').strip()

    valid_uploads = [
        upload for upload in uploads
        if upload and upload.filename
        and upload.filename.lower().endswith('.tex')
    ]

    if not valid_uploads:
        flash('Vui lòng chọn ít nhất một file .tex.', 'error')
        return redirect(url_for('dashboard'))

    con = db()
    uploaded_paths_all = []

    try:
        topic = con.execute(
            'SELECT id FROM topics WHERE id=?',
            (topic_id,)
        ).fetchone()

        if not topic:
            flash('Vui lòng chọn chuyên đề hợp lệ.', 'error')
            return redirect(url_for('dashboard'))

        total_files = len(valid_uploads)
        success_files = 0
        total_questions = 0
        total_assets = 0
        file_errors = []
        question_errors = []

        for upload in valid_uploads:
            filename = upload.filename.strip()

            try:
                raw = upload.read().decode('utf-8-sig')
            except UnicodeDecodeError:
                file_errors.append(f'{filename}: không đọc được UTF-8.')
                continue

            try:
                parsed_questions, errors = parse_ex_test(raw)
            except Exception:
                app.logger.exception('Lỗi parse file %s', filename)
                file_errors.append(f'{filename}: lỗi cú pháp LaTeX.')
                continue

            if not parsed_questions:
                file_errors.append(f'{filename}: không tìm thấy câu hỏi.')
                continue

            file_inserted = 0

            for question_data in parsed_questions:
                try:
                    _, saved_assets, asset_warnings, uploaded_paths = insert_question_with_assets(
                        con,
                        topic_id,
                        question_data,
                        difficulty
                    )
                    uploaded_paths_all.extend(uploaded_paths)
                    file_inserted += 1
                    total_questions += 1
                    total_assets += saved_assets

                    for warning in asset_warnings:
                        question_errors.append(
                            f'{filename}: ảnh của một câu chưa lưu được; '
                            f'LaTeX gốc đã được giữ lại ({warning}).'
                        )

                except Exception:
                    app.logger.exception(
                        'Lỗi thêm câu hỏi từ file %s', filename
                    )
                    question_errors.append(
                        f'{filename}: không thể thêm một câu hỏi.'
                    )

            if file_inserted:
                success_files += 1

            if errors:
                for error in errors[:10]:
                    question_errors.append(f'{filename}: {error}')

        con.commit()

    except Exception:
        con.rollback()
        remove_uploaded_objects(uploaded_paths_all)
        app.logger.exception('Lỗi khi nhập nhiều file LaTeX')
        flash('Có lỗi hệ thống khi nhập file. Hãy kiểm tra Render Logs.', 'error')
        return redirect(url_for('dashboard'))

    finally:
        con.close()

    if total_questions:
        message = (
            f'Đã nhập {total_questions} câu hỏi '
            f'từ {success_files}/{total_files} file .tex; '
            f'lưu được {total_assets} hình/bảng PNG.'
        )

        if file_errors:
            message += f' Có {len(file_errors)} file lỗi.'
        if question_errors:
            message += f' Có {len(question_errors)} cảnh báo.'

        flash(message, 'success')
    else:
        flash('Không nhập được câu hỏi nào. Hãy kiểm tra cú pháp file .tex.', 'error')

    if file_errors:
        app.logger.warning('Lỗi file LaTeX: %s', ' | '.join(file_errors))

    if question_errors:
        app.logger.warning('Cảnh báo câu hỏi LaTeX: %s', ' | '.join(question_errors))

    return redirect(url_for('dashboard'))


# =========================================================
# THÊM CÂU HỎI THỦ CÔNG
# =========================================================

@app.route('/teacher/questions/add', methods=['POST'])
@teacher_required
def add_question():
    field_keys = [
        'question', 'option_a', 'option_b', 'option_c', 'option_d', 'explanation'
    ]
    raw_fields = {
        key: request.form.get(key, '').strip()
        for key in field_keys
    }
    topic_id = request.form.get('topic_id', '').strip()
    answer = request.form.get('answer', '').strip().upper()
    difficulty = request.form.get('difficulty', 'Thông hiểu').strip()

    if not topic_id or not raw_fields['question'] or not all(
        raw_fields[key] for key in ('option_a', 'option_b', 'option_c', 'option_d')
    ) or answer not in ('A', 'B', 'C', 'D'):
        flash('Thiếu dữ liệu câu hỏi hoặc đáp án không hợp lệ.', 'error')
        return redirect(url_for('dashboard'))

    assets = []
    render_errors = []
    processed = {
        key: prepare_content(value, assets, render_errors, key)
        for key, value in raw_fields.items()
    }
    manual_data = {
        **processed,
        'answer': answer,
        'source_tex': json.dumps(raw_fields, ensure_ascii=False),
        'assets': assets,
    }

    con = db()
    uploaded_paths = []

    try:
        topic = con.execute(
            'SELECT id FROM topics WHERE id=?',
            (topic_id,)
        ).fetchone()
        if not topic:
            flash('Chuyên đề không hợp lệ.', 'error')
            return redirect(url_for('dashboard'))

        _, saved_assets, asset_warnings, uploaded_paths = insert_question_with_assets(
            con,
            topic_id,
            manual_data,
            difficulty
        )
        con.commit()

        message = f'Đã thêm câu hỏi; lưu được {saved_assets} hình/bảng PNG.'
        if render_errors or asset_warnings:
            message += ' Có nội dung hình/bảng cần kiểm tra trong Render Logs.'
            app.logger.warning(
                'Cảnh báo khi thêm câu hỏi thủ công: %s',
                ' | '.join(render_errors + asset_warnings)
            )
        flash(message, 'success')

    except Exception:
        con.rollback()
        remove_uploaded_objects(uploaded_paths)
        app.logger.exception('Lỗi thêm câu hỏi thủ công')
        flash('Không thể thêm câu hỏi. Hãy kiểm tra dữ liệu và Render Logs.', 'error')

    finally:
        con.close()

    return redirect(url_for('dashboard'))


# =========================================================
# ĐĂNG XUẤT GIÁO VIÊN
# =========================================================

@app.route('/teacher/logout')
def teacher_logout():
    session.pop('teacher', None)
    return redirect(url_for('teacher_login'))


# =========================================================
# KHỞI TẠO DATABASE
# =========================================================

try:
    init_db()
except Exception:
    app.logger.exception('Database initialization failed')
    if os.environ.get('RENDER'):
        raise


# =========================================================
# CHẠY LOCAL
# =========================================================

if __name__ == '__main__':
    app.run(
        host='0.0.0.0',
        port=int(os.environ.get('PORT', '5000')),
        debug=False
    )
