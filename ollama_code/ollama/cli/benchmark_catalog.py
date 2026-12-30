"""Exercise 1,000 synthetic books in a disposable folder; no live data changes."""
import argparse
import json
from pathlib import Path
import statistics
import tempfile
import time
import tracemalloc

from cli.generate_demo_ratebooks import generate
from core.catalog import Catalog


def benchmark(count=1000):
    with tempfile.TemporaryDirectory(prefix='ratebook-scale-') as directory:
        root = Path(directory)
        started = time.perf_counter()
        generate(root/'sources', count)
        generation_ms = (time.perf_counter()-started)*1000
        tracemalloc.start()
        catalog = Catalog(root/'sources', 'demo', root/'catalog.sqlite3')
        started = time.perf_counter()
        result = catalog.query(page_size=25)
        cold_ms = (time.perf_counter()-started)*1000
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert result['total']==count and len(result['books'])<=25
        assert len(catalog.loaded)==0, 'Dashboard must not load full books'
        times=[]
        for page in range(1,41):
            started=time.perf_counter()
            data=catalog.query(page=page,page_size=25)
            times.append((time.perf_counter()-started)*1000)
            assert len(data['books'])<=25
        record=result['books'][0]
        started=time.perf_counter()
        store,book=catalog.selected_store(record['book_id'])
        selected_ms=(time.perf_counter()-started)*1000
        assert book.book_id==record['book_id'] and len(catalog.loaded)==1
        assert len(store.books)==1
        return {'synthetic':True,'books':count,'files_generated_ms':round(generation_ms,2),
                'cold_catalog_ms':round(cold_ms,2),'warm_page_p50_ms':round(statistics.median(times),2),
                'warm_page_p95_ms':round(sorted(times)[int(len(times)*.95)-1],2),
                'metadata_python_peak_mb':round(peak/1024/1024,2), 'selected_book_load_ms':round(selected_ms,2),
                'page_size':25,'full_books_loaded_for_dashboard':0,'full_books_loaded_after_selection':len(catalog.loaded),
                'note':'Local synthetic metadata/query benchmark, not concurrent HTTP, RAG or production XML load testing. Cold timing includes tracemalloc overhead. Temporary corpus is deleted.'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count',type=int,default=1000)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    report=benchmark(args.count)
    text=json.dumps(report,indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(text+'\n')
    print(text)


if __name__=='__main__':main()
