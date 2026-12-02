"""The ONNX embedding adapter (resources.OnnxEmbedder) and the 'no PyTorch' guarantee."""
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

import resources
from config import EMBED_CACHE_DEFAULT, MODEL_NAME

ROOT = Path(__file__).resolve().parent.parent


class FakeTextEmbedding:
    """Stands in for fastembed.TextEmbedding: returns un-normalised 4-dim vectors."""
    instances = []
    fail_local_only = False

    def __init__(self, model_name, cache_dir=None, local_files_only=False, **_):
        if local_files_only and FakeTextEmbedding.fail_local_only:
            raise ValueError("not cached")
        self.args = dict(model_name=model_name, cache_dir=cache_dir, local_files_only=local_files_only)
        FakeTextEmbedding.instances.append(self)

    def embed(self, items):
        for i, _ in enumerate(items):
            yield np.array([3.0, 4.0 + i, 0.0, 1.0], dtype=np.float64)


@pytest.fixture
def fake_fastembed(monkeypatch):
    import fastembed
    FakeTextEmbedding.instances = []
    FakeTextEmbedding.fail_local_only = False
    monkeypatch.setattr(fastembed, "TextEmbedding", FakeTextEmbedding)
    return FakeTextEmbedding


def test_string_gives_1d_unit_vector(fake_fastembed):
    v = resources.OnnxEmbedder("m", "c").encode("hello", normalize_embeddings=True)
    assert v.shape == (4,) and v.dtype == np.float32
    assert np.linalg.norm(v) == pytest.approx(1.0, abs=1e-6)


def test_list_gives_2d_unit_rows(fake_fastembed):
    m = resources.OnnxEmbedder("m", "c").encode(["a", "b", "c"])
    assert m.shape == (3, 4)
    assert np.allclose(np.linalg.norm(m, axis=1), 1.0, atol=1e-6)


def test_empty_list_and_tolist(fake_fastembed):
    emb = resources.OnnxEmbedder("m", "c")
    assert emb.encode([]).shape[0] == 0
    assert isinstance(emb.encode("x").tolist()[0], float)      # what search_documents / embed() rely on


def test_uses_cache_offline_first_then_downloads(fake_fastembed):
    resources.OnnxEmbedder("m", "cache-dir")
    assert fake_fastembed.instances[-1].args["local_files_only"] is True
    fake_fastembed.fail_local_only = True
    resources.OnnxEmbedder("m", "cache-dir")
    last = fake_fastembed.instances[-1].args
    assert last["local_files_only"] is False and last["cache_dir"] == "cache-dir"


def test_cache_dir_env_override(monkeypatch):
    monkeypatch.setenv("FASTEMBED_CACHE_DIR", "/somewhere")
    assert resources.embed_cache_dir() == "/somewhere"
    monkeypatch.delenv("FASTEMBED_CACHE_DIR")
    assert resources.embed_cache_dir().endswith(EMBED_CACHE_DEFAULT)


def test_importing_the_app_does_not_import_torch():
    code = ("import sys, mongodb_rag, resources, rag_core, server.app;"
            "bad=[m for m in ('torch','transformers','sentence_transformers') if m in sys.modules];"
            "sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-500:]


def test_real_model_if_cached():
    cache = Path(resources.embed_cache_dir())
    if not cache.exists() or not any(cache.iterdir()):
        pytest.skip("embedding model not cached on this machine")
    emb = resources.OnnxEmbedder(MODEL_NAME, str(cache))
    q, near, far = emb.encode(["how do I reset my password",
                               "steps to change your account password",
                               "the quarterly revenue of the retail division"])
    assert q.shape == (384,)
    assert np.linalg.norm(q) == pytest.approx(1.0, abs=1e-5)
    assert float(q @ near) > float(q @ far)
