from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, jsonify
)
import sqlite3
import os
import secrets
import random
import re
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



def ensure_subtopic_schema(con):
    """Additive migration for chapter -> lesson -> lesson item hierarchy."""
    if con.is_postgres:
        con.execute('''
            CREATE TABLE IF NOT EXISTS subtopics (
                id BIGSERIAL PRIMARY KEY,
                topic_id BIGINT NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(topic_id, name)
            )
        ''')
        con.execute("ALTER TABLE questions ADD COLUMN IF NOT EXISTS subtopic_id BIGINT REFERENCES subtopics(id) ON DELETE SET NULL")
        con.execute('''
            CREATE TABLE IF NOT EXISTS subtopic_items (
                id BIGSERIAL PRIMARY KEY,
                subtopic_id BIGINT NOT NULL REFERENCES subtopics(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(subtopic_id, name)
            )
        ''')
        con.execute("ALTER TABLE questions ADD COLUMN IF NOT EXISTS subtopic_item_id BIGINT REFERENCES subtopic_items(id) ON DELETE SET NULL")
        con.execute('''
            CREATE TABLE IF NOT EXISTS lesson_items (
                id BIGSERIAL PRIMARY KEY,
                topic_id BIGINT NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
                lesson_title TEXT NOT NULL,
                name TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(topic_id, lesson_title, name)
            )
        ''')
        con.execute("ALTER TABLE questions ADD COLUMN IF NOT EXISTS lesson_item_id BIGINT REFERENCES lesson_items(id) ON DELETE SET NULL")
    else:
        con.execute('''
            CREATE TABLE IF NOT EXISTS subtopics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(topic_id, name),
                FOREIGN KEY(topic_id) REFERENCES topics(id) ON DELETE CASCADE
            )
        ''')
        columns = {row['name'] for row in con.execute('PRAGMA table_info(questions)').fetchall()}
        if 'subtopic_id' not in columns:
            con.execute("ALTER TABLE questions ADD COLUMN subtopic_id INTEGER REFERENCES subtopics(id) ON DELETE SET NULL")
        con.execute('''
            CREATE TABLE IF NOT EXISTS subtopic_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subtopic_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(subtopic_id, name),
                FOREIGN KEY(subtopic_id) REFERENCES subtopics(id) ON DELETE CASCADE
            )
        ''')
        columns = {row['name'] for row in con.execute('PRAGMA table_info(questions)').fetchall()}
        if 'subtopic_item_id' not in columns:
            con.execute("ALTER TABLE questions ADD COLUMN subtopic_item_id INTEGER REFERENCES subtopic_items(id) ON DELETE SET NULL")
        con.execute('''
            CREATE TABLE IF NOT EXISTS lesson_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_id INTEGER NOT NULL,
                lesson_title TEXT NOT NULL,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(topic_id, lesson_title, name),
                FOREIGN KEY(topic_id) REFERENCES topics(id) ON DELETE CASCADE
            )
        ''')
        columns = {row['name'] for row in con.execute('PRAGMA table_info(questions)').fetchall()}
        if 'lesson_item_id' not in columns:
            con.execute("ALTER TABLE questions ADD COLUMN lesson_item_id INTEGER REFERENCES lesson_items(id) ON DELETE SET NULL")

    con.execute("CREATE INDEX IF NOT EXISTS idx_questions_subtopic_id ON questions(subtopic_id)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_questions_subtopic_item_id ON questions(subtopic_item_id)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_questions_lesson_item_id ON questions(lesson_item_id)")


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


