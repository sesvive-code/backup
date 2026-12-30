# Guidewire Ratebook Platform

Angular and FastAPI run separately. The platform uses local Ollama, a new
`ratebook_platform` PostgreSQL schema with pgvector, and LangGraph workflows.
Existing databases and indexes remain available to the archived app.

## Start

From this directory in PowerShell, use the parent workspace virtual environment
or install `requirements.txt` in a separate virtual environment.

```powershell
..\.venv\Scripts\python.exe -m pip install -r requirements.txt
..\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

In a second terminal:

```powershell
cd frontend
npm ci
npm start
```

Open [Angular](http://localhost:4200) or [API docs](http://127.0.0.1:8000/docs).
The API creates its own schema. Provision its database role with permission to
create that schema or run `backend.store.migrate` using a provisioning role
first. pgvector must be installed on the PostgreSQL server.

## Sources and models

- Ratebooks are Guidewire XML exports under `RAG_DATA_DIR/ratebooks`.
- Guidewire documentation is PDF, DOCX, PPTX, Markdown, or text under
  `RAG_DATA_DIR/rating_docs`. Image-only pages need OCR before ingestion.
- PolicyCenter Gosu source defaults to
  `C:/Users/Administrator/Documents/Data/PC/modules/configuration/gsrc`.
  Set `PC_CODE_DIR` to a different PolicyCenter installation root if needed.
- The new index uses BGE-M3 by default. Set model, dimensions, batch size,
  retrieval limits, and file roots in `.env`. Each embedding profile has
  separate rows. A full first indexing pass is required for the new profile.
- Set `NEO4J_URI`, `NEO4J_USER`, and `NEO4J_PASSWORD` to enable snapshot
  projection and Cypher retrieval. The same explicit XML references can be
  traversed in process when Neo4j is unconfigured. Gosu indexing preserves
  source lines. It does not resolve compile-time Gosu references.

## Review and export

Set `PLATFORM_TOKEN_DIGESTS` to a JSON object keyed by actor name. Store only
SHA-256 digests. Use separate users for the operator and reviewer, for example:

```text
{"operator01":{"roles":["operator"],"digest":"<sha256 of a strong operator token>"},"reviewer01":{"roles":["reviewer"],"digest":"<sha256 of a different strong reviewer token>"}}
```

Enter the original tokens in the workspace when starting indexing, staging a
plan, or reviewing it. The service binds a decision to one artifact digest
and requires a separate reviewer. Approved exports are JSON dry-run reports.
Production Guidewire deployment, SSO and TLS integration, and premium
simulation against authoritative Guidewire test scenarios require a target
environment and are outside this local build.

## Verify

```powershell
..\.venv\Scripts\python.exe -m pytest
```
