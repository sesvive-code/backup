# Project organization

The dedicated rate-routine API is `backend/routines_api.py`; its React page is `frontend/src/features/routines/RateRoutines.tsx`.

The supported application remains FastAPI (`backend.main:app`) and React (`frontend/`). Files are grouped by responsibility; the root contains only shared configuration, dependency bootstrap, build commands and the README.

## Code and entry points

- Former `ask_ratebook.py`, `ratebook_excel.py`, `rating_knowledge.py`, `migration_assessment.py` are in `core/`.
- Former Gmail, Teams and DB configuration adapters are in `integrations/`.
- MCP agent/server/session code is in `assistant/`; reusable graph nodes remain in `agent_framework/`.
- Standalone chat/code/PDF/SQL/indexing commands and the old launcher are in `cli/`.
- Previous HTTP servers and their HTML/assets are in `legacy/`. They are retained because the optional MCP web interface still uses that server infrastructure. Older launcher guides are in `docs/legacy/`, and graph architecture notes are in `docs/architecture/`.
- Tests are in `tests/`, with existing fixtures in `tests/fixtures/`. Use `tests.test_name` when selecting individual test modules.

Run module entry points from the repository root, for example:

```sh
.venv/bin/python -m cli.rag_cli status
.venv/bin/python -m core.ask_ratebook books
.venv/bin/python -m assistant.rating_agent
.venv/bin/python -m integrations.teams_tools
.venv/bin/python -m cli.run --no-browser
```

`make api`, `make ui`, `make build`, `make index` and `make test` are convenience targets. `make install` installs the current API/local-RAG dependencies. `requirements.txt` installs the full optional workspace; direct dependency sets live in `requirements/`.

## Data, indexes and credentials

Original source contents are unchanged:

- Gosu source: `data/rating/`.
- XML/Excel exports: `data/ratebooks/`.
- Operator tutorial documents: `data/rating_docs/`.
- Current local index: `data/indexes/hybrid_index/v2/`.
- Older hybrid/evaluation indexes: retained under `data/indexes/hybrid_index/`.
- Older standalone Chroma indexes: `data/indexes/legacy/index_db/` and `index_db_old/`.

The current index's source-root metadata is refreshed after moving the source folders. Existing embedding cache entries are reused. The configuration examples now use paths relative to `config/`. For a custom config, update source/index paths explicitly, or set the existing environment overrides. `project_paths.py` centralizes defaults instead of relying on whichever directory a module is in.

Local credentials/tokens and the existing business database settings now live in ignored `secrets/`. File contents were preserved, the directory has owner-only access, and credential files have mode 600. `APP_SECRETS_DIR` selects another directory. Existing `DB_*` environment overrides are unchanged. Never put secrets into config examples.

## Removed or consolidated

- Removed unreferenced `teams_tools_backup.py`; the maintained implementation is `integrations/teams_tools.py`.
- Removed generated `.DS_Store`, Python bytecode caches and TypeScript build-info files. Runtime/build tools may regenerate ignored caches.
- Removed the obsolete line-based Chroma index builder from the code-query CLI; it already uses the shared RAG ingestion/retrieval service.
- Removed the unused PDF reader and hardcoded personal PDF path; supply a document path explicitly.
- The old ratebook HTTP server reuses inventory/explorer/comparison services instead of maintaining duplicate implementations.

Credentials, original documents, retained legacy features and persisted indexes were not deleted. Frontend dependencies and the Python virtual environment remain available and ignored.
