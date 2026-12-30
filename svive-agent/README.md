# Insurance knowledge base MCP server

Python stdio server for `rating_doc_chunks`, `ratebook_chunks`, and
`indexed_files` in `rag_data`. Existing installations can read the legacy
`chunks` table until migrated. The indexer and MCP server share the Ollama embedding and hybrid
retrieval functions in `search.py`. Retrieval takes up to 30 candidates each
from pgvector cosine distance and PostgreSQL full-text search, then combines
their ranks with reciprocal rank fusion.

## Setup

With Python 3.11+ and an existing PostgreSQL index, run from this directory in
PowerShell.

```powershell
python -m venv .venv
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
ollama pull nomic-embed-text
```

Edit `.env` to point to your PostgreSQL host, port, database and credentials.
The example uses PostgreSQL's default port 5432. Set the port your database
listens on. For the MCP process,
use a database role with `CONNECT` on the database, `USAGE` on the schema
containing the tables and pgvector extension, and `SELECT` on
`rating_doc_chunks`, `ratebook_chunks`, `rag_chunks`, and `indexed_files`.
For a legacy index, the reader also needs `SELECT` on `chunks`.
Connections open with read-only transactions.
Set `RAG_DATA_DIR` to the original document root containing `ratebooks` and
`rating_docs`. Set `OLLAMA_URL` to the running Ollama server and
`OLLAMA_EMBED_MODEL` to the same 768-dimensional model used to build the
index. Process environment variables take precedence over `.env`.

```powershell
.\.venv\Scripts\python.exe mcp_server.py
```

An MCP client launches this command and exchanges messages over stdin and
stdout. Each tool call is logged as JSON with a UTC timestamp, tool name, input
arguments, and duration in milliseconds to `mcp_calls.log` next to the
server. The log rotates at 5 MB and retains three backups. The process needs
write access to this log location. Call arguments can contain document queries
and should be handled accordingly.

## MCP Inspector

