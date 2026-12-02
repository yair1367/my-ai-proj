"""Constants shared by ingestion (mongodb_rag.py) and querying (rag_core.py / tools/).

Kept in a tiny module with no imports so the chat can start without pulling in the heavy
libraries (LangChain, the ONNX runtime). Ingestion and querying MUST agree on all of these.
"""
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"   # embedding model, 384 dims (run with ONNX Runtime, no PyTorch)
EMBED_CACHE_DEFAULT = ".fastembed_cache"                 # where the model files are kept, next to this file; override with
                                                         # the FASTEMBED_CACHE_DIR environment variable (Docker: /opt/fastembed)
DB_NAME, COLL_NAME = "rag", "chunks"
INDEX_NAME = "vector_index"                              # Atlas Vector Search index name
