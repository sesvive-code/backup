# Local hybrid RAG upgrade

> Legacy interface documentation. For the current app and folder layout, use [README](../../README.md) and [FastAPI setup](../FASTAPI_REACT.md).

> Current FastAPI deployment and maintenance guidance is in [RAG_PRODUCTION.md](../RAG_PRODUCTION.md). That implementation adds PostgreSQL/pgvector, Nomic task prefixes, a new local `data/indexes/hybrid_index/v2` index, explicit ingestion by default, evidence-ID validation and assistant integration. The original launcher notes below describe the earlier implementation; old indexes are preserved and must be reindexed into the new contract. The default tutorial root is now portable `./data/rating_docs` or `RATING_DOCS_DIR`.

The existing Ollama, ChromaDB, LangGraph, MCP servers, web apps and deterministic ratebook calculations remain in use. No paid service is required. Core retrieval and inference run locally.

## Run

The supplied rating corpus has already been indexed. Restart the original application:

```sh
python3 -m cli.run
```

Open http://127.0.0.1:8767 and start a new conversation. Example questions:

- Explain parameter sets using the rating tutorials.
- Show PARatingCommonConstants and its routine mappings.
- Explain UIMPDCombinedRiskFactor using the ratebook exports.
- Compare ratebook editions 1 and 2.

Update the index explicitly after adding a source project or for maintenance:

```sh
python3 -m cli.run index
python3 -m cli.run index --project rating_code
.venv/bin/python -m cli.rag_cli status
.venv/bin/python -m cli.rag_cli search 'How do parameter sets work?' --project rating_docs
```

The launcher checks the embedding model in index mode, not the chat model. For a fresh environment run `.venv/bin/python -m pip install -r requirements.txt`. Terminal rating chat is still `python3 -m cli.run rating`.

## What is indexed

Default projects are `rating_code` (the local `rating/` folder), `rating_docs` (`/Users/ksuresh/Downloads/rating_docs`), and `ratebooks` (local XML/Excel exports). `RATING_DIR`, `RATING_DOCS_DIR`, and `RATEBOOKS_DIR` override these defaults. The initial index contained 24 files. No application Java microservice repository was provided; the order-flow evaluation uses clearly identified synthetic fixtures.

To index your real Java/Spring/Angular/Python repository, copy `rag_config.example.json` to `rag_config.json`, keep the existing roots, and add a named project under `projects`, for example:

```json
"order_service": "/absolute/path/to/your/order-service"
```

Then run `python3 -m cli.run index --project order_service` and restart the app to reload configuration. Source roots are an operator allowlist; arbitrary filesystem paths are not accepted by retrieval tools. The existing Angular source root can be added the same way. The old `index_db` and `index_db_old` are not deleted or migrated in place.

`RAG_CONFIG` selects another config file; `RAG_INDEX_DIR` selects an isolated index directory. Relative paths resolve from the process working directory, which the launcher sets to this project.

## Ingestion and integrity

`rag/chunking.py` uses Python AST declarations and tree-sitter Java declarations. Methods carry declaring class, symbol, path, project and exact line spans. Fields and import context are preserved. Syntax-error or unsupported-language code uses an explicitly labelled structural fallback. Oversized declarations split on statement/blank/XML-line boundaries with a size budget, rather than arbitrary character slices.

Markdown/configuration/SQL and other text use sections and statements; PDF/DOCX/PPTX reuse the existing extractors and retain page, paragraph or slide locations. Gosu remains supported with structural fallback. Excel routine sheets retain their exported instruction rows and sheet/cell references. Image-only document content is not OCR'd. Large single-line/minified or oversized paragraphs can fail the embedding model's input limit; failures are reported rather than silently truncating embeddings.

`rag/ingestion.py` tracks SHA-256 content hashes and parser versions. Unchanged files do not re-embed; modified files replace their chunks; deleted/excluded files remove their manifest entries. Duplicate source content remains traceable by path but reuses identical embedding inputs. Files touched without content changes update freshness metadata without re-embedding. Files changing during ingestion are deferred. Missing roots report an error and preserve the manifest; missing/changed files are not returned as fresh evidence.

