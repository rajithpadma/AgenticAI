"""
WSGI entrypoint for production servers (e.g., Render/Gunicorn).
"""
from main import app, ensure_initialized

ensure_initialized()