def insert_question_with_assets(con, topic_id, subtopic_id, question_data, difficulty, subtopic_item_id=None, lesson_item_id=None):
    """Insert one question, then upload and register all PNG assets it references."""
    uploaded_paths = []

    try:
        if con.is_postgres:
            cursor = con.execute(
                '''
                INSERT INTO questions(
                    topic_id, subtopic_id, subtopic_item_id, lesson_item_id, question,
                    option_a, option_b, option_c, option_d,
                    answer, explanation, difficulty, source_tex
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                ''',
                (
                    topic_id,
                    subtopic_id,
                    subtopic_item_id,
                    lesson_item_id,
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
                    topic_id, subtopic_id, subtopic_item_id, lesson_item_id, question,
                    option_a, option_b, option_c, option_d,
                    answer, explanation, difficulty, source_tex
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    topic_id,
                    subtopic_id,
                    subtopic_item_id,
                    lesson_item_id,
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

        ensure_subtopic_schema(con)
        ensure_asset_schema(con)

        # KHONG TU DONG TAO DU LIEU MAU.
        # Chu du an se tu tao chuyen de, tai khoan hoc sinh va cau hoi
        # thong qua giao dien quan tri sau khi reset database.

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
            SELECT t.*, COUNT(DISTINCT q.id) AS n
            FROM topics t
            LEFT JOIN questions q ON q.topic_id=t.id
            GROUP BY t.id
            ORDER BY t.id
            ''',
        ).fetchall()
        stats = con.execute(
            '''
            SELECT COUNT(*) AS total, COALESCE(SUM(is_correct), 0) AS correct
            FROM attempts WHERE student_id=?
            ''', (session['student_id'],)
        ).fetchone()
        wrong_count = con.execute(
            '''
            SELECT COUNT(DISTINCT question_id) AS n
            FROM attempts WHERE student_id=? AND is_correct=0
            ''', (session['student_id'],)
        ).fetchone()['n']
    finally:
        con.close()

    return render_template('student_home.html', topics=topics, stats=stats, wrong=wrong_count)


# =========================================================
# DANH MỤC LUYỆN TẬP: CHƯƠNG -> BÀI -> DẠNG / MỤC NHỎ
# =========================================================

@app.route('/topic/<int:topic_id>')
@student_required
def topic_detail(topic_id):
    con = db()
    try:
        topic = con.execute('SELECT * FROM topics WHERE id=?', (topic_id,)).fetchone()
        if not topic:
            flash('Không tìm thấy chương.', 'error')
            return redirect(url_for('student_home'))

        lesson_rows = con.execute(
            '''
            SELECT st.*, COUNT(DISTINCT q.id) AS n
            FROM subtopics st
            LEFT JOIN questions q ON q.subtopic_id=st.id
            WHERE st.topic_id=?
            GROUP BY st.id
            ORDER BY st.id
            ''', (topic_id,)
        ).fetchall()

        lessons = []
        for lesson_row in lesson_rows:
            lesson = _row_to_dict(lesson_row)
            children = con.execute(
                '''
                SELECT si.id, si.name, COUNT(DISTINCT q.id) AS n
                FROM subtopic_items si
                LEFT JOIN questions q ON q.subtopic_item_id=si.id
                WHERE si.subtopic_id=?
                GROUP BY si.id, si.name
                ORDER BY si.id
                ''', (lesson['id'],)
            ).fetchall()
            lesson['children'] = children
            lessons.append(lesson)
    finally:
        con.close()

    return render_template('subtopics.html', topic=topic, subtopics=lessons)


@app.route('/practice/<int:topic_id>')
@student_required
def practice(topic_id):
    """Luyện tập ngẫu nhiên theo toàn chương."""
    con = db()
    try:
        topic = con.execute('SELECT * FROM topics WHERE id=?', (topic_id,)).fetchone()
        if not topic:
            flash('Không tìm thấy chương.', 'error')
            return redirect(url_for('student_home'))
        rows = con.execute(
            'SELECT * FROM questions WHERE topic_id=? ORDER BY RANDOM() LIMIT 10',
            (topic_id,)
        ).fetchall()
        questions = hydrate_questions(rows, con=con)
    finally:
        con.close()

    if not questions:
        flash(f'Chương “{topic["name"]}” chưa có câu hỏi.', 'error')
        return redirect(url_for('student_home'))
    if len(questions) < 10:
        flash(f'Chương “{topic["name"]}” hiện chỉ có {len(questions)} câu hỏi.', 'error')
        return redirect(url_for('student_home'))
    return render_template('practice.html', topic=topic, questions=questions)


@app.route('/practice/subtopic/<int:subtopic_id>')
@student_required
def practice_subtopic(subtopic_id):
    """Luyện tập theo bài (cấp 2), gộp tất cả câu thuộc các mục nhỏ bên dưới."""
    con = db()
    try:
        lesson = con.execute(
            '''
            SELECT st.*, t.name AS topic_name, t.id AS parent_topic_id
            FROM subtopics st JOIN topics t ON t.id=st.topic_id
            WHERE st.id=?
            ''', (subtopic_id,)
        ).fetchone()
        if not lesson:
            flash('Không tìm thấy bài / dạng bài.', 'error')
            return redirect(url_for('student_home'))
        rows = con.execute(
            'SELECT * FROM questions WHERE subtopic_id=? ORDER BY RANDOM() LIMIT 10',
            (subtopic_id,)
        ).fetchall()
        questions = hydrate_questions(rows, con=con)
    finally:
        con.close()

    if len(questions) < 10:
        flash(f'Bài “{lesson["name"]}” hiện có {len(questions)} câu; cần ít nhất 10 câu để luyện tập.', 'error')
        return redirect(url_for('topic_detail', topic_id=lesson['topic_id']))
    display_topic = {'id': lesson['parent_topic_id'], 'name': f'{lesson["topic_name"]} – {lesson["name"]}'}
    return render_template('practice.html', topic=display_topic, parent_topic=lesson, subtopic=lesson, questions=questions)


@app.route('/practice/subtopic-item/<int:item_id>')
@student_required
def practice_subtopic_item(item_id):
    """Luyện tập theo dạng / mục nhỏ (cấp 3)."""
    con = db()
    try:
        item = con.execute(
            '''
            SELECT si.id, si.name, si.subtopic_id,
                   st.name AS lesson_name, st.topic_id,
                   t.id AS parent_topic_id, t.name AS topic_name
            FROM subtopic_items si
            JOIN subtopics st ON st.id=si.subtopic_id
            JOIN topics t ON t.id=st.topic_id
            WHERE si.id=?
            ''', (item_id,)
        ).fetchone()
        if not item:
            flash('Không tìm thấy dạng / mục nhỏ.', 'error')
            return redirect(url_for('student_home'))
        rows = con.execute(
            'SELECT * FROM questions WHERE subtopic_item_id=? ORDER BY RANDOM() LIMIT 10',
            (item_id,)
        ).fetchall()
        questions = hydrate_questions(rows, con=con)
    finally:
        con.close()

    if len(questions) < 10:
        flash(f'Dạng “{item["name"]}” hiện có {len(questions)} câu; cần ít nhất 10 câu để luyện tập.', 'error')
        return redirect(url_for('topic_detail', topic_id=item['topic_id']))
    display_topic = {'id': item['parent_topic_id'], 'name': f'{item["topic_name"]} – {item["lesson_name"]} – {item["name"]}'}
    return render_template('practice.html', topic=display_topic, parent_topic=item, subtopic=item, questions=questions)


# =========================================================
# LUYỆN TẬP TRỘN: CHỌN TỪ 1 ĐẾN 6 CHƯƠNG
# =========================================================

def _get_topics_with_question_counts(con):
    return con.execute(
        '''
        SELECT t.id, t.name, COUNT(DISTINCT q.id) AS n
        FROM topics t
        LEFT JOIN questions q ON q.topic_id=t.id
        GROUP BY t.id, t.name
        ORDER BY t.id
        '''
    ).fetchall()


def _pick_exactly_ten_from_topics(con, topic_ids, attempted_ids):
    """Pick 10 unique questions, balanced over 1-6 selected chapters.

    Questions not attempted by this student are prioritized. If a chapter
    does not have enough questions for its initial quota, the deficit is
    redistributed across the other selected chapters.
    """
    pools = []
    topic_names = []
    total_available = 0

    for topic_id in topic_ids:
        topic = con.execute(
            'SELECT id, name FROM topics WHERE id=?',
            (topic_id,)
        ).fetchone()
        if not topic:
            raise ValueError('Một chương được chọn không còn tồn tại.')

        rows = con.execute(
            'SELECT * FROM questions WHERE topic_id=?',
            (topic_id,)
        ).fetchall()
        rows = [_row_to_dict(row) for row in rows]

        unseen = [row for row in rows if row['id'] not in attempted_ids]
        seen = [row for row in rows if row['id'] in attempted_ids]
        random.shuffle(unseen)
        random.shuffle(seen)
        pool = unseen + seen

        if not pool:
            raise ValueError(
                f'Chương “{topic["name"]}” chưa có câu hỏi nên chưa thể trộn.'
            )

        pools.append(pool)
        topic_names.append(topic['name'])
        total_available += len(pool)

    if total_available < 10:
        raise ValueError(
            f'{len(topic_ids)} chương đã chọn hiện chỉ có tổng cộng '
            f'{total_available} câu. Cần tối thiểu 10 câu để tạo một lượt luyện tập.'
        )

    # Chia đều 10 câu; các phần dư được ưu tiên theo thứ tự chọn chương.
    chapter_count = len(pools)
    base_quota, remainder = divmod(10, chapter_count)
    quotas = [
        base_quota + (1 if index < remainder else 0)
        for index in range(chapter_count)
    ]

    selected = []
    leftovers = []
    used_ids = set()

    for pool, quota in zip(pools, quotas):
        take = min(quota, len(pool))
        for question in pool[:take]:
            if question['id'] not in used_ids:
                selected.append(question)
                used_ids.add(question['id'])
        leftovers.extend(pool[take:])

    # Bù những phần còn thiếu từ các chương đã chọn.
    if len(selected) < 10:
        random.shuffle(leftovers)
        for question in leftovers:
            if question['id'] in used_ids:
                continue
            selected.append(question)
            used_ids.add(question['id'])
            if len(selected) == 10:
                break

    if len(selected) != 10:
        raise ValueError('Không thể tạo đủ 10 câu hỏi từ các chương đã chọn.')

    random.shuffle(selected)
    return selected, topic_names


@app.route('/practice-random', methods=['GET', 'POST'])
@student_required
def practice_random():
    con = db()

    try:
        topic_rows = _get_topics_with_question_counts(con)
        topics = [_row_to_dict(row) for row in topic_rows]
        available_topics = [
            topic for topic in topics if int(topic['n'] or 0) > 0
        ]

        if request.method == 'GET':
            return render_template(
                'practice_mix.html',
                topics=topics,
                available_topics=available_topics,
                max_topics=6
            )

        # Giao diện mới gửi mode=mix và một danh sách 1-6 chapter ID.
        # Các mode cũ được duy trì để không làm gãy form/bookmark cũ.
        mode = request.form.get('mode', 'mix').strip().lower()

        if mode == 'mix':
            raw_topic_ids = request.form.getlist('topic_ids')
            try:
                topic_ids = [
                    int(value) for value in raw_topic_ids
                    if str(value).strip()
                ]
            except (TypeError, ValueError):
                raise ValueError('Danh sách chương được chọn không hợp lệ.')

        elif mode == 'one':
            try:
                topic_ids = [int(request.form.get('topic_id', '').strip())]
            except (TypeError, ValueError):
                raise ValueError('Vui lòng chọn một chương hợp lệ.')

        elif mode == 'two':
            try:
                topic_ids = [
                    int(request.form.get('topic_id_1', '').strip()),
                    int(request.form.get('topic_id_2', '').strip())
                ]
            except (TypeError, ValueError):
                raise ValueError('Vui lòng chọn đủ hai chương.')

        elif mode == 'four':
            raw_topic_ids = request.form.getlist('topic_ids')
            try:
                topic_ids = [
                    int(value) for value in raw_topic_ids
                    if str(value).strip()
                ]
            except (TypeError, ValueError):
                raise ValueError('Danh sách chương được chọn không hợp lệ.')
            if len(topic_ids) != 4:
                raise ValueError('Biểu mẫu cũ yêu cầu chọn đúng 4 chương.')

        else:
            raise ValueError('Vui lòng chọn hình thức luyện tập hợp lệ.')

        if not 1 <= len(topic_ids) <= 6:
            raise ValueError('Vui lòng chọn từ 1 đến 6 chương.')

        if len(set(topic_ids)) != len(topic_ids):
            raise ValueError('Không được chọn trùng một chương.')

        topics_by_id = {int(topic['id']): topic for topic in topics}
        missing_ids = [
            topic_id for topic_id in topic_ids
            if topic_id not in topics_by_id
        ]
        if missing_ids:
            raise ValueError('Có chương không còn tồn tại. Vui lòng chọn lại.')

        empty_names = [
            topics_by_id[topic_id]['name']
            for topic_id in topic_ids
            if int(topics_by_id[topic_id]['n'] or 0) <= 0
        ]
        if empty_names:
            raise ValueError(
                'Các chương được chọn phải có câu hỏi. Chưa có câu ở: '
                + ', '.join(empty_names)
            )

        attempted_rows = con.execute(
            '''
            SELECT DISTINCT question_id
            FROM attempts
            WHERE student_id=?
            ''',
            (session['student_id'],)
        ).fetchall()
        attempted_ids = {row['question_id'] for row in attempted_rows}

        selected_questions, selected_topic_names = _pick_exactly_ten_from_topics(
            con,
            topic_ids,
            attempted_ids
        )
        questions = hydrate_questions(selected_questions, con=con)

        if len(questions) != 10:
            raise ValueError('Hệ thống chưa thể tạo đủ 10 câu hỏi. Vui lòng thử lại.')

        mode_label = f'Trộn {len(topic_ids)} chương'
        display_topic = {
            'id': topic_ids[0] if len(topic_ids) == 1 else 0,
            'name': mode_label + ' – ' + ' + '.join(selected_topic_names)
        }

    except ValueError as exc:
        flash(str(exc), 'error')
        return redirect(url_for('practice_random'))
    except Exception:
        app.logger.exception('Lỗi tạo đề luyện tập trộn chương')
        flash('Không thể tạo đề luyện tập. Vui lòng thử lại hoặc kiểm tra Logs.', 'error')
        return redirect(url_for('practice_random'))
    finally:
        con.close()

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
    subtopic_id = request.args.get('subtopic_id', '').strip()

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
            SELECT
                t.*,
                COUNT(DISTINCT q.id) AS n,
                (SELECT COUNT(*) FROM subtopics st WHERE st.topic_id=t.id) AS subtopic_count
            FROM topics t
            LEFT JOIN questions q ON q.topic_id=t.id
            GROUP BY t.id
            ORDER BY t.id
            '''
        ).fetchall()

        # Luôn sắp xếp Chương 1, 2, ... 10 theo số chương,
        # không sắp xếp theo emoji hoặc chữ cái trong tên.
        def _chapter_sort_key(topic_row):
            chapter_name = str(topic_row['name'] or '')
            match = re.search(r'\bChương\s*(\d+)\b', chapter_name, re.IGNORECASE)
            if match:
                return (0, int(match.group(1)), int(topic_row['id']))
            return (1, int(topic_row['id']), chapter_name.casefold())

        topics = sorted(topics, key=_chapter_sort_key)

        subtopics = con.execute(
            '''
            SELECT
                st.*,
                t.name AS topic_name,
                COUNT(q.id) AS question_count
            FROM subtopics st
            JOIN topics t ON t.id=st.topic_id
            LEFT JOIN questions q ON q.subtopic_id=st.id
            GROUP BY st.id, t.id, t.name
            ORDER BY t.id, st.id
            '''
        ).fetchall()

        lesson_items = con.execute('''
            SELECT li.*, COUNT(q.id) AS question_count
            FROM lesson_items li
            LEFT JOIN questions q ON q.lesson_item_id=li.id
            GROUP BY li.id
            ORDER BY li.topic_id, li.id
        ''').fetchall()
        lesson_items_by_key = {}
        for child in lesson_items:
            lesson_items_by_key.setdefault((child['topic_id'], child['lesson_title']), []).append(child)

        subtopic_items = con.execute('''
            SELECT si.*, st.topic_id, COUNT(q.id) AS question_count
            FROM subtopic_items si
            JOIN subtopics st ON st.id=si.subtopic_id
            LEFT JOIN questions q ON q.subtopic_item_id=si.id
            GROUP BY si.id, st.topic_id
            ORDER BY st.topic_id, si.subtopic_id, si.id
        ''').fetchall()
        subtopic_items_by_subtopic = {}
        for child in subtopic_items:
            subtopic_items_by_subtopic.setdefault(child['subtopic_id'], []).append(child)

        subtopics_by_topic = {}
        sections_by_topic = {}
        for subtopic_row in subtopics:
            subtopics_by_topic.setdefault(subtopic_row['topic_id'], []).append(subtopic_row)

            full_name = str(subtopic_row['name'] or '').strip()
            if ' — ' in full_name:
                section_title, item_name = full_name.split(' — ', 1)
            else:
                section_title, item_name = 'Các bài khác', full_name

            topic_sections = sections_by_topic.setdefault(subtopic_row['topic_id'], [])
            section = next(
                (item for item in topic_sections if item['title'] == section_title),
                None
            )
            if section is None:
                section = {'title': section_title, 'items': [], 'lesson_items': lesson_items_by_key.get((subtopic_row['topic_id'], section_title), [])}
                topic_sections.append(section)

            section['items'].append({
                'id': subtopic_row['id'],
                'name': item_name,
                'full_name': full_name,
                'question_count': subtopic_row['question_count'],
                'children': subtopic_items_by_subtopic.get(subtopic_row['id'], []),
            })

        total_questions = con.execute(
            'SELECT COUNT(*) AS questions FROM questions'
        ).fetchone()['questions']

        sql = '''
            SELECT q.*, t.name AS topic_name, st.name AS subtopic_name, si.name AS subtopic_item_name, li.name AS lesson_item_name
            FROM questions q
            LEFT JOIN topics t ON t.id=q.topic_id
            LEFT JOIN subtopics st ON st.id=q.subtopic_id
            LEFT JOIN subtopic_items si ON si.id=q.subtopic_item_id
            LEFT JOIN lesson_items li ON li.id=q.lesson_item_id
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

        if subtopic_id:
            try:
                subtopic_id = int(subtopic_id)
                sql += ' AND q.subtopic_id=?'
                params.append(subtopic_id)
            except ValueError:
                subtopic_id = ''

        sql += ' ORDER BY q.id DESC'

        question_rows = con.execute(sql, tuple(params)).fetchall()
        questions = hydrate_questions(question_rows, con=con)

    finally:
        con.close()

    return render_template(
        'dashboard.html',
        students=students,
        topics=topics,
        subtopics=subtopics,
        subtopics_by_topic=subtopics_by_topic,
        subtopic_items_by_subtopic=subtopic_items_by_subtopic,
        lesson_items=lesson_items,
        sections_by_topic=sections_by_topic,
        total_questions=total_questions,
        questions=questions
    )


# =========================================================
# THEM CHUYEN DE
# =========================================================

@app.route('/teacher/topics/add', methods=['POST'])
@teacher_required
def add_topic():
    name = request.form.get('name', '').strip()

    if not name:
        flash('Vui long nhap ten chuyen de.', 'error')
        return redirect(url_for('dashboard'))

    con = db()
    try:
        con.execute('INSERT INTO topics(name) VALUES (?)', (name,))
        con.commit()
        flash('Da them chuyen de: ' + name, 'success')
    except (sqlite3.IntegrityError, UniqueViolation):
        con.rollback()
        flash('Ten chuyen de da ton tai.', 'error')
    except Exception:
        con.rollback()
        app.logger.exception('Loi them chuyen de')
        flash('Khong the them chuyen de. Vui long kiem tra Logs.', 'error')
    finally:
        con.close()

    return redirect(url_for('dashboard'))


@app.route('/teacher/subtopics/add', methods=['POST'])
@teacher_required
def add_subtopic():
    topic_id = request.form.get('topic_id', '').strip()
    name = request.form.get('name', '').strip()

    if not topic_id or not name:
        flash('Vui lòng chọn chuyên đề và nhập tên mục con.', 'error')
        return redirect(url_for('dashboard'))

    con = db()
    try:
        topic = con.execute(
            'SELECT id, name FROM topics WHERE id=?',
            (topic_id,)
        ).fetchone()
        if not topic:
            flash('Chuyên đề không tồn tại.', 'error')
            return redirect(url_for('dashboard'))

        con.execute(
            'INSERT INTO subtopics(topic_id, name) VALUES (?, ?)',
            (topic_id, name)
        )
        con.commit()
        flash(f'Đã thêm mục con "{name}" vào chuyên đề "{topic["name"]}".', 'success')
    except (sqlite3.IntegrityError, UniqueViolation):
        con.rollback()
        flash('Mục con này đã tồn tại trong chuyên đề.', 'error')
    except Exception:
        con.rollback()
        app.logger.exception('Lỗi thêm mục con')
        flash('Không thể thêm mục con. Vui lòng kiểm tra Render Logs.', 'error')
    finally:
        con.close()

    return redirect(url_for('dashboard'))


@app.route('/teacher/lesson-items/add', methods=['POST'])
@teacher_required
def add_lesson_item():
    topic_id = request.form.get('topic_id', '').strip()
    lesson_title = request.form.get('lesson_title', '').strip()
    name = request.form.get('name', '').strip()
    if not topic_id or not lesson_title or not name:
        flash('Vui lòng nhập tên mục con và chọn đúng bài.', 'error')
        return redirect(url_for('dashboard'))
    con = db()
    try:
        lesson = con.execute('''
            SELECT 1 FROM subtopics
            WHERE topic_id=? AND TRIM(SPLIT_PART(name, ' — ', 1))=?
            LIMIT 1
        ''' if con.is_postgres else '''
            SELECT 1 FROM subtopics
            WHERE topic_id=? AND TRIM(SUBSTR(name, 1, CASE WHEN INSTR(name, ' — ') > 0 THEN INSTR(name, ' — ') - 1 ELSE LENGTH(name) END))=?
            LIMIT 1
        ''', (topic_id, lesson_title)).fetchone()
        if not lesson:
            flash('Không tìm thấy bài thuộc chương đã chọn.', 'error')
        else:
            con.execute('INSERT INTO lesson_items(topic_id, lesson_title, name) VALUES (?, ?, ?)',
                        (topic_id, lesson_title, name))
            con.commit()
            flash(f'Đã thêm mục con "{name}" vào bài "{lesson_title}".', 'success')
    except (sqlite3.IntegrityError, UniqueViolation):
        con.rollback()
        flash('Mục con này đã tồn tại trong bài.', 'error')
    except Exception:
        con.rollback()
        app.logger.exception('Lỗi thêm mục con trong bài')
        flash('Không thể thêm mục con. Vui lòng kiểm tra Render Logs.', 'error')
    finally:
        con.close()
    return redirect(url_for('dashboard'))


@app.route('/teacher/lesson-items/<int:item_id>/delete', methods=['POST'])
@teacher_required
def delete_lesson_item(item_id):
    con = db()
    try:
        item = con.execute('SELECT id, name FROM lesson_items WHERE id=?', (item_id,)).fetchone()
        if not item:
            flash('Mục con không tồn tại hoặc đã được xóa.', 'error')
        else:
            count = con.execute('SELECT COUNT(*) AS n FROM questions WHERE lesson_item_id=?', (item_id,)).fetchone()['n']
            if int(count) > 0:
                flash(f'Không thể xóa mục "{item["name"]}" vì đang có {count} câu hỏi.', 'error')
            else:
                con.execute('DELETE FROM lesson_items WHERE id=?', (item_id,))
                con.commit()
                flash(f'Đã xóa mục con "{item["name"]}".', 'success')
    except Exception:
        con.rollback()
        app.logger.exception('Lỗi xóa mục con trong bài')
        flash('Không thể xóa mục con. Vui lòng kiểm tra Render Logs.', 'error')
    finally:
        con.close()
    return redirect(url_for('dashboard'))


@app.route('/teacher/subtopic-items/add', methods=['POST'])
@teacher_required
def add_subtopic_item():
    subtopic_id = request.form.get('subtopic_id', '').strip()
    name = request.form.get('name', '').strip()
    if not subtopic_id or not name:
        flash('Vui lòng chọn bài/dạng bài và nhập tên mục nhỏ.', 'error')
        return redirect(url_for('dashboard'))
    con = db()
    try:
        parent = con.execute('SELECT id, name FROM subtopics WHERE id=?', (subtopic_id,)).fetchone()
        if not parent:
            flash('Bài/dạng bài không tồn tại.', 'error')
        else:
            con.execute('INSERT INTO subtopic_items(subtopic_id, name) VALUES (?, ?)', (subtopic_id, name))
            con.commit()
            flash(f'Đã thêm mục nhỏ "{name}" vào bài "{parent["name"]}".', 'success')
    except (sqlite3.IntegrityError, UniqueViolation):
        con.rollback()
        flash('Mục nhỏ này đã tồn tại trong bài/dạng bài.', 'error')
    except Exception:
        con.rollback()
        app.logger.exception('Lỗi thêm mục nhỏ')
        flash('Không thể thêm mục nhỏ. Vui lòng kiểm tra Render Logs.', 'error')
    finally:
        con.close()
    return redirect(url_for('dashboard'))


@app.route('/teacher/subtopic-items/<int:item_id>/delete', methods=['POST'])
@teacher_required
def delete_subtopic_item(item_id):
    con = db()
    try:
        item = con.execute('SELECT id, name FROM subtopic_items WHERE id=?', (item_id,)).fetchone()
        if not item:
            flash('Mục nhỏ không tồn tại hoặc đã được xóa.', 'error')
        else:
            count = con.execute('SELECT COUNT(*) AS n FROM questions WHERE subtopic_item_id=?', (item_id,)).fetchone()['n']
            if int(count) > 0:
                flash(f'Không thể xóa mục "{item["name"]}" vì đang có {count} câu hỏi. Hãy chuyển câu hỏi sang mục khác trước.', 'error')
            else:
                con.execute('DELETE FROM subtopic_items WHERE id=?', (item_id,))
                con.commit()
                flash(f'Đã xóa mục nhỏ "{item["name"]}". Các bài khác và câu hỏi hiện có được giữ nguyên.', 'success')
    except Exception:
        con.rollback()
        app.logger.exception('Lỗi xóa mục nhỏ id=%s', item_id)
        flash('Không thể xóa mục nhỏ. Vui lòng kiểm tra Render Logs.', 'error')
    finally:
        con.close()
    return redirect(url_for('dashboard'))

@app.route('/teacher/subtopics/<int:subtopic_id>/delete-questions', methods=['POST'])
@teacher_required
def delete_subtopic_questions(subtopic_id):
    """Delete all questions in one subtopic, including dependent attempts and stored PNGs."""
    con = db()
    storage_paths = []

    try:
        subtopic = con.execute(
            '''
            SELECT st.id, st.name, t.name AS topic_name
            FROM subtopics st
            JOIN topics t ON t.id=st.topic_id
            WHERE st.id=?
            ''',
            (subtopic_id,)
        ).fetchone()

        if not subtopic:
            flash('Không tìm thấy chuyên đề cần xử lý.', 'error')
            return redirect(url_for('dashboard'))

        count_row = con.execute(
            'SELECT COUNT(*) AS n FROM questions WHERE subtopic_id=?',
            (subtopic_id,)
        ).fetchone()
        question_count = int(count_row['n'] or 0)

        if question_count == 0:
            flash('Chuyên đề này hiện không có câu hỏi để xóa.', 'info')
            return redirect(url_for('dashboard'))

        asset_rows = con.execute(
            '''
            SELECT qa.storage_path
            FROM question_assets qa
            JOIN questions q ON q.id=qa.question_id
            WHERE q.subtopic_id=?
            ''',
            (subtopic_id,)
        ).fetchall()
        storage_paths = [row['storage_path'] for row in asset_rows if row['storage_path']]

        # Attempts have a foreign key to questions without ON DELETE CASCADE.
        # Remove dependent records first so the question deletion is safe.
        con.execute(
            '''
            DELETE FROM attempts
            WHERE question_id IN (
                SELECT id FROM questions WHERE subtopic_id=?
            )
            ''',
            (subtopic_id,)
        )
        con.execute(
            '''
            DELETE FROM question_assets
            WHERE question_id IN (
                SELECT id FROM questions WHERE subtopic_id=?
            )
            ''',
            (subtopic_id,)
        )
        con.execute('DELETE FROM questions WHERE subtopic_id=?', (subtopic_id,))
        con.commit()

        # PNGs are removed only after the database transaction succeeds.
        remove_uploaded_objects(storage_paths)
        flash(
            f'Đã xóa {question_count} câu hỏi thuộc "{subtopic["name"]}" '
            f'(chương: {subtopic["topic_name"]}).',
            'success'
        )

    except Exception:
        con.rollback()
        app.logger.exception('Lỗi xóa câu hỏi theo chuyên đề con id=%s', subtopic_id)
        flash('Không thể xóa câu hỏi. Dữ liệu chưa được thay đổi; vui lòng kiểm tra Render Logs.', 'error')
    finally:
        con.close()

    return redirect(url_for('dashboard'))

@app.route('/teacher/subtopics/<int:subtopic_id>/delete', methods=['POST'])
@teacher_required
def delete_subtopic(subtopic_id):
    """
    Xóa đúng một dạng:
    - Xóa câu hỏi thuộc dạng.
    - Xóa lịch sử làm bài.
    - Xóa lịch sử luyện tập ngẫu nhiên nếu có.
    - Xóa ảnh PNG trong Supabase Storage.
    - Xóa các mục nhỏ trực thuộc dạng.
    - Xóa bản ghi dạng.
    Không xóa Chương, Bài hoặc lesson_items.
    """
    con = db()
    storage_paths = []

    try:
        subtopic = con.execute(
            '''
            SELECT st.id, st.name, st.topic_id, t.name AS topic_name
            FROM subtopics st
            JOIN topics t ON t.id = st.topic_id
            WHERE st.id = ?
            ''',
            (subtopic_id,)
        ).fetchone()

        if not subtopic:
            flash('Dạng không tồn tại hoặc đã được xóa.', 'error')
            return redirect(url_for('dashboard'))

        # Lấy toàn bộ ID câu hỏi thuộc đúng dạng.
        question_rows = con.execute(
            '''
            SELECT id
            FROM questions
            WHERE subtopic_id = ?
            ''',
            (subtopic_id,)
        ).fetchall()

        question_ids = [row['id'] for row in question_rows]
        question_count = len(question_ids)

        # Lấy đường dẫn PNG của đúng các câu hỏi này.
        asset_rows = con.execute(
            '''
            SELECT qa.storage_path
            FROM question_assets qa
            JOIN questions q ON q.id = qa.question_id
            WHERE q.subtopic_id = ?
            ''',
            (subtopic_id,)
        ).fetchall()

        storage_paths = [
            row['storage_path']
            for row in asset_rows
            if row['storage_path']
        ]

        # Kiểm tra bảng lịch sử luyện tập ngẫu nhiên.
        if con.is_postgres:
            table = con.execute(
                "SELECT to_regclass('public.random_practice_history') AS name"
            ).fetchone()
            has_history = table['name'] is not None
        else:
            table = con.execute(
                '''
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                  AND name = 'random_practice_history'
                '''
            ).fetchone()
            has_history = table is not None

        # Xóa lịch sử làm bài của các câu hỏi thuộc dạng.
        con.execute(
            '''
            DELETE FROM attempts
            WHERE question_id IN (
                SELECT id FROM questions WHERE subtopic_id = ?
            )
            ''',
            (subtopic_id,)
        )

        # Xóa lịch sử luyện tập ngẫu nhiên nếu bảng tồn tại.
        if has_history:
            con.execute(
                '''
                DELETE FROM random_practice_history
                WHERE question_id IN (
                    SELECT id FROM questions WHERE subtopic_id = ?
                )
                ''',
                (subtopic_id,)
            )

        # Xóa dữ liệu ảnh trong database.
        con.execute(
            '''
            DELETE FROM question_assets
            WHERE question_id IN (
                SELECT id FROM questions WHERE subtopic_id = ?
            )
            ''',
            (subtopic_id,)
        )

        # Xóa câu hỏi thuộc đúng dạng.
        con.execute(
            'DELETE FROM questions WHERE subtopic_id = ?',
            (subtopic_id,)
        )

        # Xóa các mục nhỏ trực thuộc dạng.
        con.execute(
            'DELETE FROM subtopic_items WHERE subtopic_id = ?',
            (subtopic_id,)
        )

        # Cuối cùng mới xóa bản ghi dạng.
        con.execute(
            'DELETE FROM subtopics WHERE id = ?',
            (subtopic_id,)
        )

        con.commit()

        # Chỉ xóa PNG sau khi database đã commit thành công.
        remove_uploaded_objects(storage_paths)

        flash(
            f'Đã xóa dạng "{subtopic["name"]}", '
            f'{question_count} câu hỏi và {len(storage_paths)} hình PNG. '
            f'Chương "{subtopic["topic_name"]}" và các Bài, dạng khác vẫn được giữ nguyên.',
            'success'
        )

    except Exception:
        con.rollback()
        app.logger.exception(
            'Lỗi xóa dạng subtopic_id=%s',
            subtopic_id
        )
        flash(
            'Không thể xóa dạng. Dữ liệu database chưa được thay đổi. '
            'Vui lòng kiểm tra Render Logs.',
            'error'
        )

    finally:
        con.close()

    return redirect(url_for('dashboard'))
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
    subtopic_id = request.form.get('subtopic_id', '').strip()
    subtopic_item_id = None
    lesson_item_id = request.form.get('lesson_item_id', '').strip() or None
    selected_topic_id = request.form.get('topic_id', '').strip()
    selected_lesson_title = request.form.get('lesson_title', '').strip()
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
        # Mục con trong một Bài chính là Dạng bài. Khi giáo viên bấm nút
        # ngay cạnh mục con, xác định Chương + Bài + Dạng từ lesson_item_id;
        # tự tạo bản ghi subtopic tương ứng nếu chưa có để tương thích ngân hàng cũ.
        if lesson_item_id:
            child = con.execute(
                'SELECT id, topic_id, lesson_title, name FROM lesson_items WHERE id=?',
                (lesson_item_id,)
            ).fetchone()
            if not child:
                flash('Mục con/Dạng bài không tồn tại. Vui lòng tải lại trang.', 'error')
                return redirect(url_for('dashboard'))

            topic_id = child['topic_id']
            lesson_title = str(child['lesson_title']).strip()
            if selected_topic_id and str(topic_id) != str(selected_topic_id):
                flash('Chương được chọn không khớp với mục con/Dạng bài.', 'error')
                return redirect(url_for('dashboard'))
            if selected_lesson_title and lesson_title != selected_lesson_title:
                flash('Bài được chọn không khớp với mục con/Dạng bài.', 'error')
                return redirect(url_for('dashboard'))

            generated_subtopic_name = lesson_title + ' — ' + str(child['name']).strip()
            subtopic = con.execute(
                'SELECT id FROM subtopics WHERE topic_id=? AND name=?',
                (topic_id, generated_subtopic_name)
            ).fetchone()
            if not subtopic:
                if con.is_postgres:
                    subtopic = con.execute(
                        'INSERT INTO subtopics(topic_id, name) VALUES (?, ?) RETURNING id',
                        (topic_id, generated_subtopic_name)
                    ).fetchone()
                else:
                    cur = con.execute(
                        'INSERT INTO subtopics(topic_id, name) VALUES (?, ?)',
                        (topic_id, generated_subtopic_name)
                    )
                    subtopic = {'id': cur.lastrowid}
            subtopic_id = subtopic['id']
        else:
            subtopic = con.execute(
                'SELECT id, topic_id FROM subtopics WHERE id=?',
                (subtopic_id,)
            ).fetchone()
            if not subtopic:
                flash('Vui lòng chọn Chương, Bài và Dạng bài trước khi nhập đề.', 'error')
                return redirect(url_for('dashboard'))
            topic_id = subtopic['topic_id']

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
                        subtopic_id,
                        question_data,
                        difficulty,
                        subtopic_item_id,
                        lesson_item_id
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
    subtopic_id = request.form.get('subtopic_id', '').strip()
    subtopic_item_id = None  # Muc con thuoc Bai, khong thuoc Dang bai.
    lesson_item_id = request.form.get('lesson_item_id', '').strip() or None
    answer = request.form.get('answer', '').strip().upper()
    difficulty = request.form.get('difficulty', 'Thông hiểu').strip()

    if not subtopic_id or not raw_fields['question'] or not all(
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
        subtopic = con.execute(
            'SELECT id, topic_id FROM subtopics WHERE id=?',
            (subtopic_id,)
        ).fetchone()
        if not subtopic:
            flash('Mục con không hợp lệ. Vui lòng chọn lại.', 'error')
            return redirect(url_for('dashboard'))
        if lesson_item_id:
            lesson_title = str(subtopic['name']).split(' — ', 1)[0].strip()
            child = con.execute('SELECT id FROM lesson_items WHERE id=? AND topic_id=? AND lesson_title=?',
                                (lesson_item_id, subtopic['topic_id'], lesson_title)).fetchone()
            if not child:
                flash('Mục con không thuộc bài của dạng bài đã chọn.', 'error')
                return redirect(url_for('dashboard'))

        _, saved_assets, asset_warnings, uploaded_paths = insert_question_with_assets(
            con,
            subtopic['topic_id'],
            subtopic_id,
            manual_data,
            difficulty,
            subtopic_item_id,
            lesson_item_id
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
# XÓA TỪNG CÂU HỎI
# =========================================================

@app.route('/teacher/questions/<int:question_id>/delete', methods=['POST'])
@teacher_required
def delete_question(question_id):
    con = db()
    storage_paths = []

    try:
        question = con.execute(
            'SELECT id FROM questions WHERE id=?',
            (question_id,)
        ).fetchone()

        if not question:
            flash('Câu hỏi không tồn tại hoặc đã được xóa.', 'error')
            return redirect(url_for('dashboard'))

        # Lấy đường dẫn hình ảnh/TikZ cần xóa
        asset_rows = con.execute(
            'SELECT storage_path FROM question_assets WHERE question_id=?',
            (question_id,)
        ).fetchall()

        storage_paths = [
            row['storage_path']
            for row in asset_rows
            if row['storage_path']
        ]

        # Xóa lịch sử làm bài
        con.execute(
            'DELETE FROM attempts WHERE question_id=?',
            (question_id,)
        )

        # Xóa lịch sử luyện tập ngẫu nhiên nếu bảng tồn tại
        if con.is_postgres:
            table = con.execute(
                "SELECT to_regclass('public.random_practice_history') AS name"
            ).fetchone()
            has_history = table['name'] is not None
        else:
            table = con.execute("""
                SELECT name FROM sqlite_master
                WHERE type='table'
                AND name='random_practice_history'
            """).fetchone()
            has_history = table is not None

        if has_history:
            con.execute(
                'DELETE FROM random_practice_history WHERE question_id=?',
                (question_id,)
            )

        con.execute(
            'DELETE FROM question_assets WHERE question_id=?',
            (question_id,)
        )

        con.execute(
            'DELETE FROM questions WHERE id=?',
            (question_id,)
        )

        con.commit()

        remove_uploaded_objects(storage_paths)

        flash(f'Đã xóa câu hỏi #{question_id}.', 'success')

    except Exception:
        con.rollback()
        app.logger.exception('Lỗi xóa câu hỏi %s', question_id)
        flash('Không thể xóa câu hỏi. Vui lòng kiểm tra Logs.', 'error')

    finally:
        con.close()

    return redirect(url_for('dashboard'))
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