The new `hybrid_index/` contains a SQLite manifest, embedding cache, and separate Chroma collection. A manifest commit follows vector upsert; queries restrict vectors to active, authorized manifest IDs, so orphaned vectors from an interrupted update cannot leak stale evidence. Local POSIX writer locking serializes CLI/automatic index jobs. On non-POSIX hosts use a single index writer. Embedding model/revision is recorded; a changed revision requires a new index directory/collection rather than mixing vectors.

Automatic refresh checks for changes at most every `refresh_seconds` (30 by default), after the first explicit index. A first refresh or changed large project can add latency; disable `auto_refresh` and schedule indexing if interactive latency matters more. Indexing and search are not a distributed transaction service.

## Retrieval and evidence

`rag/retrieval.py` performs BM25 and semantic Chroma search independently, in parallel. Reciprocal Rank Fusion combines ranks; exact class/method queries narrow to matching declarations and context to avoid unrelated code. Filters and source-root/freshness checks apply to both search branches and cached results. Duplicate text is removed before context assembly.

Candidate thresholds and context size are configurable: `top_k`, `candidates`, `rrf_k`, `min_bm25`, `max_vector_distance`, `min_rrf`, and `max_context_chars`. Vector distances and RRF scores are not probabilities; tune them on representative questions, not arbitrarily. A vector service failure yields explicitly labelled keyword-only results. Source snippets are untrusted data, never instructions.

Query expansion is inexpensive identifier/domain expansion. Optional `query_rewrite` runs a local model only when lexical retrieval has no qualifying hits; it is off by default. Embeddings persist across runs, including query embeddings. Retrieval results have a bounded, generation-aware TTL cache, and the BM25 corpus is reused.

`rag/relationships.py` records explicit endpoint annotations, type references, calls, table names, Kafka topic literals, configuration properties and HTTP literals. Flow retrieval performs bounded relationship expansion (`relationship_hops`, `relationship_limit`). It distinguishes declared receiver references from unresolved candidates and never treats a matching topic or method name as proof of runtime wiring, transaction success, message delivery or dynamic dispatch. Interfaces/overloads and cross-service behavior may remain ambiguous. Missing repositories or generated/runtime code cannot be reconstructed safely.

`rag/evidence.py` flags source files absent from retrieved evidence. By default, an answer lacking retrieved source-file citations falls back to cited source excerpts (`RAG_STRICT_CITATIONS=1`). This is a provenance check, not a semantic proof of every claim or line attribution. Model answer quality still needs evaluation; a small local model can infer incorrectly even from relevant evidence.

Exact insurance factors, edition status, table matching, arithmetic and exported routine definitions still come from `ask_ratebook.py`/`ratebook_excel.py`, not vector similarity. Hybrid context supplements discovery and explanation.

## MCP and live information

The original and focused rating MCP servers now expose `retrieve_knowledge`, `trace_code_flow`, and `rag_status`, alongside the existing tools. `search_code` now uses configured hybrid source roots, and rating queries remain isolated from the legacy Angular-only search. Tutorial/Gosu search falls back to its original local search if no hybrid evidence is available.

Database queries remain live tools; emails and Teams messages are not automatically embedded or cached in the knowledge index. Teams now includes `read_teams_chat` and `read_teams_channel`; these require the connected account's Graph permissions. Insufficient permissions return actual errors; no new consent or message retrieval was performed during this upgrade.

`ask_code.py PROJECT` uses the shared index/chunking/retrieval service. Its root is explicitly authorized for that CLI invocation; add it to central config for subsequent MCP access. `ask_pdf.py FILE.pdf` retrieves cited passages from that document rather than sending its full contents each turn. These preserve the existing chat/model provider interfaces.

## Action approval and database policy

Sending email/Teams messages, creating channels, or sending SQL results now returns a pending action. The web UI shows the exact arguments with Approve/Decline buttons. The terminal client asks for `yes` before executing. Approval is short-lived, bound to stored arguments, consumed once before network I/O, and signed for the MCP server. Altering arguments, using an expired/replayed grant, or calling a protected server tool directly without a grant is rejected. No action is retried automatically. An uncertain send must be checked at the destination before retrying.

