"""Settings that are specific to the standalone Rating RAG demo."""
import os

from backend.config.model_config import (
    REASONING_MODEL as FAST_GENERAL_MODEL, CODING_MODEL as CODE_MODEL,
    OLLAMA_KEEP_ALIVE as KEEP_ALIVE,
)

BALANCED_GENERAL_MODEL = os.getenv("OLLAMA_ALTERNATE_MODEL", FAST_GENERAL_MODEL)
EMBEDDING_MODEL = "mxbai-embed-large"
OLLAMA_BASE_URL = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_TIMEOUT_SECONDS = 300

CHAT_ROUTES = {
    "chat": {
        "source_type": None, "top_k": 0, "num_ctx": 1024, "temperature": 0.2,
        "system": "You are a concise, friendly assistant. Keep small talk brief.",
    },
    "docs": {
        "source_type": "docs", "top_k": 3, "num_ctx": 2048, "temperature": 0.2,
        "system": "Answer only from the supplied context. If it does not contain the answer, say so. Cite file names.",
    },
    "ratebook": {
        "source_type": "ratebook", "top_k": 3, "num_ctx": 2048, "temperature": 0,
        "system": "Answer only from the supplied context. Prefer exact parsed table data over raw XML. If absent, say so. Cite table and file names. Format requested XML, rate routine steps, or code snippets in fenced code blocks with an xml, gosu, or java language label as appropriate. Do not invent missing lines.",
    },
    "code": {
        "source_type": "code", "top_k": 3, "num_ctx": 3072, "temperature": 0.1,
        "system": "Answer only from the supplied context. Gosu is similar to Java, but follow the code shown. If absent, say so. Cite file names and locations. Put Gosu/Java code and ordered routine logic in fenced code blocks labeled gosu or java. Preserve identifiers and source behavior; never fabricate implementation details.",
    },
}


def route_settings(route: str, general_model: str, code_model: str) -> dict:
    return {**CHAT_ROUTES[route], "model": code_model if route == "code" else general_model}
