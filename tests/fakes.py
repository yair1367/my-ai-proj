"""In-memory stand-ins for Atlas and the embedding model, plus a tiny PDF builder.

FakeColl implements just enough of a pymongo collection: insert_many, delete_many (with $in / $or), count_documents
and an aggregate() that really applies $vectorSearch's `filter`, ranks by cosine similarity and returns Atlas-style
scores ((1 + cos) / 2). That lets tests prove that one user's search can never return another user's passages.
"""
import re
import threading
import zlib

import numpy as np


class FakeEmbedder:
    """Bag-of-words hashing into 32 dimensions: similar words -> similar vectors, fully deterministic."""
    DIM = 32

    def __init__(self):
        self.gate: threading.Event | None = None      # tests can set it to hold embedding until released
        self.calls = 0

    def encode(self, texts, normalize_embeddings=True, **kwargs):
        single = isinstance(texts, str)
        items = [texts] if single else list(texts)
        self.calls += 1
        if self.gate is not None:
            assert self.gate.wait(10), "embedder gate was never released"
        rows = []
        for text in items:
            v = np.zeros(self.DIM)
            for word in re.findall(r"[a-z0-9]+", text.lower()):
                v[zlib.crc32(word.encode()) % self.DIM] += 1.0
            norm = np.linalg.norm(v)
            rows.append(v / norm if norm else v)
        arr = np.array(rows)
        return arr[0] if single else arr


def _match(flt: dict, doc: dict) -> bool:
    for key, want in flt.items():
        if key == "$or":
            if not any(_match(f, doc) for f in want):
                return False
        elif isinstance(want, dict) and "$in" in want:
            if doc.get(key) not in want["$in"]:
                return False
        elif doc.get(key) != want:
            return False
    return True


class FakeColl:
    def __init__(self):
        self.docs: list[dict] = []
        self.insert_calls = 0
        self.fail_insert_on_call: int | None = None
        self.deleted: list[dict] = []
        self.pipelines: list[list] = []

    def insert_many(self, docs):
        self.insert_calls += 1
        if self.fail_insert_on_call == self.insert_calls:
            raise RuntimeError("atlas is down")
        self.docs.extend(dict(d) for d in docs)

    def delete_many(self, flt):
        self.deleted.append(flt)
        keep = [d for d in self.docs if not _match(flt, d)]
        n = len(self.docs) - len(keep)
        self.docs = keep
        return type("R", (), {"deleted_count": n})()

    def count_documents(self, flt):
        return sum(1 for d in self.docs if _match(flt, d))

    def aggregate(self, pipeline):
        self.pipelines.append(pipeline)
        stage = pipeline[0]["$vectorSearch"]
        qvec = np.array(stage["queryVector"])
        candidates = [d for d in self.docs if "embedding" in d and _match(stage.get("filter", {}), d)]
        scored = sorted(((float(np.dot(qvec, np.array(d["embedding"]))), d) for d in candidates),
                        key=lambda t: t[0], reverse=True)[:stage["limit"]]
        wanted = {k for k, v in pipeline[1]["$project"].items() if v == 1}
        return [{**{k: d.get(k) for k in wanted}, "score": (1 + cos) / 2} for cos, d in scored]


def make_pdf(texts: list[str]) -> bytes:
    """A minimal valid PDF with one line of text per page (avoid parentheses in the text)."""
    n = len(texts)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n))
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode(),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(texts):
        content_id = 5 + 2 * i
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content_id} 0 R "
                       f"/Resources << /Font << /F1 3 0 R >> >> >>".encode())
        stream = f"BT /F1 12 Tf 72 700 Td ({text}) Tj ET".encode() if text else b""
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out
