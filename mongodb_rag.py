from pymongo import MongoClient
from langchain_community.document_loaders import PyPDFLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from glob import glob
from sentence_transformers import SentenceTransformer
import os
from langchain_core.documents import Document


MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"   # 384 dims
DB_NAME, COLL_NAME = "rag", "chunks"

TEXT_EXT = {".txt", ".md", ".csv", ".json", ".sql", ".py", ".log"}

# ---------- loading & chunking ----------
def read_file(path: str):
    ext = path[-4:]
    print(ext)
    if ext == ".pdf":
        loader = PyPDFLoader(path)
        pages = loader.load()
    elif ext in TEXT_EXT:
        text = path.read_text(encoding="utf-8", errors="ignore").replace("\r\n", "\n").strip()
        pages = [Document(page_content=text, metadata={"source": str(path)})]
    else:
         return None
    
    return [p for p in pages if len(p.page_content.strip()) > 20]
    


# A function that received a list of all file's pages and chuncking them
def chunking(pages: list, overlap = 150, size = 500):
    text_splitter = RecursiveCharacterTextSplitter(chunk_size=size, chunk_overlap=overlap)
    return text_splitter.split_documents(pages)

def embed(chunks: list, model: SentenceTransformer):
    vectors = model.encode([c.page_content for c in chunks], normalize_embeddings=True)
    docs_to_db = [{"source": c.metadata.get("source") , "page": c.metadata.get("page") ,"text": c.page_content, "embedding": v.tolist()} for c, v in zip(chunks, vectors)]
    return docs_to_db

def store(docs_to_db , coll):
    coll.insert_many(docs_to_db)
    print("Inserted to Atlas db")


if __name__ == "__main__":

    uri = os.environ.get("MONGODB_URI")
    if not uri:
        raise SystemExit("MONGODB_URI is not set.")
    
    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    client.admin.command("ping")
    coll = client[DB_NAME][COLL_NAME]
    model = SentenceTransformer(MODEL_NAME)

    
    pages = read_file('C:/Users/YairShapira/Tests/Spark_PySpark_Cheat_Sheet.pdf')
    print("read file successfully")

    chunks = chunking(pages)
    print("chunked file successfully")

    docs = embed(chunks, model)
    print("Embeded successfully")

    store(docs, coll)
    print("Stored in Atlas DB successfully")



