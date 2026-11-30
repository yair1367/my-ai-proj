"""ASGI entry point:  uv run uvicorn server.asgi:app --port 8000"""
from .app import create_app

app = create_app()
