from pymongo import MongoClient
from langchain_community.document_loaders import PyPDFLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from glob import glob
import os
from langchain_core.documents import Document


from config import DB_NAME, COLL_NAME   # shared with the query side (384 dims)

TEXT_EXT = {".txt", ".md", ".csv", ".json", ".sql", ".py", ".log"}

# ---------- loading & chunking ----------
def read_file(path: str):
    # The extension is whatever follows the last dot (".md", ".json", ".PDF" ...), not the last 4 characters.
    ext = os.path.splitext(str(path))[1].lower()
    if ext == ".pdf":
        loader = PyPDFLoader(str(path))
        pages = loader.load()
    elif ext in TEXT_EXT:
        with open(path, "rb") as f:
            raw = f.read()
        try:
            text = raw.decode("utf-8-sig")                      # utf-8, with or without a BOM
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")       # older Windows text files
        text = text.replace("\r\n", "\n").strip()
        pages = [Document(page_content=text, metadata={"source": str(path)})]
    else:
         return None
    
    return [p for p in pages if len(p.page_content.strip()) > 20]
    


# A function that received a list of all file's pages and chuncking them
def chunking(pages: list, overlap = 150, size = 500):
    text_splitter = RecursiveCharacterTextSplitter(chunk_size=size, chunk_overlap=overlap)
    return text_splitter.split_documents(pages)

def embed(chunks: list, model):     # model: anything with .encode(list_of_texts, normalize_embeddings=True)
    vectors = model.encode([c.page_content for c in chunks], normalize_embeddings=True)
    docs_to_db = [{"source": c.metadata.get("source") , "page": c.metadata.get("page") ,"text": c.page_content, "embedding": v.tolist()} for c, v in zip(chunks, vectors)]
    return docs_to_db

def store(docs_to_db , coll):
    coll.insert_many(docs_to_db)
    print("Inserted to Atlas db")


if __name__ == "__main__":
    import sys

    # Input: one or more file paths on the command line, e.g.
    #   uv run python mongodb_rag.py C:/docs/guide.pdf C:/docs/other.pdf
    paths = sys.argv[1:]
    if not paths:
        raise SystemExit("Usage: python mongodb_rag.py <file> [<file> ...]")

    uri = os.environ.get("MONGODB_URI")
    if not uri:
        raise SystemExit("MONGODB_URI is not set.")

    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    client.admin.command("ping")
    coll = client[DB_NAME][COLL_NAME]
    import resources
    model = resources.lazy_embedder()        # ONNX Runtime embedder (same model as before, no PyTorch)

    for path in paths:
        print(f"--- {path}")
        pages = read_file(path)
        if not pages:
            print("skipped: unsupported file type or no readable text")
            continue
        print("read file successfully")

        chunks = chunking(pages)
        print("chunked file successfully")

        docs = embed(chunks, model)
        print("Embeded successfully")

        for d in docs:
            d["owner"] = "shared"          # documents ingested here are searchable by every user
        coll.delete_many({"source": path})   # re-running on the same file replaces it instead of duplicating
        store(docs, coll)
        print("Stored in Atlas DB successfully")



