# Rating RAG Demo

A separate four-page local app for ratebook insights, grounded rating Q&A, model/index controls, and source uploads. It reuses the workspace `rag` package while keeping app configuration, uploads, the vector index, and chat history separate from the existing frontend.

## Run

Start the local PostgreSQL service first. The app reads connection settings from `app_config.json` (excluded from source control) or the `RATING_RAG_DB_HOST`, `RATING_RAG_DB_PORT`, `RATING_RAG_DB_NAME`, `RATING_RAG_DB_USER`, and `RATING_RAG_DB_PASSWORD` environment variables. The current local settings use `localhost:5432`, database `postgres`, and user `postgres`. On startup, the app creates a dedicated `rating_rag_app` schema with conversation and message tables.

From the `rating_rag_app` folder:

```powershell
..\.venv312\Scripts\python.exe -m pip install -r requirements.txt
..\.venv312\Scripts\python.exe -m uvicorn rating_rag_app.backend.main:app --app-dir .. --host 127.0.0.1 --port 8010
```

In another terminal, from `rating_rag_app`:

```powershell
cd frontend
npm install
npm run dev
```

Open the Vite URL shown in the terminal. Ollama must be running with the configured general, code, and embedding models pulled. Use Models & Index to update sources.

The configured code root is `Downloads\Muni`; only `.gs` files in that tree are indexed for the Code source. Conversations and messages stay in PostgreSQL schema `rating_rag_app`. RAG chunks and vectors use the separate `rating_rag_vectors_mxbai` schema with pgvector and `mxbai-embed-large` (1024 dimensions). On the first RAG service use, the backend creates the `vector` extension/schema and pins the vector schema to the installed Ollama model digest. This requires a PostgreSQL account allowed to create the extension and schema. Existing Chroma data is not deleted. The app config containing the local password is excluded from source control.
