# LangGraph application structure

Run the project as before:

```sh
python3 -m cli.run
```

For a fresh environment, install the shared dependencies first:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Ollama, the configured model, PostgreSQL, and integration credentials are the same local services/configuration used before the migration. LangGraph does not require a hosted service or a new model API key for these workflows.

The framework is in `agent_framework/`:

- `agent_graph.py`: `prepare → model → tools → model`, ending at `finish`. Conditional edges route final answers and errors, cap model steps, and stop immediately after message sending or channel creation. MCP tools execute serially without automatic retries.
- `ratebook_graph.py`: retrieves Excel routine instructions, Gosu source references, or XML context. Direct source answers end immediately; free-text questions route to the explanation node. Local lookup/comparison algorithms remain deterministic Python functions.
- `model_graph.py`: common model node for plain chat and PDF questions, preserving Ollama's response/chunk interfaces; retrieval and answer nodes for indexed code questions.
- `sql_graph.py`: SQL generation, read-only validation, execution, bounded correction, and result explanation. Only a failed read query is corrected, once.

`mcp_agent.py` owns the CLI and compatible `AgentConversation` adapter. Its `ask()` method invokes the compiled graph; the old handwritten orchestration loop has been removed. `mcp_agent_web.py` calls that same adapter. It keeps conversation state isolated under server-generated IDs. `ask.py`, `ask_pdf.py`, `ask_code.py`, `ask_db.py`, and `ask_ratebook.py` use the shared graph workflows. Code indexing, PDF extraction, spreadsheet/XML parsing, database access, Gmail and Teams functions remain ordinary tool/data adapters.

Conversation history and the last SQL result are passed explicitly into graph state each turn and returned to the existing in-memory conversation store. History is not persisted across server restarts. No durable checkpointer or resume/replay mechanism has been enabled for tools that send messages. The change does not introduce automatic retries for actions.

The HTTP endpoints, branded pages, CLI entry points, and one-file launcher remain compatible. The SQL and code CLIs now print the completed grounded answer; plain chat still streams chunks. Archived `teams_tools_backup.py` is not part of the running application.

Verification:

```sh
.venv/bin/python -m unittest tests.test_langgraph tests.test_mcp_agent_web tests.test_ratebook_web tests.test_run
.venv/bin/python -m pip check
```

Tests cover graph node structure, streaming, retrieval, SQL correction/validation, agent step limits, tool history after model failure, send receipts/no retry, sessions, HTTP isolation, ratebook data, and launcher behavior. Messaging tests use mocks and do not send messages.

Implementation follows the [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) using typed state, nodes, conditional edges, and compiled synchronous/asynchronous invocations.

Performance: the agent webpage reuses one MCP process/session through `mcp_worker.py`, serializing requests to the shared local model/tools. Rating turns use a shorter focused system prompt. Model context includes at most three recent user turns; older tool outputs within those turns are shortened to 2,000 characters, while the current turn is retained. Full conversation/source data is still stored on the server. Model timing appears under `agent.performance`.

Hybrid RAG: `rag/service.py` supplies the retrieval tools without replacing the existing graph. Pending actions are returned before execution and resolved only through trusted CLI/web approval. Read [HYBRID_RAG.md](../legacy/HYBRID_RAG.md) for index lifecycle, filtering and evaluation limits.
