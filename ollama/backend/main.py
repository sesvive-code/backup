"""Run with: uvicorn backend.main:app --reload --host 127.0.0.1."""
import logging
import asyncio
import base64
import binascii
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from backend import services
from backend.schemas import Assessment, Question
from backend.rag_api import router as rag_router
from backend.workspace_state import router as workspace_state_router
from backend.rag_maintenance import router as maintenance_router
from backend.uploads import router as uploads_router
from backend.routines_api import router as routines_router
from backend.settings import Settings
from backend.workspace_api import router as workspace_router
from backend.catalog_api import router as catalog_router, selected_store, get_catalog, Dataset

logger = logging.getLogger(__name__)
MAX_BODY = 64000
settings = Settings.from_env()
rag_slots = asyncio.Semaphore(settings.max_concurrent_rag)

@asynccontextmanager
async def lifespan(app):
    if settings.environment == 'production':
        from rag.config import load_config
        from rag.service import get_service
        config = load_config()
        if config.backend != 'postgres' or config.auto_refresh:
            raise ValueError('Production requires backend=postgres and auto_refresh=false; index using a separate CLI job')
        await asyncio.to_thread(get_service)
    from backend.rag_maintenance import resume_maintenance, close_maintenance
    await asyncio.to_thread(resume_maintenance)
    from backend.uploads import resume_uploads, close_uploads
    await asyncio.to_thread(resume_uploads)
    try:
        yield
    finally:
        await asyncio.to_thread(close_maintenance)
        await asyncio.to_thread(close_uploads)
        from rag.service import close_service
        close_service()
        from assistant.web_service import close_live_tools
        close_live_tools()


app = FastAPI(lifespan=lifespan, docs_url='/docs' if settings.environment != 'production' else None,
              redoc_url='/redoc' if settings.environment != 'production' else None,
              openapi_url='/openapi.json' if settings.environment != 'production' else None,
              title='Ratebook Desk API', version='1.0.0', description='Local XML ratebook exploration, comparison, Q&A and migration planning.')
app.include_router(rag_router)
app.include_router(workspace_state_router)
app.include_router(maintenance_router)
app.include_router(uploads_router)
app.include_router(workspace_router)
app.include_router(catalog_router)
app.include_router(routines_router)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))

@app.middleware('http')
async def local_requests(request: Request, call_next):
    # Browser-native Basic authentication protects HTML and API together. Deploy
    # behind TLS; use the organization's authenticated gateway for named-user SSO.
    if settings.username and request.url.path != '/api/health':
        try:
            scheme, encoded = request.headers.get('authorization', '').split(' ', 1)
            if scheme.lower() != 'basic':
                raise ValueError('Unsupported authentication')
            supplied_user, supplied_password = base64.b64decode(encoded, validate=True).decode('utf-8').split(':', 1)
            valid = (secrets.compare_digest(supplied_user.encode(), settings.username.encode()) &
                     secrets.compare_digest(supplied_password.encode(), settings.password.encode()))
        except (ValueError, UnicodeDecodeError, binascii.Error):
            valid = False
        if not valid:
            return JSONResponse({'error': 'Authentication required.'}, status_code=401,
                                headers={'WWW-Authenticate': 'Basic realm="Ratebook Desk", charset="UTF-8"'})
    # Same-origin writes also preserve the local development trust boundary.
    origin = request.headers.get('origin')
    if origin and origin != f'{request.url.scheme}://{request.headers.get("host", "")}':
        return JSONResponse({'error': 'Cross-origin requests are not allowed. Use the frontend proxy.'}, status_code=403)
    queries = {'/api/books': set(), '/api/explorer': {'edition','book_id','dataset'}, '/api/compare': {'a','b','a_id','b_id','dataset'}, '/api/routines': {'edition','book_id','dataset'}}
    if request.url.path.startswith('/api/routines/'):
        queries[request.url.path] = {'edition','book_id','dataset'}
    if request.method == 'GET' and request.url.path in queries:
        keys = list(request.query_params)
        if set(keys) - queries[request.url.path] or any(len(request.query_params.getlist(k)) != 1 for k in keys):
            return JSONResponse({'error': 'Invalid query parameters.'}, status_code=400)
    if request.method in {'POST', 'PUT', 'PATCH'}:
        upload = request.url.path == '/api/uploads' and request.method == 'POST'
        expected_type = 'multipart/form-data' if upload else 'application/json'
        body_limit = 20_064_000 if upload else MAX_BODY
        if request.headers.get('content-type', '').split(';')[0].strip() != expected_type:
            return JSONResponse({'error': 'Send multipart form data.' if upload else 'Send JSON with Content-Type application/json.'}, status_code=415)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > body_limit:
                return JSONResponse({'error': 'Upload request exceeds 20 MB.' if upload else 'Request must be under 64,000 bytes.'}, status_code=413)
        request._body = bytes(body)
    guarded = request.url.path in {'/api/ask','/api/insights/ask','/api/knowledge/ask','/api/agent/ask','/api/agent/approve'} or request.url.path.startswith('/api/rag/') or (request.method=='POST' and request.url.path.startswith('/api/uploads'))
    if guarded and rag_slots.locked():
        return JSONResponse({'error': 'Retrieval capacity is busy. Retry shortly.'}, status_code=429,
                            headers={'Retry-After': '5'})
    if guarded:
        await rag_slots.acquire()
    try:
        response = await call_next(request)
    finally:
        if guarded:
            rag_slots.release()
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Cache-Control'] = 'no-store'
    if request.url.path not in {'/docs', '/redoc', '/docs/oauth2-redirect'}:
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    return response

