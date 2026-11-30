"""
Lazy, thread-safe loading of the slow resources, so the chat prompt appears instantly.

Measured startup costs: sentence-transformers/PyTorch import ~16 s, Atlas connect ~6 s,
Gemini SDK import ~1.5 s. None are needed until the model is called or a search runs, so they are
wrapped in `Lazy` proxies that load on first use (or in a background thread via preload_async,
while the user is still typing the first question).
"""
import threading

from config import COLL_NAME, DB_NAME, MODEL_NAME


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


def lazy_embedder() -> Lazy:
    def load():
        from sentence_transformers import SentenceTransformer
        try:    # cached copy: skips the network check against the Hugging Face hub
            return SentenceTransformer(MODEL_NAME, local_files_only=True)
        except Exception:
            return SentenceTransformer(MODEL_NAME)      # first run: download
    return Lazy(load, "embedding model")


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
