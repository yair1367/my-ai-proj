"""
Lazy, thread-safe loading of the slow resources, so the chat prompt appears instantly.

Measured startup costs: Atlas connect ~6 s, Gemini SDK import ~1.5 s, and the embedding model (ONNX Runtime,
cached) ~2 s to import and load, ~230 MB peak RAM. (It used to be a PyTorch import of ~16 s.) None are needed until the model is called or a
search runs, so they are wrapped in `Lazy` proxies that load on first use (or in a background thread via
preload_async, while the user is still typing the first question).
"""
import os
import threading
from pathlib import Path

from config import COLL_NAME, DB_NAME, EMBED_CACHE_DEFAULT, MODEL_NAME


class Lazy:
    """Transparent proxy: attribute access loads the real object on first use.

    Failures are not cached, so a later call retries (e.g. after you fix Atlas access).
    """

    def __init__(self, factory, name: str = "resource"):
        self._factory = factory
        self._name = name
        self._obj = None
        self._lock = threading.Lock()

    def ensure_loaded(self):
        if self._obj is None:
            with self._lock:                 # background preload and main thread never double-load
                if self._obj is None:
                    self._obj = self._factory()
        return self._obj

    @property
    def loaded(self) -> bool:
        return self._obj is not None

    def __getattr__(self, attr):             # only called when normal lookup fails
        if attr.startswith("_"):
            raise AttributeError(attr)
        return getattr(self.ensure_loaded(), attr)


def embed_cache_dir() -> str:
    """Where the embedding model files live: FASTEMBED_CACHE_DIR (read when needed, so a .env file works),
    else a folder next to the project, so they are not lost with the temp folder."""
    return os.environ.get("FASTEMBED_CACHE_DIR") or str(Path(__file__).resolve().parent / EMBED_CACHE_DEFAULT)


class OnnxEmbedder:
    """Text embeddings with ONNX Runtime (via fastembed): the same model as before, without PyTorch.

    Offers the one method the app already used on the PyTorch model, so no caller changed:
        encode("a question")        -> 1-D float32 array (384 numbers)
        encode(["a", "b", ...])     -> 2-D float32 array, one row per text
    Vectors are always unit length (normalised here, not left to the library), which is what the cosine search expects.
    """

    def __init__(self, model_name: str, cache_dir: str):
        from fastembed import TextEmbedding
        try:    # cached copy first: no network needed once the ~90 MB model has been downloaded
            self._model = TextEmbedding(model_name=model_name, cache_dir=cache_dir, local_files_only=True)
        except Exception:
            self._model = TextEmbedding(model_name=model_name, cache_dir=cache_dir)     # first run: download

    def encode(self, texts, normalize_embeddings: bool = True, **_ignored):
        import numpy as np
        single = isinstance(texts, str)
        items = [texts] if single else list(texts)
        if not items:
            return np.empty((0, 0), dtype=np.float32)
        vectors = np.asarray(list(self._model.embed(items)), dtype=np.float32)
        if normalize_embeddings:
            vectors = vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
        return vectors[0] if single else vectors


def lazy_embedder() -> Lazy:
    return Lazy(lambda: OnnxEmbedder(MODEL_NAME, embed_cache_dir()), "embedding model")


def lazy_collection(uri: str) -> Lazy:
    def load():
        from pymongo import MongoClient
        client = MongoClient(uri, serverSelectionTimeoutMS=5000)
        client.admin.command("ping")                    # fail with a clear error on bad URI / network access
        return client[DB_NAME][COLL_NAME]
    return Lazy(load, "Atlas connection")


def _safe_load(z: Lazy) -> None:
    try:
        z.ensure_loaded()
    except Exception:
        pass        # surfaces (and is retried) when the resource is actually used


def preload_async(*lazies: Lazy) -> threading.Thread:
    """Warm resources in the background. The FIRST one loads alone (give it the one every
    question needs: the Gemini SDK), so it is not slowed by the CPU-heavy PyTorch import; the rest
    then load in parallel, so the Atlas network wait overlaps with the embedding-model load."""
    first, rest = lazies[0], lazies[1:]

    def work():
        _safe_load(first)
        threads = [threading.Thread(target=_safe_load, args=(z,), daemon=True) for z in rest]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    t = threading.Thread(target=work, daemon=True, name="preload")
    t.start()
    return t