@app.exception_handler(HTTPException)
async def http_error(request, exc):
    return JSONResponse({'error': str(exc.detail)}, status_code=exc.status_code, headers=exc.headers)

@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    return JSONResponse({'error': '; '.join(f'{".".join(map(str, e["loc"]))}: {e["msg"]}' for e in exc.errors())}, status_code=422)

@app.exception_handler(ValueError)
async def invalid_input(request, exc):
    return JSONResponse({'error': str(exc)}, status_code=400)

@app.exception_handler(services.RatebookError)
@app.exception_handler(OSError)
async def unavailable(request, exc):
    return JSONResponse({'error': str(exc)}, status_code=503)

@app.exception_handler(Exception)
async def unexpected(request, exc):
    logger.error('API request failed', exc_info=exc)
    return JSONResponse({'error': 'Request failed. Check the server logs for details.'}, status_code=500)

@app.get('/api/health', tags=['System'])
def health():
    return {'status': 'ok'}

@app.get('/api/ready', tags=['System'])
def ready():
    from backend.rag_api import retrieval_service
    service = retrieval_service()
    try:
        counts = service.store.counts()
        generation = service.store.generation()
    except Exception:
        return JSONResponse({'error': 'RAG storage is unavailable.'}, status_code=503)
    if not counts['chunks']:
        return JSONResponse({'error': 'The RAG index has not been populated.'}, status_code=503)
    return {'status': 'ready', 'backend': service.config.backend, 'indexed_files': counts['files'], 'indexed_chunks': counts['chunks'], 'generation': generation}

@app.get('/api/books', tags=['Ratebooks'])
def books():
    return services.book_inventory()

@app.get('/api/explorer', tags=['Ratebooks'])
def explorer(edition: int | None = None, book_id: str | None = None, dataset: Dataset = 'local'):
    if book_id or dataset == 'demo':
        store, book = selected_store(dataset, book_id)
        if edition is not None and edition != book.edition:
            raise ValueError('Edition does not match selected book')
        return {**services.explorer_data({'edition':[str(book.edition)]}, store), 'book_id':book.book_id, 'book_name':book.name}
    return services.explorer_data({} if edition is None else {'edition': [str(edition)]})

@app.get('/api/compare', tags=['Ratebooks'])
def compare(a: int | None = None, b: int | None = None, a_id: str | None = None, b_id: str | None = None, dataset: Dataset = 'local'):
    if a_id or b_id or dataset == 'demo':
        if not a_id or not b_id or a_id == b_id:
            raise ValueError('Choose two different book IDs')
        catalog = get_catalog(dataset)
        left, right = catalog.record(a_id), catalog.record(b_id)
        return {'a':left['edition'],'b':right['edition'],'a_book':left,'b_book':right,
                'comparison':services.compare_books(catalog.load(left), catalog.load(right))}
    return services.comparison_data({key: [str(value)] for key, value in {'a': a, 'b': b}.items() if value is not None})

@app.post('/api/ask', tags=['Assistant'])
def ask(payload: Question):
    # Synchronous route runs blocking XML/model work in FastAPI's thread pool.
    return services.answer_question(payload.model_dump())

@app.post('/api/insights/ask', tags=['Assistant'])
def insights_ask(payload: Question):
    from backend.insights import answer_book_insight
    return answer_book_insight(payload)


@app.post('/api/assessment', tags=['Migration'])
def assessment(payload: Assessment):
    data = payload.model_dump(exclude_none=True)
    dataset, book_id = data.pop('dataset', 'local'), data.pop('book_id', None)
    if book_id or dataset == 'demo':
        store, book = selected_store(dataset, book_id)
        if 'edition' in data and data['edition'] != book.edition:
            raise ValueError('Edition does not match selected book')
        data['edition'] = book.edition
        result = services.assess(store, data)
        result['scope'].update(book_id=book.book_id, book_name=book.name)
        result['inputs'].update(book_id=book.book_id, dataset=dataset)
        return result
    return services.assess(services.get_store(), data)

@app.api_route('/api/{path:path}', methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH'], include_in_schema=False)
def missing_api(path: str):
    return JSONResponse({'error': 'Not found.'}, status_code=404)

DIST = Path(__file__).resolve().parents[1] / 'frontend' / 'dist'
if DIST.is_dir():
    app.mount('/', StaticFiles(directory=DIST, html=True), name='frontend')
