"""Production entry point used by Gunicorn on Render."""
from app import app, init_db

# Create the tables and demo data when the service starts.
init_db()
