"""Application services shared by the HTTP API and ratebook engine."""
import re
from core.migration_assessment import assess
from core.ratebook_excel import workbook_routine_search, workbook_routine_answer
from core.ask_ratebook import (RatebookError, ask_ratebook, build_context, get_store, DEFAULT_MODEL,
                          routine_search, routine_search_answer, rating_source_search, rating_source_answer, compare_books, fmt,
                          is_ratebook_inventory_question, ratebook_inventory, overview_text)

def book_inventory():
    # Compatibility inventory uses metadata rather than parsing every XML book.
    # New dashboards use /api/catalog for bounded server-side pagination.
    from backend.catalog_api import get_catalog
    catalog = get_catalog('local')
    result = catalog.query(page_size=100)
    books = list(result['books'])
    for page in range(2, result['pages'] + 1):
        books.extend(catalog.query(page=page, page_size=100)['books'])
    return {'model': DEFAULT_MODEL, 'default_edition': result['default_edition'],
            'default_book_id': result['default_book_id'], 'books': books, 'warnings': result['warnings']}


def explorer_data(params, store=None):
    store = store or get_store()
    edition = int(params.get('edition', [str(store.default_book().edition)])[0])
    if edition not in store.editions():
        raise ValueError(f'Unknown edition: {edition}.')
    book = store.get_book(edition)
    tables = []
    for code, definition in sorted(book.tables.items()):
        table, source, inherited = store.resolve_table(code, edition)
        tables.append({'code': code, 'name': definition.name,
                       'source_edition': source.edition, 'source_file': source.source_file,
                       'inherited': inherited, 'row_count': len(table.rows),
                       'parameters': [{'name': op.name, 'kind': op.kind} for op in table.matchops],
                       'rows': [{key: fmt(value) for key, value in row.items()} for row in table.rows]})
    return {'edition': edition, 'tables': tables, 'routines': [
        {'code': r.code, 'name': r.name, 'steps': r.text, 'tables': sorted(r.tables),
         'source_file': book.source_file} for _, r in sorted(book.routines.items())]}


def comparison_data(params):
    store = get_store()
    editions = store.editions()
    a = int(params.get('a', [str(editions[-2] if len(editions) > 1 else editions[0])])[0])
    b = int(params.get('b', [str(editions[-1])])[0])
    if a not in editions or b not in editions:
        raise ValueError('Choose editions available in the local ratebook inventory.')
    if a == b:
        raise ValueError('Choose two different editions to compare.')
    return {'a': a, 'b': b, 'comparison': compare_books(store.get_book(a), store.get_book(b))}


def answer_question(payload):
    if not isinstance(payload, dict):
        raise ValueError('Request must be a JSON object.')
    question = payload.get('question')
    if not isinstance(question, str) or not question.strip():
        raise ValueError('Enter a question about your ratebooks.')
    question = question.strip()
    if len(question) > 4000:
        raise ValueError('Please keep your question under 4,000 characters.')
    history = payload.get('history', [])
    if not isinstance(history, list):
        raise ValueError('Conversation history must be a list.')
    clean_history = []
    for message in history[-6:]:
        if (not isinstance(message, dict) or message.get('role') not in {'user', 'assistant'}
                or not isinstance(message.get('content'), str)):
            raise ValueError('History must contain user/assistant text messages only.')
        clean_history.append({'role': message['role'], 'content': message['content'][:6000]})
    dataset, book_id = payload.get('dataset', 'local'), payload.get('book_id')
    if dataset == 'demo' and not book_id:
        raise ValueError('Select a demo book before asking a question.')
    if book_id or dataset == 'demo':
        from backend.catalog_api import selected_store
        store, selected = selected_store(dataset, book_id)
    else:
        store = get_store()
    workbook_routines = workbook_routine_search(store.directory, question)
    source = [] if dataset == 'demo' else rating_source_search(store, question)
    routines = routine_search(store, question)
    context = build_context(store, question)
    rag_result = None
    if workbook_routines:
        answer = workbook_routine_answer(workbook_routines)
    elif source:
        answer = rating_source_answer(source)
    elif routines:
        answer = routine_search_answer(routines)
    elif dataset == 'demo':
        answer = 'SYNTHETIC DEMO DATA — not for insurance decisions.\n\n' + context
    elif is_ratebook_inventory_question(question):
        answer = ratebook_inventory()
    else:
        from rag.answering import answer_question as grounded_answer
        # An inventory-only context is not evidence for an arbitrary question.
        structured_intent = bool(re.search(r'\b(?:tables?|factors?|base rates?|lookup|premium|editions?|ratebooks?|compar\w*)\b', question, re.I))
        named_table = any(re.search(r'(?<!\w)' + re.escape(code) + r'(?!\w)', question, re.I)
                          for book in store.books for code in book.tables)
        # Generic 'coverage' words in a code/concept question must not flood
        # the prompt with unrelated rate rows.
        relevant_context = context.removeprefix(overview_text(store)).strip() if structured_intent or named_table else ''
        rag_result = grounded_answer(question, clean_history,
                                     structured_context=relevant_context,
                                     structured_files=[b.source_file for b in store.books])
        answer, context = rag_result['answer'], rag_result['context']
    if not answer.strip():
        raise RatebookError('The model returned an empty answer. Try a more specific question.')
    response = {'answer': answer, 'context': answer if workbook_routines else context, 'routines': [] if source or workbook_routines else routines,
            'rating_sources': [] if workbook_routines else source, 'workbook_routines': workbook_routines,
            'sources': ([{'edition': r['edition'], 'status': 'Excel export', 'file': r['file']}
                         for r in workbook_routines] if workbook_routines else
                        [{'edition': book.edition, 'status': book.status, 'file': book.source_file}
                         for book in store.books]),
            'degraded': answer.startswith('[LLM unavailable:')}
    if rag_result:
        response.update({key: rag_result[key] for key in ('context', 'degraded', 'citations', 'retrieval')})
        # Parsed/retrieved evidence actually used is in citations, rather than
        # presenting every ratebook as if it supported this generated answer.
        response['sources'] = []
    else:
        response['retrieval'] = {'mode': 'not_needed', 'status': 'deterministic', 'notices': [], 'cached': False, 'latency_ms': 0}
        response['citations'] = []
    return response


