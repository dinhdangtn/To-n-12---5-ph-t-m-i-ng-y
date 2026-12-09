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
