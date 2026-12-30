"""Retrieval diagnostics; explicit background index jobs live in rag_maintenance."""
import logging
from fastapi import APIRouter, HTTPException
from backend.schemas import RetrievalQuery
from rag.access import safe_source
from rag.answering import pack_evidence, source_records

router = APIRouter(prefix='/api/rag', tags=['Retrieval'])
logger = logging.getLogger(__name__)


def retrieval_service():
    try:
        from rag.service import get_service
        return get_service()
    except Exception as exc:
        logger.warning('RAG initialization failed: %s', type(exc).__name__)
        raise HTTPException(status_code=503, detail='RAG unavailable. Check configuration, migrations and server logs.') from exc


@router.get('/status')
def status():
    service = retrieval_service()
    try:
        chunks = service.store.chunks()
        fresh = sum(safe_source(c.meta, service.config.projects) for c in chunks)
        return {'backend': service.config.backend, 'index_directory': str(service.config.directory), 'embedding_model': service.config.embedding_model,
                'embedding_revision': service.store.revision, 'files': len(service.store.file_state()),
                'chunks': len(chunks), 'eligible_chunks': fresh, 'needs_reindex': fresh != len(chunks),
                'generation': service.store.generation(), 'auto_refresh': service.config.auto_refresh,
                'projects': sorted(service.config.projects),
                'vector_search': service.config.vector_search if service.config.backend == 'postgres' else 'chroma',
                'ready': fresh > 0}
    except Exception as exc:
        logger.warning('RAG status failed: %s', type(exc).__name__)
        raise HTTPException(status_code=503, detail='RAG storage unavailable. Check the server logs.') from exc


@router.post('/search')
def search(payload: RetrievalQuery):
    service = retrieval_service()
    if payload.project and payload.project not in service.config.projects:
        raise ValueError('Choose a configured project.')
    filters = {k: v for k, v in payload.model_dump(exclude={'question'}, exclude_none=True).items() if v}
    try:
        result = service.search(payload.question, filters)
    except ValueError:
        raise
    except Exception as exc:
        logger.warning('RAG search failed: %s', type(exc).__name__)
        raise HTTPException(status_code=503, detail='Retrieval failed. Check the server logs.') from exc
    sources = pack_evidence(source_records(result), service.config.max_context_chars)
    return {'sources': sources, 'notices': result['notices'], 'mode': result.get('mode', 'hybrid'),
            'cached': result['cached'], 'latency_ms': round(result['latency_ms'], 2)}
