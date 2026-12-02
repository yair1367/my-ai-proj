"""ASGI entry point:  uv run uvicorn server.asgi:app --port 8000"""
from .app import create_app
from .bootstrap import ensure_initial_admin

app = create_app()
ensure_initial_admin(app.state.store, app.state.settings)     # first start on a new machine: create the first account
