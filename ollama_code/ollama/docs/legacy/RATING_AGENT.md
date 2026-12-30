# Rating tutorial and ratebook agent

> Legacy interface documentation. For the current app and folder layout, use [README](../../README.md) and [FastAPI setup](../FASTAPI_REACT.md).

Run from the original `ollama` project:

```sh
cd /Users/ksuresh/Documents/be-workspace/ollama
python3 -m cli.run rating
```

Ollama's model service must be running with the configured `OLLAMA_MODEL` (default `qwen2.5-coder:7b`). This focused agent starts `rating_mcp_server.py` automatically, uses the shared LangGraph workflow, and needs no school database or Gmail connection.

Tutorials are read recursively from `/Users/ksuresh/Downloads/rating_docs`. Override with `RATING_DOCS_DIR` if moved. Supported formats are PPTX, DOCX, PDF, TXT, MD and RST. Extraction reads text, not images or diagrams; image-only pages need OCR. Added or modified files are reloaded automatically. Search is local lexical retrieval and does not require an embedding model or cloud index.

Actual ratebook definitions and values come from `ratebooks/` XML/Excel exports and matching `rating/` Gosu references. Existing `RATEBOOKS_DIR` and `RATING_DIR` overrides still apply. Tutorials explain concepts and can describe a different PolicyCenter version; current exported values must be cited from actual ratebooks.

Example questions:

- How do rate routines use parameter sets?
- Explain rate table maintenance configuration.
- Show Underinsured_Motorist_Property_Damage_Limit_PC_RR and explain its factors.
- How does UIMPDCombinedRiskFactor affect AdjustedRate?
- What is the DriverAgeFactor for DriverAge 22?
- Compare ratebook editions 1 and 2.
- How are rating worksheets related to CostData?

The tools return cited snippets (file plus slide, paragraph, page or line location). The agent must answer using retrieved data, name the ratebook edition for values, and state missing information rather than inventing an answer. Retrieval relevance depends on query wording and available text; not every question will have an answer in these files.

These tools are also registered in the original `mcp_server.py`, so restarting `python3 -m cli.run` makes them available to the existing agent webpage at http://127.0.0.1:8767.

To share only rating tools with other MCP applications over HTTP, start this server separately:

```sh
.venv/bin/python -m assistant.rating_mcp_server --http
```

Endpoint: `http://127.0.0.1:8771/mcp`. Clients can discover `ask_rating`, `search_rating_docs`, `list_rating_sources`, `ask_ratebook`, `ratebook_lookup`, and `ratebook_compare`. The focused CLI above uses its own stdio connection by default; HTTP is for other applications.

Verify with:

```sh
.venv/bin/python -m unittest tests.test_rating_knowledge tests.test_langgraph tests.test_mcp_agent_web tests.test_ratebook_web tests.test_run
```

In the full agent webpage, rating questions retrieve local rating sources first and exclude the Angular code-index tools. `search_rating_code` searches `.gs`/`.gsx` files directly in `rating/`; no Angular indexing is needed. Database connections are opened only for database tools, so a database outage does not prevent local rating retrieval. Use the full webpage for database questions; the focused `run.py rating` CLI intentionally exposes only rating tools.

Hybrid RAG is now available for configured local sources. Refresh with `python3 -m cli.run index`; see [HYBRID_RAG.md](HYBRID_RAG.md). Exact ratebook factor tools remain authoritative.
