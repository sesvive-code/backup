# Rebuild RAG from the screen

Open **Knowledge sources → Index management**.

- **Refresh changed files** runs incremental ingestion across every configured category. It adds/updates changed files, removes derived chunks for deleted sources, and preserves source documents.
- **Clear and rebuild index** opens an inline review. Click **Confirm clear and rebuild** to create a completely fresh local index. Original files and upload history are retained. The current index remains active while the replacement builds. After a successful switch, previous local index directories are removed.
- **Refresh job status** retrieves current phase, processed-file count and the final result. Jobs continue in the background if you navigate away. Only one maintenance job runs at a time.

If a rebuild fails, the working index is retained. Review failed files and server logs, then start another job. A refresh can partially succeed and reports individual file failures. Neither action deletes original documents. Upload indexing waits for the current writer and continues against the newly selected index after a rebuild.

Indexing uses a bounded, fair queue across configured source folders. Set `index_workers` in the RAG config from 1 to 8; the default is 4, so the three Muni folders and a data folder can all start together. Local Chroma vector writes remain serialized while parsing and embedding calls run concurrently. Raising the worker count can improve throughput when Ollama and the machine have spare capacity, but can also increase memory and model-service load. Embedding batches are controlled separately by `embedding_batch_size`.

## Index locations and backups

For the default local configuration, the original directory is `data/indexes/hybrid_index/v2`. Each full rebuild uses a sibling `v2.rebuild-<job-id>` directory. `data/indexes/hybrid_index/v2.active.json` atomically selects the successful replacement. After the switch, old index directories in this index family are deleted. API requests, CLI commands and the live-tools subprocess resolve the selection on their next use; no restart is required.

Back up the active-selection file, the source roots, and `data/indexes/uploads.sqlite3` if you need recovery copies. Failed replacement directories are retained for inspection; they never become active. Use `.venv/bin/python -m cli.rag_cli status` to see the resolved active directory. Prefer these controls over manually moving index directories while the app is running.

A process interrupted before the switch leaves the previous index active; its job is marked interrupted on startup. If the pointer was committed before reporting was interrupted, recovery recognizes the completed switch. Source changes made manually during a job are still subject to the normal freshness checks.

## PostgreSQL

Incremental refresh is available when the serving account has ingestion privileges. Full PostgreSQL rebuilds require an operator-managed replacement schema, embedding contract validation and a deliberate configuration switch; the on-screen full-rebuild button is disabled. Existing production schema/privilege guidance still applies.

## API and deployment

`GET /api/rag/maintenance` reports capabilities and latest/active jobs. `POST /api/rag/maintenance` accepts `{"mode":"refresh"}` or `{"mode":"rebuild","confirmed":true}` and returns a durable background job. Same-origin, authentication and concurrency protections apply. The API accepts no filesystem path or database schema from the browser.

Job records are stored in `data/indexes/rag_jobs.sqlite3`. Local ingestion uses filesystem writer locks; the index selection file and source/index directories must be shared by the app and its MCP subprocess. Use the current single-host internal-team deployment; these controls are not a distributed ingestion service. Source and index backups remain the operator's responsibility.

## Keeping screen values in sync

The dashboard always uses **Local ratebook exports**; there is no dataset selector. Knowledge sources covers configured local RAG projects. Search chunks are not exported rate-table rows.

Visible pages check shared source, catalog, upload and index revisions approximately every three seconds and recheck on tab focus. Completed uploads and maintenance also trigger a refresh. Catalog totals and selected-book metadata update together without losing the selected book. Source edits invalidate computed comparison/migration reports, and upload history checks the current index rather than displaying a historical indexing success indefinitely.

Existing chat answers remain historical messages. The live assistant discards old tool facts when source revisions change and requires a fresh draft if knowledge changes before message approval.
