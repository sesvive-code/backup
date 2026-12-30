# Sesvive-Rating-AI

Standalone PolicyCenter engineering workspace for Windows. This folder contains its own FastAPI app, React app, SQL metadata, and BGE-M3 index.

## Windows setup

Use Python 3.12, Node.js 20.19+ or 22.12+, and a running local Ollama. Run from the folder containing this README.

```powershell
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install .
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
ollama list
```

The included TOML points to the current Documents\Data layout. Override the parent directory in each terminal when the corpus is located elsewhere.

```powershell
$env:GUIDEWIRE_ROOT = 'C:\Users\Administrator\Documents\Data'
```

For custom roots or storage, copy config.toml to config.local.toml, edit it, and set GUIDEWIRE_AI_CONFIG to the copied file's absolute path. Use the same configuration for API and worker. Windows paths with spaces are supported.

## Run locally

Use separate PowerShell terminals from this project folder.

**API and React at http://127.0.0.1:8000**

```powershell
& .\.venv\Scripts\python.exe -m uvicorn guidewire.api:app --host 127.0.0.1 --port 8000
```

**Chroma for vector search**

```powershell
$env:ANONYMIZED_TELEMETRY = 'False'
& .\.venv\Scripts\chroma.exe run --host 127.0.0.1 --port 8001 --path .\data\chroma
```

**Ingestion worker**

```powershell
& .\.venv\Scripts\python.exe -m guidewire.worker
```

Queue a job in **Ingestion**. The structured-only option makes SQL inventory and full-text search available before generating corpus-wide embeddings. The following one-shot command queues and processes a structured job when the daemon is stopped.

```powershell
& .\.venv\Scripts\python.exe -m guidewire.worker --queue --structured-only --once
```

Clear the structured-only option to queue BGE-M3 embeddings. Restart the worker to resume a running job. **Retry failed files** selects recorded parsing and embedding failures. The API exposes /api/models, /api/health, /api/ingestion/status and /openapi.json.

Set GUIDEWIRE_OCR to 1 in the worker environment to enable GLM-OCR for image-based PDF pages and supported image files. Legacy DOC and PPT extraction requires LibreOffice with soffice on PATH.

## Run on EC2 Windows

Build the React frontend with `npm.cmd --prefix frontend run build`. Stop each existing Uvicorn server with Ctrl+C in its terminal before restarting it. Run these commands in separate PowerShell terminals from `guidewire-ai`.

```powershell
& .\start-ec2.ps1
# In a second terminal, if using Rate Book Destination
& .\start-ec2.ps1 -Destination
```

The EC2 script allows `172.31.3.220`, `13.126.97.1`, and `ai.sesvive.com` in addition to local hosts. Uvicorn listens on loopback so the existing Windows portproxy rules can forward traffic from the private interface. For another deployment, set `GUIDEWIRE_ALLOWED_HOSTS` to a comma-separated list of bare hostnames or IPv4 addresses and start Uvicorn directly. Host validation rejects wildcards.

```powershell
curl.exe -i http://127.0.0.1:8000/
curl.exe -i -H "Host: ai.sesvive.com:8000" http://127.0.0.1:8000/
curl.exe -i -H "Host: invalid.example" http://127.0.0.1:8000/
```

