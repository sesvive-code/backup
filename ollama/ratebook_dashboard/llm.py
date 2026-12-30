"""Optional, user-triggered Ollama explanations with SQLite result caching."""
from __future__ import annotations

import hashlib
import json

from .config import OLLAMA_MODEL, OLLAMA_TIMEOUT_SECONDS, OLLAMA_URL


SYSTEM_PROMPT = """You explain Guidewire rating metadata for a software engineer.
Use ONLY the provided parsed summary as evidence. Do not infer business behavior,
premium impact, execution order, or missing inputs. If the summary does not
support a section, write exactly: Not found in the data.
Return these headings: Purpose, Inputs, How it is applied, Where it fits in
rating, Risks. Distinguish facts in the summary from cautious explanation."""


def cache_key(entity_type: str, entity_key: str, summary: dict) -> str:
    raw = json.dumps({"model": OLLAMA_MODEL, "type": entity_type, "key": entity_key,
                      "summary": summary}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def cached_explanation(conn, entity_type: str, entity_key: str, summary: dict) -> str | None:
    key = cache_key(entity_type, entity_key, summary)
    row = conn.execute("SELECT response FROM explain_cache WHERE input_hash=?", (key,)).fetchone()
    return row[0] if row else None


def explain_stream(conn, entity_type: str, entity_key: str, summary: dict):
    """Yield explanation chunks, then persist the finished response."""
    key = cache_key(entity_type, entity_key, summary)
    cached = conn.execute("SELECT response FROM explain_cache WHERE input_hash=?", (key,)).fetchone()
    if cached:
        yield cached[0]
        return
    evidence = json.dumps(summary, ensure_ascii=False, default=str)
    if not summary or len(evidence) < 5:
        yield "Not found in the data."
        return
    try:
        import ollama
        client = ollama.Client(host=OLLAMA_URL, timeout=OLLAMA_TIMEOUT_SECONDS)
        stream = client.chat(model=OLLAMA_MODEL, stream=True, keep_alive="30m", options={"temperature": 0.1, "num_ctx": 2048},
                             messages=[{"role": "system", "content": SYSTEM_PROMPT},
                                       {"role": "user", "content": f"Item type: {entity_type}\nItem key: {entity_key}\nParsed summary only:\n{evidence}"}])
        chunks = []
        for response in stream:
            token = response.message.content or ""
            if token:
                chunks.append(token)
                yield token
        answer = "".join(chunks).strip()
        with conn:
            conn.execute("""INSERT OR REPLACE INTO explain_cache
                (input_hash,entity_type,entity_key,model,summary_json,response)
                VALUES(?,?,?,?,?,?)""",
                (key, entity_type, entity_key, OLLAMA_MODEL, evidence, answer))
    except Exception as exc:
        yield f"\n\nOllama explanation unavailable: {exc}. Start Ollama and run `ollama pull {OLLAMA_MODEL}` if the model is missing."
