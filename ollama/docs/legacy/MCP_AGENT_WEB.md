# MCP agent web chat

> Legacy interface documentation. For the current app and folder layout, use [README](../../README.md) and [FastAPI setup](../FASTAPI_REACT.md).

Run from this folder using the existing virtual environment:

```sh
.venv/bin/python -m legacy.mcp_agent_web
```

Open http://127.0.0.1:8767. Use `--port 8768` if the port is busy.

The page runs the LangGraph workflow through `AgentConversation` in `mcp_agent.py`, the same tool loop as the CLI. Ask general questions or use the MCP server's configured tools for application code, the school database, Gmail, Teams, and ratebooks. The sidebar discovers actual MCP tool names. A successful tool listing confirms MCP connectivity; individual tools and Ollama can still report service errors.

Ratebook questions use the tools registered by `ask_ratebook.py`: routine names resolve to Excel instruction sheets first, then Gosu references and XML. Exact factors use `ratebook_lookup`; edition differences use `ratebook_compare`. No nested model call is needed to retrieve ratebook context.

Conversation messages, tool results, and the last SQL result are held in server memory under a random conversation ID. They are never accepted as browser-supplied history. Each browser tab starts separately. New conversation clears that conversation on the server. Idle conversations expire after one hour; restarting the server clears all conversations. Web requests reuse one MCP subprocess and session on a dedicated worker. Requests execute sequentially; conversation histories remain separate. This keeps parsed ratebooks and tutorials warm. Failed requests are not automatically replayed.

The web app inherits the CLI's tool behavior, including sending messages only on explicit requests and reporting actual send receipts. Tool failures are not automatically retried. If a request times out, it may still be running on the server: check the destination before retrying a send. Expand tool activity to inspect arguments and actual returned data.

Use your existing Ollama setup and MCP dependencies. `OLLAMA_MODEL`, `OLLAMA_HOST`, `RATEBOOKS_DIR`, and `RATING_DIR` apply as before. `MCP_PYTHON` can override the interpreter used for `mcp_server.py`; by default it uses the interpreter running the web app. The MCP server's configured database and other services must be available. This change does not install or reconnect integrations.

The server binds to loopback and checks Host and Origin. It serves only the chat HTML and company logo; local source, credential, and token files are not HTTP routes. Keep this local interface on your own computer.

The original interfaces still run independently:

```sh
.venv/bin/python -m assistant.mcp_agent
.venv/bin/python -m legacy.ratebook_web
```

Run regression checks without using live email or Teams tools:

```sh
.venv/bin/python -m unittest tests.test_mcp_agent_web tests.test_ratebook_web
```