Expect HTTP 200, 200, and 400 respectively. From outside EC2, open [Guidewire AI](http://ai.sesvive.com:8000/) and, if running, [Rate Book Destination](http://ai.sesvive.com:8002/). Both use same-origin API requests. The Vite development server is for local frontend development and proxies API requests to loopback.

For the port-free HTTPS endpoints and automatic certificate renewal, follow the [Windows reverse proxy deployment](deploy/README.md).

## Rating Investigation Agent

Red **AI** badges identify controls that open an AI workflow, send a question, or use model-based search or embeddings.

1. Open **Dashboard**, select a Rate Book, and use **Ask this Rate Book** for a book-scoped question. Include an exported routine or table name when you know it.
2. In the routine viewer, select **Explain routine**, **Explain this step**, or **Explain function** in **Gosu source**. Review the prefilled question and submit it. The tool receives the selected IDs and XML line from the screen.
3. Open **Ask about this table** under the selected table's columns to ask about match operations, factors, or directly exported rows.
4. In **Compare**, run a book or table comparison and open **Explain comparison** to ask about the computed changes. The source excerpts contain counts and examples of differences.
5. In the source tools, use **Explain this source** on a search result or open the AI action in **Dependencies** or **Impact**. The question carries the selected source or identifier into AI Chat.

The agent uses read-only MCP tools to look up XML steps, Gosu signatures, tables, documentation, and comparisons. It uses local Ollama to produce an explanation with source IDs. If generation fails after retrieval, the panel displays the retrieved evidence. Exact counts and comparison calculations come from the indexed data.

The web app connects to MCP inside the API process. To connect a separate MCP client over stdio, run the following command from this directory with the same source configuration as the API.

```powershell
& .\.venv\Scripts\python.exe -m guidewire.rating_mcp
```

## Move metadata to PostgreSQL 18

Stop the API and ingestion worker before the final export or import so they finish writing to SQLite before the snapshot. Keep the SQLite database as the rollback copy. The migration preserves SQL records, IDs, job state, and the embedding cache. PostgreSQL rebuilds its full-text index. Chroma still serves vectors from its existing storage path and needs its own free disk space.

To create a PostgreSQL-compatible SQL dump, choose an output drive with room for the dump.

```powershell
& .\.venv\Scripts\python.exe -m guidewire.migrate_metadata --output 'D:\backups\guidewire-metadata.sql.gz'
```

To import directly without a local dump, create an empty destination database with an account that can create schemas. Use your libpq password file to authenticate. Run the import with the same Guidewire configuration as the worker.

```powershell
& .\.venv\Scripts\python.exe -m pip install '.[postgres]'
$env:GUIDEWIRE_POSTGRES_DSN = 'host=127.0.0.1 port=5432 dbname=guidewire user=guidewire'
& .\.venv\Scripts\python.exe -m guidewire.migrate_metadata --import-postgres
```

Use `psql -v ON_ERROR_STOP=1 -f guidewire-metadata.sql` to restore a dump after decompressing it. The export and direct import both require an empty Guidewire schema and load in a transaction. After the import or restore succeeds, set the same `GUIDEWIRE_POSTGRES_DSN` in both the API and worker terminals and restart them. Confirm the indexed file and chunk counts in **Ingestion** before resuming writes. Keep Chroma pointed at the same vector storage.

## Sync Rate Books to a destination

Open **Compare & Map → Change impact** to describe the change and select source and proposed editions. The report compares exported rows, follows affected routine links, and shows any stops in the Gosu trace. You can run it without a target. If you select **Rate Book Destination**, the report previews the proposed XML export and flags missing mappings.

Optional saved mappings can be defined in your local TOML. Map the source table code and exported logical field names to destination names. These mappings populate the review-only report.

```toml
[impact_mappings.destination.CollisionFactors]
destination_table = "collision_factor"
fields = { Deductible = "deductible", Factor = "factor" }
```

Run Rate Book Destination in a separate PowerShell terminal from this project folder.

```powershell
& .\.venv\Scripts\python.exe -m uvicorn guidewire.ratebook_destination:app --host 127.0.0.1 --port 8002
```

Open **Rate Book Sync** in Guidewire, or **Sync this Rate Book** in a book record. Choose **Sync** on one row or **Sync visible books** to send the filtered list in order. Each row shows the receipt from the destination's API. Open [Rate Book Destination](http://127.0.0.1:8002/) to browse received books and download their XML.

The destination stores one copy per source book. Repeating an unchanged sync returns the original record. If the source changes, sync the book again after reindexing. The destination stores its own data in `data/ratebook-destination.sqlite3`. Use `RATEBOOK_DESTINATION_DB` to specify a different file. If you change the destination port, set `GUIDEWIRE_RATEBOOK_DESTINATION` in the Guidewire API environment.

## Architecture

The prior application used FastAPI and React with mixed legacy entry points, XML table parsing, and hybrid Chroma/SQLite retrieval. Its indexing path could accumulate parsed content across an entire run before embedding. Inference serialization operated within individual processes.

| Module | Responsibility |
| --- | --- |
| guidewire/parsers.py | Namespaced rating exports, PolicyCenter product XML and PCF, Gosu declarations, Java Tree-sitter, and document text |
| guidewire/db.py | File manifests, structured facts, directed references, full-text search, durable jobs and vector status |
| guidewire/worker.py | Bounded batches, source hashing, retries and restart recovery |
| guidewire/intelligence.py | SQL inventory, dependency traversal, metadata filtering and hybrid rank fusion |
| guidewire/models.py | Local model health, process-wide inference locking, retries and memory-aware selection |
| guidewire/vectors.py | Dataset- and revision-isolated Chroma collections and disk-backed embedding reuse |
| guidewire/api.py | FastAPI routes and evidence-cited answers |
| frontend | Assistant, rating inventory, code and configuration search, dependency and impact explorers, ingestion and history |

Exact counts and filters use the configured SQL backend. Rate Tables count table instances in the indexed exports. Duplicate file contents are tracked separately. Inventory results describe the indexed snapshot and carry scan completeness.

Product and CoveragePattern files can declare references to a PolicyLinePattern. A Rate Book's explicit PolicyLine value links to that same identifier when it resolves uniquely. Tables link to book membership, table definitions, and factor columns. Routine references come from their exported XML. Gosu call expressions and PCF events preserve source locations, with unresolved dispatch visible on each edge.

Short reasoning uses the configured 4B model. Complex investigations can select 9B when memory permits. Short code explanations use the 3B model and deeper investigations can select 7B. Model requests share one Windows-safe inference slot between API and worker. Set OLLAMA_NUM_PARALLEL=1 and OLLAMA_MAX_LOADED_MODELS=1 before starting an Ollama daemon you manage.

The fresh vector index uses BGE-M3 with 1,024 dimensions. The collection identity includes the dataset ID, model tag, local model digest, and dimension. A different model or revision receives a separate collection and needs its own indexing job. Older Nomic indexes remain in the original project.

## Inspect the Gosu lookup in PostgreSQL

The optional PostgreSQL Gosu index uses `rating.gosu_declarations` and `rating.gosu_snapshots` in the database selected by `PGDATABASE`. The default connection uses the local host, database `rating`, and user `postgres`. Standard libpq authentication settings apply. Use a local password file or enter the password in your PowerShell session.

```powershell
& .\.venv\Scripts\python.exe -m pip install '.[postgres]'
$env:PGPASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'PostgreSQL password' -AsSecureString)).Password
& .\.venv\Scripts\python.exe -m guidewire.gosu_postgres sync
$env:GUIDEWIRE_GOSU_POSTGRES = '1'
& .\.venv\Scripts\python.exe -m uvicorn guidewire.api:app --host 127.0.0.1 --port 8000 --reload
```

Use pgAdmin or psql to inspect candidates and excerpts.

```sql
SELECT name, path, line, attrs->>'parameters' AS parameters, excerpts
FROM rating.gosu_declarations
WHERE function_name = 'abs'
ORDER BY path, line;
```

Run the sync command again after reindexing Gosu sources. Sync replaces the current dataset snapshot in one PostgreSQL transaction. The `Gosu source` tab shows the lookup backend. Rate Book inventory, ingestion state, text search, and the source index continue to use SQLite.

## Ask this Rate Book

Select a book from the dashboard to open a chat scoped to that edition. The coordinator uses a Rate Book specialist for XML and exact counts. It calls the Code specialist for questions about rating logic or implementations and the Documents specialist for explanations and guidance. The Code specialist follows function signatures exported by relevant routines and uses PostgreSQL when the optional Gosu index is enabled. Documentation is presented as general context. The answer shows which specialists ran and cites the evidence they returned.

## Verify

```powershell
& .\.venv\Scripts\python.exe -m unittest discover -s tests -v
& .\.venv\Scripts\python.exe -m guidewire.evaluate
& .\.venv\Scripts\python.exe -m guidewire.evaluate --vectors
npm.cmd --prefix frontend run build
```

The evaluator cross-checks SQL counts against direct XML traversal, checks known Gosu, PCF and slide sources, and verifies a declared product relationship. Its retrieval metric counts the listed known reference files. Claim-level accuracy and hallucination rates require a reviewed answer set.

Gosu symbol and call extraction is lexical. Dynamic dispatch and some multiline signatures require further analysis. Rate Book comparisons cover indexed child identities and metadata. Scanning applies extension, folder and file size policy, and the dashboard reports extraction failures.
