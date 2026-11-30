"""search_documents: cosine-similarity vector search over the chunks stored in MongoDB Atlas."""
import os

from config import INDEX_NAME   # the Atlas Vector Search index (path "embedding", 384 dims, cosine)

from .base import Tool, ToolContext


def retrieve(question: str, coll, model, k: int = 5, min_score: float = 0.5, owners=None) -> list:
    """Cosine-similarity search. Atlas scores cosine as (1 + cos) / 2, so 0.5 means unrelated.

    `owners` limits the search to passages whose `owner` is in the list (the web app passes the shared
    documents plus the signed-in user's own uploads). None searches everything (the CLI). Filtering needs
    the `owner` field to be declared as a filter in the Atlas vector index (see DEPLOY.md).
    """
    qvec = model.encode(question, normalize_embeddings=True).tolist()
    stage = {
        "index": INDEX_NAME,
        "path": "embedding",
        "queryVector": qvec,
        "numCandidates": max(100, k * 20),
        "limit": k,
    }
    if owners:
        stage["filter"] = {"owner": {"$in": list(owners)}}
    pipeline = [
        {"$vectorSearch": stage},
        {"$project": {"_id": 0, "text": 1, "source": 1, "page": 1, "owner": 1,
                      "score": {"$meta": "vectorSearchScore"}}},
    ]
    return [h for h in coll.aggregate(pipeline) if h["score"] >= min_score]


def run(args: dict, ctx: ToolContext) -> str:
    """Run one search and format passages for the model. Citation numbers stay unique
    across all searches in a turn because ctx.sources accumulates."""
    query = (args.get("query") or "").strip()
    if not query:
        return "Error: the 'query' argument is required."
    hits = retrieve(query, ctx.coll, ctx.embedder, k=ctx.k, min_score=ctx.min_score, owners=ctx.owners)
    if not hits:
        return "No relevant passages found for this query."
    blocks = []
    for h in hits:
        ctx.sources.append(h)
        where = os.path.basename(h.get("source") or "unknown")
        if h.get("page") is not None:
            where += f", page {h['page'] + 1}"          # PyPDFLoader pages are 0-based
        blocks.append(f"[{len(ctx.sources)}] ({where})\n{h['text']}")
    return "\n\n".join(blocks)


TOOL = Tool(
    name="search_documents",
    description=(
        "Semantic (vector) search over the user's ingested documents stored in MongoDB "
        "Atlas. Returns the most relevant passages with file name and page number. "
        "Use it for questions about the contents of the user's documents."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "A standalone search query. Rephrase from the conversation "
                               "so it makes sense without any earlier context.",
            },
        },
        "required": ["query"],
    },
    run=run,
    label=lambda args: f"searched documents: {args.get('query', '')!r}",
)
