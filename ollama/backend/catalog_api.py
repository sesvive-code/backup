"""Paginated inventory and dataset selection; explicit demo and local source selection."""
import threading
from typing import Literal
from fastapi import APIRouter, HTTPException, Query
from core.ask_ratebook import DEFAULT_MODEL, RatebookError, find_ratebooks_dir
from core.catalog import Catalog, BookNotFound
from project_paths import DATA_DIR

Dataset = Literal['local', 'demo']
router = APIRouter(prefix='/api/catalog', tags=['Catalog'])
_catalogs = {}
_lock = threading.Lock()


def get_catalog(dataset='local'):
    if dataset not in {'local', 'demo'}:
        raise ValueError('Unknown dataset')
    if dataset=='demo':root=DATA_DIR/'demo'/'ratebooks'
    else:
        from rag.config import load_config
        from pathlib import Path
        root=Path(load_config().projects.get('ratebooks') or find_ratebooks_dir())
    key = (dataset, str(root))
    with _lock:
        if key not in _catalogs:
            _catalogs[key] = Catalog(root, dataset)
        return _catalogs[key]


def selected_store(dataset='local', book_id=None):
    try:
        return get_catalog(dataset).selected_store(book_id)
    except BookNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get('')
def catalog(dataset: Dataset = 'local', q: str = Query('', max_length=200), status: str = Query('', max_length=50),
            page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100), sort: str = 'name'):
    result = get_catalog(dataset).query(q, status, page, page_size, sort)
    return {**result, 'model': DEFAULT_MODEL}


@router.get('/options')
def options(dataset: Dataset = 'local', q: str = Query('', max_length=200), limit: int = Query(30, ge=1, le=100)):
    result = get_catalog(dataset).query(q=q, page_size=limit)
    return {'books': result['books'], 'total': result['total']}


@router.get('/{book_id}')
def book(book_id: str, dataset: Dataset = 'local'):
    try:
        return get_catalog(dataset).record(book_id)
    except RatebookError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
