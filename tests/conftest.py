"""Shared fixtures: a real FastAPI app on a temp SQLite file, with a fake Gemini client."""
import sys
import types as _types

if "sentence_transformers" not in sys.modules:       # tests use fake embedders; never load PyTorch
    _st = _types.ModuleType("sentence_transformers")
    _st.SentenceTransformer = type("SentenceTransformer", (), {})
    sys.modules["sentence_transformers"] = _st

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import rag_core as rc
import tools.search_documents as sd
from server import auth
from server.app import create_app
from server.settings import Settings

SERVER_KEY = "server-gemini-key-123456"      # the server's own key; users never send one
PASSWORD = "correct horse battery"


class FakeGemini:
    """Stands in for `client.models`: first call asks for search_documents, second answers.

    Every call's `contents` is recorded so tests can check what context the model received.
    """

    def __init__(self):
        self.calls = []
        self.api_keys = []      # the api_key each client was created with

    def generate_content(self, model, contents, config):
        types = rc.sdk.types
        if isinstance(contents, str):         # check_connection sends a bare "ping"
            return types.GenerateContentResponse(candidates=[types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text="pong")]))])
        self.calls.append({"model": model, "contents": list(contents)})
        already_called_tool = any(
            p.function_response for c in contents for p in (c.parts or []))
        if not already_called_tool:
            part = types.Part(function_call=types.FunctionCall(
                id="f1", name="search_documents", args={"query": "SparkSession"}))
            content = types.Content(role="model", parts=[part])
        else:
            content = types.Content(role="model", parts=[types.Part(text="A SparkSession is the entry point [1].")])
        return types.GenerateContentResponse(
            candidates=[types.Candidate(content=content)],
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=100, candidates_token_count=10))


@pytest.fixture
def fake_gemini(monkeypatch):
    fake = FakeGemini()
    def client_factory(api_key):
        fake.api_keys.append(api_key)
        return SimpleNamespace(models=fake)
    monkeypatch.setattr(rc, "_client", client_factory)
    monkeypatch.setattr(sd, "retrieve", lambda q, coll, m, k=5, min_score=0.5, owners=None: [
        {"text": "SparkSession is the entry point.", "source": "C:/server/private/dir/x.pdf",
         "page": 2, "score": 0.9}])
    return fake


def make_client(tmp_path, **overrides) -> TestClient:
    overrides.setdefault("gemini_api_key", SERVER_KEY)      # pass gemini_api_key=None to test "no key"
    settings = Settings(database_path=str(tmp_path / "app.db"), **overrides)
    app = create_app(settings, coll=object(), embedder=object(), preload=False)
    return TestClient(app)


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path)


def register(c: TestClient, email="alice@example.com", password=PASSWORD):
    """Create an account the way the administrator does (the app has no sign-up endpoint), then sign in as them.
    Returns the login response (200 + session cookie)."""
    store = c.app.state.store
    if store.get_user_by_email(email.lower()) is None:
        store.create_user(email.lower(), auth.hash_password(password))
    return login(c, email, password)


def login(c: TestClient, email="alice@example.com", password=PASSWORD):
    return c.post("/api/auth/login", json={"email": email, "password": password})


def sse_events(response) -> list[dict]:
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def ask(c: TestClient, message="what is a sparksession?", model="gemini-3.1-flash-lite"):
    return c.post("/api/chat", json={"message": message, "model": model})
