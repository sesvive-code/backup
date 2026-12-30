"""Use the shared batched, resumable RAG index pipeline for Muni Gosu sources."""
from rag.ingestion import sync


def sync_code_batched(store, force: bool = False, progress=None) -> dict:
    """Index Gosu through the same global embedding/Chroma batching path as other sources."""
    if 'rating_code' not in store.config.projects:
        return {'added': 0, 'updated': 0, 'deleted': 0, 'unchanged': 0, 'duplicates': 0, 'errors': []}
    return sync(store, projects=['rating_code'], force=force, progress=progress)
