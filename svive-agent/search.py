"""Ollama embeddings and PostgreSQL hybrid retrieval shared by both entry points."""

import os
import re

import numpy as np
import requests
from pgvector.psycopg import register_vector
from psycopg import sql

from db import EMBED_DIM, FOLDERS, INDEX_EMPTY, chunk_relation, connect, has_chunks

POOL = 30
RRF_K = 60
STOP = set(
    "the and for with what which who how are was were this that from have has "
    "does did can you your our any all into about when where than then there their".split()
)


def embed(texts, prefix="search_document: "):
    if not texts:
        return []
    url = os.getenv("OLLAMA_URL")
    model = os.getenv("OLLAMA_EMBED_MODEL")
    if not url or not model:
        raise ValueError("Set OLLAMA_URL and OLLAMA_EMBED_MODEL.")
    vectors = []
    for offset in range(0, len(texts), 32):
        batch = [prefix + text for text in texts[offset:offset + 32]]
        try:
            response = requests.post(
                f"{url.rstrip('/')}/api/embed",
                json={"model": model, "input": batch},
                timeout=(5, 300),
            )
            response.raise_for_status()
        except requests.Timeout as exc:
            raise ValueError("Ollama embedding request timed out.") from exc
        except requests.ConnectionError as exc:
            raise ValueError("Ollama is not running or cannot be reached.") from exc
        except requests.RequestException as exc:
            raise ValueError("Ollama embedding request failed. Check the URL and installed model.") from exc
        try:
            embedding = np.asarray(response.json()["embeddings"], dtype=np.float32)
            if embedding.shape != (len(batch), EMBED_DIM) or not np.isfinite(embedding).all():
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Ollama must return one {EMBED_DIM}-dimensional embedding per input.") from exc
        vectors.extend(embedding)
    return vectors


def validate_folder(folder):
    if folder is not None and folder not in FOLDERS:
        raise ValueError("Folder must be ratebooks, rating_docs, or pc_code.")


def keyword_terms(question):
    tokens = re.findall(r"[A-Za-z0-9]+", question.lower())
    return list(dict.fromkeys(
        token for token in tokens
        if any(ch.isdigit() for ch in token) or (len(token) > 2 and token not in STOP)
    ))


def hybrid_search(question, folder=None, k=5):
    validate_folder(folder)
    if not isinstance(question, str) or not question.strip() or len(question) > 4000 or "\x00" in question:
        raise ValueError("Query must contain 1 to 4,000 characters of text.")
    if type(k) is not int or k < 1:
        raise ValueError("k must be a positive integer.")
    try:
        threshold = float(os.getenv("MIN_SIMILARITY", "0.55"))
    except ValueError:
        threshold = 0.55
    if not -1 <= threshold <= 1:
        threshold = 0.55
    terms = " | ".join(keyword_terms(question))
    with connect() as conn:
        if not has_chunks(conn):
            return INDEX_EMPTY.copy()
        register_vector(conn)
        relation = chunk_relation(conn, folder)
        vector = embed([question], "search_query: ")[0]
        vector_rows = conn.execute(
            sql.SQL("""SELECT id, file_name, path, location, content, embedding <=> %s AS distance FROM {}
               WHERE embedding IS NOT NULL AND (%s::text IS NULL OR folder = %s)
               ORDER BY distance LIMIT %s""").format(relation),
            (vector, folder, folder, POOL),
        ).fetchall()
        keyword_rows = conn.execute(
            sql.SQL("""SELECT id, file_name, path, location, content, count(*) OVER () FROM {}
               WHERE tsv @@ to_tsquery('simple', %s) AND (%s::text IS NULL OR folder = %s)
               ORDER BY ts_rank_cd(tsv, to_tsquery('simple', %s)) DESC, id LIMIT %s""").format(relation),
            (terms, folder, folder, terms, POOL),
        ).fetchall() if terms else []

    hits = {}
    for source, rows in (("vector", vector_rows), ("keyword", keyword_rows)):
        for rank, (chunk_id, file, path, location, content, _) in enumerate(rows, start=1):
            hit = hits.setdefault(chunk_id, {
                "chunk_id": chunk_id, "file": file, "path": path, "location": location,
                "content": content, "score": 0.0, "sources": [],
            })
            hit["score"] += 1 / (RRF_K + rank)
            hit["sources"].append(source)
    similarity = max((1 - row[-1] for row in vector_rows if row[-1] is not None and np.isfinite(row[-1])),
                     default=None)
    keyword_count = keyword_rows[0][-1] if keyword_rows else 0
    ranked = sorted(hits.values(), key=lambda hit: hit["score"], reverse=True)
    grounded_ids = {row[0] for row in keyword_rows}
    grounded_ids.update(row[0] for row in vector_rows
                        if row[-1] is not None and np.isfinite(row[-1]) and 1 - row[-1] >= threshold)
    for hit in ranked:
        hit["grounded"] = hit["chunk_id"] in grounded_ids
    results = ranked[:k]
    if grounded_ids and not any(hit["grounded"] for hit in results):
        results[-1] = next(hit for hit in ranked if hit["grounded"])
    return {"results": results, "best_vector_similarity": similarity, "keyword_match_count": keyword_count,
            "grounded": (similarity is not None and similarity >= threshold) or keyword_count > 0}
