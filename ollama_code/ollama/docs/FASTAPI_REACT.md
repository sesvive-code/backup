# Ratebook Desk — FastAPI + React

The ratebook application now has a FastAPI API in `backend/` and a React + TypeScript frontend in `frontend/`. The XML parser, exact lookup logic, routine/source retrieval and migration estimator retain the existing Python domain engine. Explanations now use the grounded hybrid retrieval path. See [RAG_PRODUCTION.md](RAG_PRODUCTION.md) for PostgreSQL setup, production authentication and maintenance. The older `legacy/ratebook_web.py` launcher is retained for compatibility; use the commands below for the migrated app.

## Development

Python 3.10+ and a current Node.js LTS are required.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements/web.txt
.venv/bin/python -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
```

In another terminal:

```sh
cd frontend
npm install
npm run dev
```

Open the URL printed by Vite (normally http://127.0.0.1:5173). Vite proxies `/api` to FastAPI; no permissive cross-origin configuration is needed. API documentation is at http://127.0.0.1:8000/docs. The web dependency file includes local Chroma RAG dependencies; `requirements.txt` adds the other repository agent workflows.

## Production build on your local machine

```sh
cd frontend
npm ci
npm run build
cd ..
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Build before starting the backend. FastAPI serves `frontend/dist` at http://127.0.0.1:8000. Navigation uses URL hashes. Only built assets are served; source XML, credentials and repository files are not exposed as static files. Use the production RAG guide for authentication, PostgreSQL and reverse-proxy deployment.

## Configuration

- `RATEBOOKS_DIR`: XML directory; defaults to the `data/ratebooks/` folder.
- `OLLAMA_HOST`: defaults to `http://localhost:11434`.
- `OLLAMA_MODEL`: defaults to `qwen2.5-coder:7b`.
- `OLLAMA_NUM_CTX`: defaults to `8192`.

For model-generated explanations, start Ollama and pull your configured model. Exact table/routine operations and migration planning work without it; the existing engine returns retrieved context when the model is unavailable.

## API and layout

- `GET /api/health`: process health (does not probe Ollama).
- `GET /api/books`: inventory and parser warnings.
- `GET /api/explorer?edition=2`: resolved tables, inherited rows and routines.
- `GET /api/compare?a=1&b=2`: edition differences.
- `GET /api/routines?edition=2`: edition-scoped rate-routine inventory.
- `GET /api/routines/Collision_PC_RR?edition=2`: steps, original XML, dependency tables, Gosu references and optional Excel instructions.
- `POST /api/ask`: question and up to six user/assistant history messages.
- `POST /api/assessment`: validated planning inputs and effort assumptions.
- `GET /api/ready`: storage and populated-index readiness.
- `GET /api/rag/status`: retrieval backend, model, freshness and counts.
- `POST /api/rag/search`: inspect retrieved evidence without generation.

`backend/main.py` owns HTTP handling; `backend/schemas.py` owns request validation; `backend/services.py` calls the existing engine. Errors use `{ "error": "message" }`; malformed inputs return 422, domain input errors 400, unavailable files/engine errors 503. JSON bodies are limited to 64,000 bytes. Blocking work runs in worker threads. The React application handles loading, errors, retries and source inspection.

## Verification

```sh
.venv/bin/python -m unittest tests.test_fastapi
cd frontend
npm run build
```

The FastAPI HTTP tests use the official TestClient approach: https://fastapi.tiangolo.com/tutorial/testing/ . Existing legacy tests are separate; the workbook test requires an Excel export fixture that may not be present in this checkout.

## Dedicated rate-routine explorer

Choose **Rate routines** in the sidebar or open `/#rate-routines`. This page is separate from the existing Explorer and is designed for inspecting calculation routines. Choose the edition, search by code/name, and select a routine to inspect its actual exported steps and source definition. Source references are labelled separately from implementations; missing/partial exports are visible. No LLM or RAG index is required for these endpoints.

## Catalog dashboard

The Overview uses `/api/catalog` with server-side pagination and defaults to the separately labelled 20-book demo dataset. A compact sidebar shows only the selected book. The dataset selector switches to original local exports. Book pickers use stable code/edition IDs and bounded server searches. See [catalog scale notes](CATALOG_SCALE.md) for generation and the measured 1,000-book check.
