"""Read-only routine exploration directly from ratebook exports; no model calls."""
import logging
import xml.etree.ElementTree as ET
from zipfile import BadZipFile

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from core.ask_ratebook import RatebookError, get_store, rating_source_search
from core.ratebook_excel import workbook_routine_search
from backend.catalog_api import selected_store, Dataset

router = APIRouter(prefix='/api/routines', tags=['Rate routines'])
logger = logging.getLogger(__name__)


class RoutineSummary(BaseModel):
    code: str
    name: str
    step_count: int
    table_count: int
    source_file: str


class RoutineInventory(BaseModel):
    book_id: str = ''
    book_name: str = ''
    edition: int
    status: str
    effective: str
    source_file: str
    routines: list[RoutineSummary]


class RoutineDefinition(BaseModel):
    code: str
    name: str
    steps: str
    xml: str
    step_count: int
    tables: list[str]
    source_file: str


class Parameter(BaseModel):
    name: str
    kind: str


class TableReference(BaseModel):
    code: str
    name: str
    available: bool
    inherited: bool
    source_edition: int | None
    source_file: str | None
    row_count: int
    parameters: list[Parameter]


class RatingSource(BaseModel):
    file: str
    lines: list[int]
    code: str


class WorkbookRoutine(BaseModel):
    routine: str
    edition: int
    file: str
    sheet: str
    range: str
    code: str


class RoutineDetail(BaseModel):
    book_id: str = ''
    book_name: str = ''
    edition: int
    status: str
    effective: str
    source_file: str
    routine: RoutineDefinition
    tables: list[TableReference]
    rating_sources: list[RatingSource]
    workbook_routines: list[WorkbookRoutine]
    source_notice: str
    notices: list[str]


def edition_book(edition, dataset='local', book_id=None):
    if book_id or dataset == 'demo':
        store, book = selected_store(dataset, book_id)
        if edition is not None and edition != book.edition:
            raise ValueError('Edition does not match selected book')
        return store, book
    store = get_store()
    if edition is not None and edition not in store.editions():
        raise ValueError(f'Unknown edition: {edition}.')
    return store, store.get_book(edition)


@router.get('', response_model=RoutineInventory)
def routines(edition: int | None = None, book_id: str | None = None, dataset: Dataset = 'local'):
    _, book = edition_book(edition, dataset, book_id)
    return {'book_id': book.book_id, 'book_name': book.name, 'edition': book.edition, 'status': book.status, 'effective': book.effective,
            'source_file': book.source_file,
            'routines': [{'code': routine.code, 'name': routine.name,
                          'step_count': len(routine.lines), 'table_count': len(routine.tables),
                          'source_file': book.source_file}
                         for _, routine in sorted(book.routines.items())]}


@router.get('/{code}', response_model=RoutineDetail)
def routine_detail(code: str, edition: int | None = None, book_id: str | None = None, dataset: Dataset = 'local'):
    store, book = edition_book(edition, dataset, book_id)
    routine = next((r for r in book.routines.values() if r.code.casefold() == code.casefold()), None)
    if routine is None:
        raise HTTPException(status_code=404, detail=f'Routine {code!r} is not exported in edition {book.edition}.')
    tables = []
    for table_code in sorted(routine.tables):
        try:
            table, source, inherited = store.resolve_table(table_code, book.edition)
            tables.append({'code': table_code, 'name': table.name, 'available': True,
                           'inherited': inherited, 'source_edition': source.edition,
                           'source_file': source.source_file, 'row_count': len(table.rows),
                           'parameters': [{'name': op.name, 'kind': op.kind} for op in table.matchops]})
        except RatebookError:
            tables.append({'code': table_code, 'name': table_code, 'available': False,
                           'inherited': False, 'source_edition': None, 'source_file': None,
                           'row_count': 0, 'parameters': []})
    notices = []
    query = f'{routine.code} edition {book.edition}'
    # Optional source exports should not hide the actual XML definition when an
    # unrelated file is unreadable or an Excel export is damaged.
    try:
        rating_sources = [] if dataset == 'demo' else rating_source_search(store, query)
    except (OSError, UnicodeError) as exc:
        logger.warning('Routine Gosu references unavailable: %s', type(exc).__name__)
        rating_sources = []
        notices.append('Gosu references could not be read. The XML definition is still available.')
    try:
        workbook_routines = workbook_routine_search(store.directory, query)
    except (OSError, ValueError, KeyError, BadZipFile, ET.ParseError) as exc:
        logger.warning('Routine workbook instructions unavailable: %s', type(exc).__name__)
        workbook_routines = []
        notices.append('Excel instructions could not be read. The XML definition is still available.')
    return {'book_id': book.book_id, 'book_name': book.name, 'edition': book.edition, 'status': book.status, 'effective': book.effective,
            'source_file': book.source_file,
            'routine': {'code': routine.code, 'name': routine.name, 'steps': routine.text,
                        'xml': routine.source_xml, 'step_count': len(routine.lines),
                        'tables': sorted(routine.tables), 'source_file': book.source_file},
            'tables': tables, 'rating_sources': rating_sources, 'workbook_routines': workbook_routines,
            'source_notice': 'Calculation steps are rendered from the selected XML export. Gosu matches may be mappings or references, rather than routine implementations. Missing table references may indicate a partial export.',
            'notices': notices}
