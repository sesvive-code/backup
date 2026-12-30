# Ratebook Desk

FastAPI + React workspace for ratebook and rate-routine exploration, edition comparisons, grounded RAG answers and migration planning. Retrieval uses local Chroma in development or PostgreSQL/pgvector for the shared team deployment.

## Quick start

Run Python commands from the repository root:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements/web.txt
make api
```

In another terminal:

```sh
cd frontend
npm ci
npm run dev
```

Open the URL Vite prints, normally http://127.0.0.1:5173. Alternatively use `make ui` from the root. Node commands run in `frontend/`; there is no root `package.json`.

## Project layout

```text
backend/           FastAPI routes, validation, deployment settings and services
core/              XML ratebook engine, Excel reader, tutorial extraction and estimates
rag/               Chunking, ingestion, embeddings, retrieval and PostgreSQL/Chroma stores
frontend/          React + TypeScript application
agent_framework/   Shared LangGraph workflows and action policies
assistant/         Optional MCP agents, servers and session worker
integrations/      Optional Gmail, Teams and database adapters
cli/               Command-line entry points
legacy/            Previous Python HTTP interfaces and their static assets
config/            Public configuration examples and ignored local RAG settings
data/rating/       Original Gosu source files
data/ratebooks/    Original XML/Excel exports
data/rating_docs/  Tutorial documents (operator supplied)
data/indexes/      Ignored generated indexes, including preserved older indexes
secrets/           Ignored local credentials/tokens; environment overrides remain supported
tests/             Unit/integration tests and synthetic fixtures
evals/             Retrieval datasets, evaluator and ignored reports
docs/              Setup, production operations and integration guides
deploy/            Deployment database grants
requirements/      API, production and optional dependency sets
project_paths.py   Shared filesystem defaults
```

Source data and credentials were moved without changing their contents. The local RAG index is now `data/indexes/hybrid_index/v2/`; its SQLite manifest and Chroma vectors remain together. Historical indexes are retained under `data/indexes/`.

## Demo dashboard and large catalogs

The dashboard initially opens the **20-book synthetic demo catalog**. Use the Dataset selector to switch to your original exports. Browse with server-side search, status filters, sorting and pagination; open a specific book's tables or routines from its row. Book IDs distinguish repeated edition numbers across different families.

- Demo XML: `data/demo/ratebooks/` (20 books; separate from real exports).
- Catalog metadata cache: `data/indexes/catalog/`.
- [Generation, storage, API and 1,000-book measurement](docs/CATALOG_SCALE.md).

## Explore rate routines

Open **Rate routines** in the sidebar, or navigate to `#rate-routines`. Select an edition and search by routine code or name. The page displays rendered calculation steps, original XML, referenced rate tables (including inherited/missing data), Gosu references and Excel instructions when an export is available. Routine exploration uses actual files and works without Ollama.

Routine definitions are embedded in `data/ratebooks/*.xml`; optional Excel exports go in the same folder. Gosu source references come from `data/rating/`. A name appearing in Gosu can be a mapping/reference rather than the routine implementation.

## RAG commands

```sh
cp config/rag_config.example.json config/rag_config.json
.venv/bin/python -m cli.rag_cli index
.venv/bin/python -m cli.rag_cli status
.venv/bin/python -m cli.rag_cli search 'How do parameter sets work?' --project rating_docs
```

Configuration paths resolve relative to the JSON file. Default roots are under `data/`. Use `RAG_CONFIG` for another configuration, and `APP_SECRETS_DIR` for another credential directory. Do not commit local config or secrets.

Indexing batches Ollama embeddings (32 inputs per request) and sends precomputed vectors to Chroma in batches capped by Chroma's reported maximum. The SQLite manifest stores each file hash, chunk IDs, embedding model and chunking version; completed embedding batches are cached so an interrupted job can resume. To switch embedding models, edit `embedding_model` in the selected RAG config or set `RAG_EMBEDDING_MODEL`. Alternate models automatically receive a separate index directory and collection; the default Nomic index is retained. If you use another model that requires different document/query prefixes or vector dimensions, set those in the config as well.

The HTTP API exposes `/api/rag/status`, `/api/rag/search`, `/api/ready`, and `/api/ask`. Migrations and ingestion run as explicit CLI jobs, not HTTP mutations. See [production RAG maintenance](docs/RAG_PRODUCTION.md).

## Tests and builds

```sh
.venv/bin/python -m unittest discover -s tests -t .
.venv/bin/python -m unittest tests.test_fastapi tests.test_rag tests.test_rag_hardening
npm --prefix frontend run build
.venv/bin/python -m evals.run_rag_eval
```

PostgreSQL tests require a dedicated `RAG_TEST_DATABASE_URL`. Four older tests require external tutorial/Excel fixtures that are not supplied in this checkout; this is documented in the production guide.

## Optional tools

Install the full workspace with `pip install -r requirements.txt`. Optional dependency files are in `requirements/`.

```sh
.venv/bin/python -m core.ask_ratebook books
.venv/bin/python -m core.ask_ratebook ask 'Show Collision_PC_RR'
.venv/bin/python -m assistant.rating_agent
.venv/bin/python -m cli.ask_code /path/to/project
.venv/bin/python -m cli.ask_pdf /path/to/document.pdf
.venv/bin/python -m integrations.gmail_tools
.venv/bin/python -m integrations.teams_tools
```

The old two-window workspace is available through `python -m cli.run`; the current ratebook app uses `backend.main:app` and React. These module commands replace the former loose root scripts.

## Guides

- [FastAPI and React setup](docs/FASTAPI_REACT.md)
- [Production RAG setup, evaluation, backups and rollback](docs/RAG_PRODUCTION.md)
- [Gmail setup](docs/GMAIL_SETUP.md)
- [Teams setup](docs/TEAMS_SETUP.md)
- [Cleanup and moved entry points](docs/PROJECT_LAYOUT.md)

## Ratebook intelligence dashboards

Overview provides catalog analytics; AI insights provides selected-book charts, calculation dependencies and on-demand cited AI briefs. See [AI dashboard guide](docs/AI_DASHBOARD.md). All configured ratebooks, rating code and rating documents can be indexed using `.venv/bin/python -m cli.rag_cli index`.

## Upload knowledge

Use **Upload knowledge** to add ratebooks, rating documents, code or general documents. Files are saved and indexed automatically; use **Assistant → Document search → All categories** for cross-category AI answers with citations. See [uploads and supported formats](docs/KNOWLEDGE_UPLOADS.md).

The default **All knowledge & actions** assistant can retrieve an invoice and prepare a Teams message in one conversation. Sending pauses for exact destination/content approval. See [cross-source workflows](docs/UNIFIED_ASSISTANT.md).

## Rebuild RAG from the app

Open **Knowledge sources → Index management** to refresh changed files or rebuild the local index. Full rebuilds retain the old index as a backup and switch only after success. See [RAG maintenance](docs/RAG_MAINTENANCE.md).
