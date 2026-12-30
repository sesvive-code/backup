"""Shared bounded embedding batches for local and PostgreSQL stores."""
import hashlib
import math

from backend.llm.embedding_service import embed_batch
from backend.llm.ollama_manager import canonical_tag


def verify_revision(config, revision, client):
    if revision == 'unverified':
        return
    models = client.list().models
    installed = next((model for model in models if model.model and
                      canonical_tag(model.model) == canonical_tag(config.embedding_model)), None)
    if installed is None or installed.digest != revision:
        raise ValueError('Installed embedding model differs from pinned revision; restore it or build a new index')


def embed_cached(config, revision, embedder, client, texts, load, save, purpose='document', progress=None):
    if purpose not in {'document', 'query'}:
        raise ValueError('Invalid embedding purpose')
    prefix = config.document_prefix if purpose == 'document' else config.query_prefix
    texts = [prefix + text for text in texts]
    keys = [hashlib.sha256((config.embedding_model + '\0' + revision + '\0' + text).encode()).hexdigest()
            for text in texts]
    cached = load(set(keys))
    missing = {key: text for key, text in zip(keys, texts) if key not in cached}
    entries = list(missing.items())
    if progress and entries:
        progress(0, len(entries))
    if entries and not embedder:
        verify_revision(config, revision, client)
    for offset in range(0, len(entries), config.embedding_batch_size):
        batch = entries[offset:offset + config.embedding_batch_size]
        values = [text for _, text in batch]
        vectors = (embedder(values) if embedder else
                   embed_batch(config, values, client))
        if len(vectors) != len(values):
            raise ValueError('Embedding count mismatch')
        if any(not vector or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                                 for v in vector) for vector in vectors):
            raise ValueError('Embedding contains empty or non-finite vectors')
        if any(not any(vector) for vector in vectors):
            raise ValueError('Embedding contains a zero vector')
        if len({len(vector) for vector in vectors}) != 1:
            raise ValueError('Embedding dimensions differ within a batch')
        updates = {key: vector for (key, _), vector in zip(batch, vectors)}
        save(updates)
        cached.update(updates)
        if progress:
            progress(min(offset + len(batch), len(entries)), len(entries))
    return [cached[key] for key in keys]
