# Sesvive Rating AI

Sesvive is a Windows-native workspace for Guidewire PolicyCenter rating analysis, evidence retrieval, and controlled synchronization. It uses Angular, FastAPI, PostgreSQL, pgvector, Ollama, LangGraph, and optional Neo4j.

## Windows setup

Use Python 3.12 and Node 24 LTS. Start Ollama and PostgreSQL with a `rag_data` database. Run PowerShell from the repository.

```powershell
./scripts/setup.ps1
# Fill in the PostgreSQL password and select an installed chat model in backend/.env.
./scripts/check-environment.ps1
./scripts/initialize-database.ps1
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8001
```

In a second terminal run `npm.cmd --prefix frontend start`. Open [the application](http://127.0.0.1:4200), select **Connect API**, and enter your role token from the ignored `backend/.env`. The [OpenAPI UI](http://127.0.0.1:8001/docs) accepts the same bearer token. If you change the backend port, update `frontend/proxy.json` to match and restart Angular. For a Python installation outside PATH, pass its executable to `setup.ps1 -Python`.

This workspace has local configuration, an applied schema migration, and the installed `qwen2.5:3b` chat model selected. All source folders are opened read-only.

### Optional services

Windows pgvector installations can be built using the x64 Visual Studio Native Tools prompt. Enable the extension in `rag_data` with `CREATE EXTENSION IF NOT EXISTS vector;`. The app confirms the actual Ollama response dimension before creating the vector table and HNSW index. [Official pgvector Windows instructions](https://github.com/pgvector/pgvector#windows)

With Docker Compose, set a strong `NEO4J_PASSWORD` in the running shell and in `backend/.env`, then run `docker compose --profile graph up -d neo4j`. For a containerized PostgreSQL alternative, supply `PGPASSWORD` in the shell and run `docker compose --profile database up -d postgres`. That instance binds port 55432 and leaves the host PostgreSQL port 5432 available. Set `PGPORT=55432` in the backend environment to use it. Keep the backend native to use the Windows source paths directly. A containerized backend would need read-only source mounts and should use Compose DNS or `host.docker.internal` for dependencies.

## Workspace guide

The landing page is **AI Workspace**. Choose a ratebook edition as context and ask a question. In **Ratebooks**, select an edition, open **Rate Routines**, select a routine, and click **Explain with AI** alongside any calculation step. The inline answer cites that step's indexed source.

Use **Compare & Impact** for edition differences and dependency analysis, **Validate & Sync** for the local approval workflow, and **Knowledge & Settings** for indexing and diagnostics.

1. Open **Ingestion & Indexes** with the operator token. Scan and ingest each source. The include pattern `*/rating/*` narrows the PolicyCenter code scan to rating directories.
2. Browse ratebooks and related artifacts. The table explorer shows the logical arguments extracted from the selected table. Exact lookups preserve factor precision and identify the original source row.
3. Build semantic, graph, and RAPTOR indexes from the ingestion page. To index one file, call `POST /api/index/semantic/reindex?file_id=…` or `POST /api/index/raptor/reindex?file_id=…`. RAPTOR requires complete embeddings for the selected file.
4. Use **AI Agent Workspace** to run a source-grounded question and follow progress. Review the cited source excerpts alongside the answer.
5. In **Validate & Sync**, the operator creates a plan and reviews the dry run. A distinct approver opens it through **Saved plans** and decides whether to approve. The original operator executes the approved plan. The local adapter writes and verifies a versioned snapshot under ignored `artifacts/migration`.
6. In **Evaluation & Quality**, provide reviewed expected source IDs to measure the current retrieval configuration.

Run `./scripts/test.ps1` for automated checks or add `-Live` for read-only PostgreSQL checks against the indexed Michigan sample. Playwright uses the installed Microsoft Edge by default. Set `SESVIVE_BROWSER=chrome` to select Chrome.

- [Architecture and limits](docs/ARCHITECTURE.md)
- [Implementation and verification status](docs/IMPLEMENTATION.md)
- [Local benchmark results](docs/BENCHMARK.md)
