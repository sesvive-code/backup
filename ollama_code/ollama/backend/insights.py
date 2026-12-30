"""On-demand explanations grounded in the server-selected ratebook."""
import json
from backend.catalog_api import selected_store
from backend.services import explorer_data
from rag.answering import answer_question


def answer_book_insight(payload):
    if not payload.book_id:
        raise ValueError('Select a ratebook before requesting insights.')
    store, book = selected_store(payload.dataset, payload.book_id)
    data = explorer_data({'edition': [str(book.edition)]}, store)
    # Counts cover the complete parsed book. Excerpts are bounded separately and
    # carry explicit truncation flags rather than implying exhaustive analysis.
    tables = data['tables']
    routines = data['routines']
    words = set(payload.question.lower().split())
    def relevance(item):
        return sum(word in (item['code']+' '+item['name']).lower() for word in words)
    ranked_tables = sorted(tables, key=relevance, reverse=True)[:40]
    ranked_routines = sorted(routines, key=relevance, reverse=True)[:20]
    evidence = {
        'book': {'name':book.name,'code':book.code,'edition':book.edition,
                 'status':book.status,'source_file':book.source_file,
                 'dataset':payload.dataset},
        'totals': {'tables':len(tables),'resolved_rows':sum(t['row_count'] for t in tables),
                   'routines':len(routines)},
        'tables': [{**{k:v for k,v in t.items() if k!='rows'},'sample_rows':t['rows'][:3],
                    'rows_are_sampled':len(t['rows'])>3} for t in ranked_tables],
        'routines': [{**r,'steps':r['steps'][:3000],
                      'steps_truncated':len(r['steps'])>3000} for r in ranked_routines],
        'table_list_truncated':len(tables)>40,'routine_list_truncated':len(routines)>20,
    }
    files = sorted({book.source_file, *(t['source_file'] for t in ranked_tables)})
    # Only exact selected local-file passages supplement parsed XML. Other book
    # families and shared docs cannot silently become evidence for this book.
    result = answer_question(payload.question, [m.model_dump() for m in payload.history],
        structured_context=json.dumps(evidence,ensure_ascii=False,default=str),
        structured_files=files, projects=['ratebooks'] if payload.dataset=='local' else [],
        retrieval_filters={'path':book.source_file})
    result.update(sources=[{'edition':book.edition,'status':book.status,'file':book.source_file}],
                  routines=[],rating_sources=[],workbook_routines=[])
    return result
