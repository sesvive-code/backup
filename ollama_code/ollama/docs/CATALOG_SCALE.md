# Ratebook catalog: 20 samples and 1,000-book checks

Open the dashboard at `/#overview` (or the root URL). **Synthetic demo catalog** is the initial dataset; switch to **Local ratebook exports** to inspect your original files. The datasets are separate.

The 20 sample XML files are in `data/demo/ratebooks/`. They represent **20 distinct book codes**, with editions 1–4 repeated across families. They vary in names, statuses, effective dates, table/row counts, base rates, factors, territory rows and calculation routines. Every file is labelled synthetic. These are application test fixtures, not filed rates or vendor-certified imports. The generator never overwrites an existing modified file.

```sh
.venv/bin/python -m cli.generate_demo_ratebooks --count 20
```

The sample catalog currently contains 144 tables, 683 direct rows and 61 routines. Totals are computed from the actual XML, not fixed dashboard constants. Each sample has all of its own table data. Demo data is outside the configured live RAG source roots and is not automatically embedded. Demo assistant answers remain deterministic rather than mixing real indexed explanations with fabricated rates.

## How the dashboard handles more books

The sidebar contains one selected-book summary. The library has server-side search, status filtering, sorting, page-size selection and pagination. Only a bounded page is rendered. Graphs use aggregate status counts and at most eight books. The searchable book selector requests at most 30 options at a time. Opening a row carries the exact selected book into Explorer or Rate routines.

Book identity is the composite of **book code and edition**, represented by a stable `book_id`. Edition 1 of one family cannot be confused with edition 1 of another family. Table inheritance is restricted to earlier editions of the same book code. Ambiguous duplicate exports are excluded from catalog selection with a warning; the legacy edition-only engine also rejects ambiguous lookups.

The catalog streams XML to extract headers and counts once, and caches that metadata in ignored `data/indexes/catalog/*.sqlite3` databases. Unchanged files do not get reparsed on every request. Changes are checked at most once every two seconds per process. Full XML is parsed only when a book is opened or a referenced table needs an ancestor. A 32-book LRU bounds the full-object cache. Ancestors are loaded on demand, not all at once. This cache is separate from the RAG vector index.

A missing source folder is an error; it does not silently erase indexed catalog metadata. Invalid XML is excluded with a warning. Original `data/ratebooks/` and `data/rating/` files are unchanged.

## API

- `GET /api/catalog?dataset=demo&page=1&page_size=10`: paged metadata plus aggregate summary.
- `q`, `status`, `sort`: server-side filters; supported sorts are `name`, `effective_desc`, `edition_desc`, `tables_desc`, `routines_desc`.
- `GET /api/catalog/options?dataset=demo&q=California&limit=30`: bounded selector search.
- `GET /api/catalog/{book_id}?dataset=demo`: one metadata record.
- Explorer and routine endpoints accept `dataset` and `book_id`.
- Comparison accepts `dataset`, `a_id` and `b_id`, including two different books with the same edition number.
- Assessment and assistant JSON accept `dataset` and `book_id`. Demo chat requires an explicit book selection.

Existing edition-only endpoints remain for compatibility with the original local corpus. New UI workflows use book IDs throughout.

## Measured 1,000-book check

```sh
.venv/bin/python -m cli.benchmark_catalog --count 1000 \
  --output evals/results/catalog-1000.json
```

This generates 1,000 synthetic files in a temporary directory, builds their metadata catalog, queries 25-book pages and opens one selected book, then deletes the temporary corpus. It does not add 1,000 files to the application or touch production sources.

The local run measured approximately 1.99 seconds to build the cold catalog, 2.07 ms median / 2.15 ms p95 warm page queries, and 2.27 MB peak traced Python allocations during metadata indexing. The dashboard loaded **zero full XML books**; selecting a book loaded one. These numbers describe small generated fixtures on this machine, with tracing overhead in the cold measurement. They are **not** concurrent HTTP, RAG/model, production-export or infrastructure load-test results.

Real exports may be much larger. Before a shared 1,000-book deployment, run the benchmark against representative files, measure HTTP concurrency and memory, and prewarm the catalog during deployment. The catalog cache directory must be writable and should be on persistent storage; the Dockerfile creates a writable `/app/data/indexes` directory. Source folders can remain read-only. Multiple replicas have local metadata caches unless you mount shared storage; avoid a network filesystem for SQLite writes without evaluating its locking semantics. A shared PostgreSQL catalog can be introduced if distributed ingestion/operations require it; this change does not claim to solve those requirements.

RAG ingestion/evaluation, full-file extraction, embeddings and model generation have separate limits; faster catalog paging does not prove those workloads scale identically. See [RAG production maintenance](RAG_PRODUCTION.md).