With Node.js and npm installed, start the [official MCP Inspector](https://github.com/modelcontextprotocol/inspector).

```powershell
npx @modelcontextprotocol/inspector .\.venv\Scripts\python.exe mcp_server.py
```

Open the Inspector URL printed in the terminal, select **Connect**, then
**Tools** and **List Tools**. Run these calls in order.

| Tool | Example arguments | Result |
| --- | --- | --- |
| `calculate` | `{"expression":"round(125.5 * 1.15, 2)"}` | Expression and result |
| `list_files` | `{"folder":"ratebooks"}` | Indexed paths, types, and chunk counts, including zero-chunk files |
| `search_documents` | `{"query":"base premium","folder":"ratebooks","k":5}` | Ranked chunks, best cosine similarity, keyword match count, and grounding signals |
| `get_index_status` | `{}` | Chunk and file totals by folder, latest indexing timestamp, active indexing, and health |
| `get_chunk` | `{"chunk_id":123}` | Full content and metadata. Use a chunk ID from your search. |
| `get_table_rows` | `{"file":"ratebooks/example.xlsx","sheet":"Rates","start_row":1,"end_row":3}` | Ordered rows with ordered cell values. Use a path and sheet from your index. |

Omit `folder` to search or list both folders. The MCP SDK may wrap a list
under `result` in structured output.

Spreadsheet ranges are inclusive and use the indexer's numbering. Data row
1 is the first row after the header, or physical row 2 in Excel. The tool
returns up to 200 rows per call from XLSX, XLSM, XLS or CSV. Use `csv` as
the CSV sheet name. Excel returns cached formula values and JSON nulls for
blank or uncached cells. Dates and times use ISO strings, and durations use
seconds. CSV cells are strings, including empty fields. The tool checks the
source file's indexed size and modification time before reading it.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The suite uses mocked PostgreSQL and Ollama calls, a temporary workbook,
and a stdio client/server smoke test. The Inspector calls above exercise a
live index.

## Indexing

Install `requirements-index.txt` to use the supplied indexer. Run the
`index` command separately with a PostgreSQL role authorized to create the
schema and update the index. Set that role's credentials in the indexing
process environment to override the server's read-only credentials in
`.env`.

For an existing index, migrate storage without running Ollama or reading the
source documents.

```powershell
.\.venv\Scripts\python.exe rag_index_pg.py migrate-storage
```

The migration creates `rating_doc_chunks` for rating documents,
`ratebook_chunks` for ratebooks, and the `rag_chunks` view for combined
searches. It copies existing IDs, text, and embeddings inside a transaction.
The legacy `chunks` table remains an unchanged snapshot after migration.
Subsequent indexing writes to the two new tables. Running `index` also
performs the migration if it has not been run yet.

If the indexing role and MCP reading role differ, grant the reader access
after the migration. Replace `rag_reader` with your `PGUSER`.

```sql
GRANT SELECT ON rating_doc_chunks, ratebook_chunks, rag_chunks, indexed_files TO rag_reader;
GRANT SELECT ON index_worker_status TO rag_reader;
```

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-index.txt
.\.venv\Scripts\python.exe rag_index_pg.py index
.\.venv\Scripts\python.exe rag_index_pg.py query "base premium" --folder ratebooks -k 5
```


## Local Ollama agent

Install the server requirements and configure the same `.env` used by the
MCP server. Start Ollama locally and pull the chat model. For an Ollama server
configured to disable cloud features, set `OLLAMA_NO_CLOUD=1` in the Ollama
server's environment before it starts. [Ollama local FAQ](https://docs.ollama.com/faq)

```powershell
ollama pull qwen3:8b
.\.venv\Scripts\python.exe agent.py "How is the minimum premium applied in Texas?"
.\.venv\Scripts\python.exe agent.py --stream
```

The agent starts `mcp_server.py` as a subprocess, discovers its tool schemas,
and calls the local Ollama chat endpoint. `OLLAMA_CHAT_MODEL` defaults to
`qwen3:8b`. To switch models, run `ollama pull gpt-oss:20b` and pass
`--model gpt-oss:20b` or set `OLLAMA_CHAT_MODEL=gpt-oss:20b`. The chat
endpoint must use a loopback address. `AGENT_MEMORY_TURNS` defaults to four
user-and-assistant exchanges. In interactive mode, enter `:quit` to exit.
`AGENT_CONTEXT_TOKENS` defaults to 16,384 so the model can keep several
document results in context.

The default CLI output is JSON with `answer`, `sources`, and `tool_calls`.
Source IDs in the answer map to file paths and locations in `sources`. The
trace records arguments, result summaries, durations in milliseconds, and
statuses. With `--stream`, the CLI prints final-answer text as it arrives.
The Python API also returns the complete structured result after streaming.

```python
async with open_agent() as agent:
    result = await agent.answer("What ratebook covers this policy?", on_token=print)
```

Import `open_agent` from `agent` and run the example inside an async
function. The agent gives the model up to six tool-call rounds and a
separate answer-generation request with tools disabled when it has
documentary evidence. Logs are written to `agent.log` and can contain
questions, tool arguments, and answers.

### Evaluation

Create a UTF-8 CSV with `question` and `expected_answer` columns. Use
expectations from your own indexed documents.

```csv
question,expected_answer
"What is the minimum premium for the test policy?","$125"
```

```powershell
.\.venv\Scripts\python.exe evaluate_agent.py cases.csv
.\.venv\Scripts\python.exe evaluate_agent.py cases.csv --contains
.\.venv\Scripts\python.exe evaluate_agent.py --grounding-checks
```

The evaluator starts each case with empty conversation memory. Its JSON
report includes accuracy, total and mean executed tool calls, agent
failures, tool failures, and per-question results. The default match is
exact after ignoring case, extra whitespace, and inline source IDs.
Use `--contains` for a reference phrase embedded in a longer answer.


## Run the full local application

From the project folder in PowerShell, use Python 3.12 or 3.13 to create a
virtual environment and configure the app. Keep an existing `.env` if you
already have one.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-ui.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

If the Windows launcher selects a different runtime, call the installed
Python 3.12 executable directly.

```powershell
& "$env:LOCALAPPDATA\Python\pythoncore-3.12-64\python.exe" -m venv .venv
```

1. Start PostgreSQL with pgvector installed. Create the `rag_data` database if
   needed. Set `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, and `PGPASSWORD` in
   `.env` for reading the index. Use your actual PostgreSQL port.
2. Set `RAG_DATA_DIR` to the absolute directory containing `ratebooks` and
   `rating_docs`. Set `RAG_INDEX_DATABASE_URL` to a PostgreSQL connection string
   for a role that can create and update the index. Set `CHAT_DATABASE_URL` to a
   connection string for a role that can create and write the chat and feedback
   tables. Both settings fall back to the `PG*` connection if left blank. Use the
   same index database for reading and indexing. The chat database can be separate.
3. Start Ollama locally. If the desktop app is already running, use its existing
   service. Otherwise run `ollama serve` in a separate terminal. Pull the embed
   model and a local chat model.

```powershell
ollama pull nomic-embed-text
ollama pull qwen3:8b
```

Launch Streamlit.

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```

With the virtual environment activated, `streamlit run app.py` runs the same
application. Open [the local app](http://localhost:8501). Streamlit starts MCP
over stdio automatically when needed. For a fresh index, click **Re-index data**
in the sidebar, or run `.\.venv\Scripts\python.exe rag_index_pg.py index` once.

The UI binds to loopback and disables Streamlit usage telemetry. Indexed documents
are read through the read-only role. Chat history and feedback are stored in
`agent_chats`, `agent_chat_turns`, and `agent_feedback`.

### Test the UI step by step

| Feature | How to test |
| --- | --- |
| Connections and models | Click **Refresh connections**. Check that PostgreSQL, Ollama, and MCP show connected. The model picker lists models installed in the local Ollama service. |
| Indexing | Add or update a document under either index folder. Click **Re-index data** and watch the output, then confirm the document appears in **Browse documents**. The UI stays available during indexing. |
| Document browser | Switch the folder filter, choose a file and a chunk, and verify the preview shows the stored file and location. Spreadsheet excerpts appear as tables. |
| Chat and progress | Leave the folder filter on **All**, ask a question with a known answer in your documents, and watch the progress status and streamed answer. Ask a follow-up to check conversation context. |
| Retrieval settings | Select a folder and change **Top-k** or **Max tool rounds**. Ask another question and inspect **Agent steps** to verify the actual search arguments. Use **All** for questions that require both rating rules and ratebook values. |
| Sources and tables | Open **Sources** after asking for a spreadsheet factor. Check the file, sheet or page, row range when present, and retrieved excerpt. If the agent called `get_table_rows`, check the numbered rows and blank cells in the table. |
| Copy and feedback | Click **Copy answer** and paste into a local editor. Vote with thumbs up or down, reopen the conversation, and check the vote persists. |
| Saved chats | Click **New chat**, then select an earlier conversation in the sidebar. Reload the browser to verify it is restored from PostgreSQL. |
| Error handling | With Ollama stopped, refresh connections and confirm the UI explains the unavailable model. If PostgreSQL is unavailable, completed turns stay in the current browser session and offer **Retry saving**. |

Run the automated checks with `python -m unittest discover -s tests -v` from
the UI environment.

## Angular frontend and Python API

The Angular app opens on the ratebook index and uses the same PostgreSQL,
Ollama, and MCP configuration as the Streamlit workspace. Keep the Python
backend and Angular dev server running in separate terminals.

From the repository root, start the API.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-api.txt
.\.venv\Scripts\python.exe -m uvicorn api:api --host 127.0.0.1 --port 8000
```

In a second terminal from the repository root, start Angular with a Node.js
version supported by Angular 21, such as Node.js 22.12 or later in the 22.x line.

```powershell
cd frontend
npm ci
npm start
```

Open [the Angular workspace](http://localhost:4200). The Angular dev server
proxies `/api` to port 8000, and the API documentation is available at
[localhost:8000/docs](http://127.0.0.1:8000/docs). Use `npm run build` from
`frontend` to compile the app. The dev proxy is configured in
`frontend/proxy.conf.json`.

Use **Re-index Ratebooks** and **Re-index Rating documents** to start each
worker independently. Both can run at the same time. From the repository
root, use either command for a single folder or omit `--folder` to start both.

```powershell
.\.venv\Scripts\python.exe rag_index_pg.py index --folder rating_docs
.\.venv\Scripts\python.exe rag_index_pg.py index --folder ratebooks
```

Angular defaults to **Strict (documents only)**. Strict mode verifies numeric
values and citations before displaying the answer. **General knowledge** is a
per-request option and displays a separate badge. Both modes require at least
one indexed chunk. Set `MIN_SIMILARITY` in `.env` to tune the cosine cutoff
(default `0.55`). A keyword match also qualifies for grounding.

Indexing creates the status table and records timestamps for newly indexed or
updated files. Existing files without a recorded timestamp show an unknown
last update until an indexed file is written. The evaluator accepts an optional
`expected_status` column and reports the rate of correct `NOT_FOUND` responses.
