"""Shared types for model-callable tools."""
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class ToolContext:
    """Everything a tool may need, built once per user question by the loop."""
    coll: Any                      # MongoDB collection holding the embedded chunks
    embedder: Any                  # embedding model (resources.OnnxEmbedder) used for ingestion and queries
    k: int = 3                     # passages returned per search
    min_score: float = 0.8        # minimum Atlas cosine score
    sources: list = field(default_factory=list)   # passages retrieved this turn (for citations)
    services: Any = None           # web-app services for tools that need them (database tools); None in the CLI
    owners: list | None = None     # passage owners this user may search ("shared", "user:<id>"); None = all (CLI)

@dataclass
class Tool:
    """One tool the LLM can call.

    parameters : JSON Schema for the arguments ("type": "object", ...). Keep it simple
                 (no additionalProperties) - Gemini accepts a subset of JSON Schema.
    run        : (arguments: dict, ctx: ToolContext) -> str. The returned text goes back
                 to the model as the tool result.
    label      : (arguments: dict) -> str, short human text shown in the UI / terminal.
    """
    name: str
    description: str
    parameters: dict
    run: Callable[[dict, ToolContext], str]
    label: Callable[[dict], str] = lambda args: ""

    @property
    def schema(self) -> dict:
        """OpenAI-style function schema (handy for inspection and tests). rag_core.py builds the
        Gemini FunctionDeclaration straight from name / description / parameters."""
        return {"type": "function",
                "function": {"name": self.name, "description": self.description,
                             "parameters": self.parameters}}