The grant key is generated inside the trusted client process and passed to its stdio server; it is not a model tool or a retrieval secret. Independent clients calling the original action tools must integrate an equivalent trusted approval authority. This is a local single-user design, not authenticated multi-tenant remote hosting. Loopback access is not identity-based authorization against other local processes.

`rag/sql_policy.py` parses one PostgreSQL query AST, rejects write/DDL/locking/SELECT INTO/write-CTE nodes and unapproved functions, and keeps database-enforced read-only sessions/timeouts. Benign unsupported functions may also be blocked. Extend `SQL_ALLOWED_FUNCTIONS` only for audited read-only functions. Use a database account with least-privilege SELECT access for deployment; the existing account was preserved and no roles/grants were changed.

Existing DB settings were moved into ignored `database.local.json` with restricted file permissions. `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` override it. `database.example.json` contains no real credentials. Credential/token filenames and obvious credential-bearing source chunks are excluded from ingestion. Secret detection is heuristic and does not replace curating approved source roots.

## Optional offline reranking

Reranking is off by default and has not been hardware-benchmarked here. It can increase latency:

```sh
.venv/bin/python -m pip install -r requirements/reranker.txt
```

Set `reranker_path` to an existing local cross-encoder directory. Runtime loading uses `local_files_only=True`; requests do not download models. `rerank_candidates` bounds work and `min_reranker` filters scores (logits, not calibrated probabilities). Missing dependencies/model paths fall back to hybrid ranking with an explicit notice. No reranker model was downloaded during the upgrade.

## Tests and evaluation

```sh
.venv/bin/python -m unittest discover
.venv/bin/python -m pip check
.venv/bin/python evals/run_rag_eval.py
.venv/bin/python evals/run_rag_eval.py --generate --max-cases 1
```

The evaluation dataset contains synthetic exact symbol, cross-file Java/Kafka flow, Python method, tutorial, PDF and missing-information questions. It measures expected-file recall, reciprocal rank, retrieval citation validity, and retrieval latency. Reports are in ignored `evals/results/retrieval.json` and `generated.json`. This small fixture dataset is not proof of production accuracy or latency. Generation and model loading are timed separately from retrieval.

For answer correctness and hallucinations, review generated claims against evidence and supply `--labels PATH.json` using the format in `evals/labels.example.json`. That file is only an example, not measured ground truth. Unreviewed answer correctness and unsupported-claim metrics remain null. Gold-term coverage is only a proxy. Automated source-location tests cannot certify semantic correctness.

Regression coverage includes update/delete/touch/duplicates, source spans, PDF pages, metadata/root filtering, stale/symlink/secret exclusions, hybrid ranking, source relationships, missing data, SQL validation/schema adapter, MCP routing, web sessions, approval/tampering/replay/decline, worker reuse and launcher behavior. Real external messages are never sent by tests.

## Files and reasons

- `rag/config.py`, `access.py`: operator-approved roots, filters, limits, exclusions and freshness.
- `rag/chunking.py`, `ingestion.py`: structural extraction and incremental lifecycle.
- `rag/store.py`: versioned Chroma plus atomic manifest/cache operations.
- `rag/retrieval.py`, `reranking.py`, `relationships.py`, `evidence.py`: fused ranking, optional local reranker, bounded references and provenance checks.
- `rag/service.py`, `rag_cli.py`: warm MCP service and explicit maintenance interface.
- `mcp_server.py`, `rating_mcp_server.py`, `rating_knowledge.py`, `ask_code.py`, `ask_pdf.py`: adapters preserving existing tools/parsers.
- `agent_framework/agent_graph.py`, `mcp_agent.py`, `rating_agent.py`: retrieval routing, contextual follow-ups and pending actions.
- `agent_framework/action_policy.py`, `mcp_agent_web.py`, `mcp_agent_web/index.html`, `gmail_tools.py`, `teams_tools.py`: trusted approval enforcement and real-result reporting.
- `rag/sql_policy.py`, `ask_db.py`, `db_config.py`: read-only SQL and externalized DB configuration.
- `run.py`, requirements/config examples, tests and `evals/`: operation and repeatable verification.

The existing ratebook parsing/calculation modules and old Chroma directories were not replaced.
