# Maintaining RAG for the internal team

For this application and your existing PostgreSQL infrastructure, use **PostgreSQL + pgvector for the shared deployment**. Keep embedded Chroma for local development. The database choice is only one part of answer quality: source curation, structured extraction, retrieval evaluation and grounding matter just as much.

Chroma itself is capable of production deployment. Its documentation recommends a server-backed client for production rather than the embedded `PersistentClient` used by the original code. See [Chroma clients](https://docs.trychroma.com/reference/python). PostgreSQL is the recommendation here because you already operate it and can back up metadata, chunks and vectors together. It is not a claim that pgvector is always faster than Chroma.

## What changed

The FastAPI assistant now retrieves from the configured `rating_code`, `rating_docs` and `ratebooks` projects before generating explanations. Exact routine/source lookups and ratebook inventory retain direct engine routes. Structured table data stays separate from approximate document retrieval. The legacy CLI/HTTP launchers retain their previous answer paths; the new grounded assistant is `/api/ask` in `backend.main`.

The PostgreSQL store updates a file's chunks, vectors, manifest entry and generation number in one transaction. A failed replacement leaves the previous committed file intact. A schema-wide advisory lock prevents competing index jobs. Query embeddings use a shared persistent cache; retrieval-result caches remain bounded and local to each process.

Evidence has IDs such as `[S1]`, source paths and locations. The API returns only evidence that fits the actual prompt budget. The model supplies paragraphs and their source IDs through a structured JSON schema, and the server renders those declared citations. Every generated paragraph must include a supplied citation ID; a missing/unknown ID or a failed model call falls back to retrieved excerpts. With no evidence, generation is skipped. **This validates provenance and paragraph citation coverage, not the semantic truth of each model claim.** Human review and regression questions are still necessary.

Other fixes include bounded embedding batches/timeouts, Nomic's distinct document/query prefixes, portable config paths, stale-source/root checks, chunk budget enforcement, read-only retrieval diagnostics, deployment authentication and a concurrency limit. Oversized single-line code is rejected with its line number; format it before indexing so exact line citations remain valid. Document pages and long paragraphs are split within their location. Image-only documents still need OCR before ingestion.

## Retrieval path

1. Route inventory and exact routine requests to the existing parser/source engine.
2. For explanations, retrieve authorized, fresh chunks using BM25 and vector similarity in parallel.
3. Combine ranks using Reciprocal Rank Fusion, optionally rerank with a local cross-encoder, and remove duplicate text.
4. Pack relevant parsed XML data and retrieved passages into a bounded evidence JSON packet. Preserve room for both types of evidence.
5. Generate structured paragraphs and citation IDs using Ollama; validate their shape, IDs and coverage; otherwise return the actual evidence or abstain.

Previous user questions can supply terms for a short contextual follow-up. Previous assistant text is never accepted as new evidence. A model is not allowed to choose source roots. The assistant scopes retrieval to rating projects; `/api/rag/search` can inspect other operator-configured projects explicitly.

## Development with Chroma

```sh
.venv/bin/python -m pip install -r requirements/web.txt
cp config/rag_config.example.json config/rag_config.json
mkdir -p data/rating_docs
```

Put tutorial documents in `data/rating_docs/`, or edit that project root to your actual tutorial directory. Keep secrets and unrelated private projects out of approved source roots. Relative paths resolve from the JSON file's directory, not the process working directory.

Install/pull the models deliberately if they are not already available:

```sh
ollama pull nomic-embed-text
ollama pull qwen2.5-coder:7b
.venv/bin/python -m cli.rag_cli index
.venv/bin/python -m cli.rag_cli search 'How do parameter sets work?' --project rating_docs
```

The new local index defaults to `data/indexes/hybrid_index/v2`, collection `hybrid_v2`. Old indexes are preserved. Older unprefixed embeddings must not be mixed with the new Nomic prefixes. If your existing config still points to `hybrid_index`/`hybrid_v1`, update it to the new location and index again.

Run the API and React app using [FASTAPI_REACT.md](FASTAPI_REACT.md). Automatic ingestion is **off by default**; run an explicit index job after source updates.

## PostgreSQL setup

Use a dedicated database or a dedicated RAG schema with explicit roles. Never point a migration command at the business database without reviewing that choice with its owner. No migration has been run against your existing PostgreSQL database during this work.

The database server must have the pgvector extension installed. The migration command creates `vector` in the `public` schema if absent; a DBA may need to install it first. Optional HNSW iterative scans require pgvector 0.8 or later. Exact search works without enabling HNSW.

```sh
.venv/bin/python -m pip install -r requirements/production.txt
cp config/rag_config.production.example.json config/rag_config.production.json
```

Edit `rag_config.production.json`:

- Set all source roots to the real approved directories. Create or remove a missing `rating_docs` project.
- Set `embedding_revision` to the **full installed model digest**, obtained with:

```sh
.venv/bin/python -c 'import ollama; print(next(m.digest for m in ollama.list().models if m.model == "nomic-embed-text:latest"))'
```

- Keep `embedding_dimensions: 768` for the default Nomic model. A different model may require another dimension and prefixes.
- Choose a new `postgres_schema`, such as `rag_rating_v1`. One schema holds one embedding contract.
- Keep `auto_refresh: false`.

Supply `RAG_DATABASE_URL` from your secret manager/environment, using the **migration role**, then run:

```sh
export RAG_CONFIG="$PWD/config/rag_config.production.json"
.venv/bin/python -m cli.rag_cli migrate
```

The DSN uses normal PostgreSQL syntax (`postgresql://...`) or libpq connection parameters. Require verified TLS for a remote database, for example `sslmode=verify-full` with your CA configured. Do not commit a DSN or password into JSON or source code.

Have the DBA create separate runtime and worker login roles. [deploy/postgres_permissions.sql](../deploy/postgres_permissions.sql) grants runtime SELECT on evidence/state and SELECT/INSERT on the query embedding cache, while the indexer can update the source index. Apply it as schema owner using psql variables:

```sh
psql "$RAG_DATABASE_URL" \
  -v rag_schema=rag_rating_v1 -v app_role=rag_app -v worker_role=rag_worker \
  -f deploy/postgres_permissions.sql
```

Switch `RAG_DATABASE_URL` to the **worker role**, then index:

```sh
.venv/bin/python -m cli.rag_cli index
.venv/bin/python -m cli.rag_cli status
.venv/bin/python -m cli.rag_cli search 'PARatingCommonConstants'
```

Nonzero index exit status means ingestion errors need investigation. Unchanged files reuse embeddings. Modified/deleted files update incrementally. A missing source root preserves its old manifest for recovery but is excluded from fresh evidence. Another active worker causes an explicit failure; schedule a retry rather than running two writers.

## Start the shared application

Switch `RAG_DATABASE_URL` to the **runtime role**. Configure these environment variables through deployment secrets/settings:

- `APP_ENV=production`
- `APP_ALLOWED_HOSTS=rating.internal.example` — use your actual hostname; no wildcard.
- `APP_AUTH_USERNAME` and `APP_AUTH_PASSWORD` — a strong password of at least 16 characters is required.
- `RAG_CONFIG` — the configured production JSON path.
- `RAG_DATABASE_URL` — runtime credentials.
- `OLLAMA_HOST` and `OLLAMA_MODEL` — reachable model server and chat model.
- `RATEBOOKS_DIR` / `RATING_DIR` — align the exact engine with the RAG source directories if you changed defaults.
- `RAG_MAX_CONCURRENT=4` — in-flight retrieval/generation requests per API process; overload returns 429.

```sh
npm ci --prefix frontend
npm run build --prefix frontend
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1
```

Put the app behind your team's HTTPS reverse proxy. Preserve the original Host and scheme, and trust forwarded headers only from that proxy's known address. Browser Basic authentication protects the UI and API together. This is a shared team credential, **not named-user identity, per-user authorization, SSO or an audit trail**. Use your organization's authenticated gateway for those requirements. This code is not a multi-tenant service; all authorized team members share the approved corpus.

Production startup rejects missing credentials, unapproved host settings, local storage mode, automatic ingestion, missing migrations and embedding-contract mismatches. API documentation is disabled in production. `/api/health` is an unauthenticated liveness check; all other routes require authentication.

## Container packaging

A [Dockerfile](../Dockerfile) builds React and runs the API as a non-root user. It selectively copies application/source files; credentials and local indexes are excluded. Docker was unavailable in this workspace, so **the container build is provided but not validated here**.

Build the image in CI, scan it and lock its image/dependency digests before rollout. The production requirements pin direct dependencies; transitive dependencies are not fully locked by that file. Supply a deployment lockfile/SBOM in your pipeline.

Mount the configured JSON at `/app/config/rag_config.json` and set `RAG_CONFIG` accordingly. Source roots inside it must match container paths, such as `/app/data/rating`, `/app/data/ratebooks` and a read-only `/app/data/rating_docs` mount. Run migrations and index jobs with the same image/source snapshot and separate credentials. API and worker must see **the same source content, absolute root paths and freshness metadata**; do not index a host path and expect a differently rooted container checkout to pass freshness checks.

Ollama's `localhost` is different inside a container. Set `OLLAMA_HOST` to a reachable internal service. Keep the API/database/model services on private networks behind the gateway.

## Exact search versus HNSW

`vector_search: "exact"` is the initial PostgreSQL default. It ranks all eligible candidate vectors exactly and is a useful correctness baseline for a team corpus. It is not a promise of good latency at millions of chunks. BM25 also currently loads the authorized corpus into application memory and scores it there; it is not distributed full-text search.

For a larger corpus, measure exact-search latency first. To evaluate ANN:

1. Set `vector_search: "hnsw"` in a staging/new schema config.
2. Run `rag_cli.py migrate` as the migration role to build the HNSW index before serving traffic.
3. Compare recall against exact search, including restrictive project/language/symbol filters.
4. Tune `hnsw_ef_search`, then test the actual query plan, memory, p95 latency and concurrent load.

HNSW uses iterative scans in this implementation to reduce filtered-result under-filling. It remains approximate and may hit scan limits. See [pgvector filtering and iterative scans](https://github.com/pgvector/pgvector#filtering). For much larger corpora, move lexical retrieval/filtering into PostgreSQL full-text search or a dedicated search service, and avoid materializing every candidate ID in the API. That scalability work has not been claimed or benchmarked here.

## Maintain it

- **On source changes:** deploy the approved snapshot, run one worker index job, inspect its report and `/api/rag/status`, and run regression questions. Use an orchestrator job/scheduler rather than triggering ingestion in web requests.
- **On model or prefix changes:** create a new schema, pin the new digest/dimensions/prefixes, migrate/index/evaluate it, then switch `RAG_CONFIG`. Keep the old schema for rollback. Do not update vectors in place under a different model contract.
- **On retrieval changes:** keep reviewed questions with expected files and expected abstentions. Compare results before changing thresholds, top-k, chunk size or reranking. Similarity distance/RRF scores are not probabilities.
- **On backup:** use your normal PostgreSQL backup/PITR process and back up the exact source snapshot and nonsecret config. Test restore into a different schema/database. An index alone cannot replace the original corpus.
- **On rollback:** switch to the previous config/schema/source snapshot and restart API workers. Do not drop the old schema until the rollback window closes.
- **On cache growth:** the query/document embedding cache currently has no automatic TTL cleanup. Monitor its size and use a separately reviewed retention job. Result caches are bounded per process and invalidate on generation changes.
- **On quality incidents:** inspect the exact returned evidence packet. A valid citation can still accompany an incorrect interpretation. Keep insurance numeric decisions in deterministic lookups and business tests.

Use dedicated app and worker database credentials. The React Connected tools page and `/api/agent/*` expose the existing MCP agent; write actions require explicit approval of server-stored arguments. These integrations use configured account credentials; put named-user authorization at your authenticated gateway before shared deployment.

## Inspect and test

`GET /api/ready` checks storage access and a nonempty index. `GET /api/rag/status` additionally reports eligible/fresh chunks, backend, model revision, generation and reindex requirements. Readiness does not certify model availability, source freshness or answer quality.

`POST /api/rag/search` accepts `question` and optional `project`, `language`, `symbol`; it returns evidence without calling the chat model. `POST /api/ask` returns the answer plus `citations`, `retrieval.mode`, `retrieval.status` and notices. Semantic outages are labelled as keyword-only retrieval; no evidence produces abstention.

```sh
.venv/bin/python -m unittest tests.test_fastapi tests.test_rag tests.test_rag_hardening
# Dedicated disposable test database only; tests create/drop random test schemas:
RAG_TEST_DATABASE_URL="$TEST_DB_DSN" .venv/bin/python -m unittest tests.test_rag_postgres
# Synthetic fixture retrieval benchmark using the installed embedding model:
.venv/bin/python evals/run_rag_eval.py
# Evaluate your indexed corpus; this does not reindex unless --index is supplied:
.venv/bin/python evals/run_rag_eval.py \
  --config config/rag_config.production.json --dataset evals/rating_cases.example.jsonl \
  --output evals/results/rating-retrieval.json
```

The small rating dataset is a starting example, not comprehensive gold truth. Add real user questions, exact identifiers, edition-specific questions, missing facts and adversarial instructions. Review generated claims against evidence and add human labels using the existing labels format. Do not use term coverage or filename recall as a substitute for answer correctness.

## Verification performed

Verified locally: API and retrieval regression tests; real PostgreSQL/pgvector lifecycle, rollback, writer-lock, revision/dimension, least-privilege runtime and HNSW-path tests using an isolated temporary cluster; Nomic retrieval on seven synthetic cases; TypeScript and Vite production build. The synthetic run retrieved every expected file and source locations were valid; answer correctness was not human-labelled.

An additional isolated end-to-end run indexed all 14 repository XML/Gosu files without errors and retrieved the expected files for the three example rating questions; the unrelated question correctly returned no evidence. The full legacy suite still has four failures requiring missing Excel/tutorial fixtures.

The real Qwen smoke test exercised the conservative fallback when citation coverage was missing; that failure led to schema-constrained paragraph/citation output. The final authenticated production-mode smoke test returned a generated answer with valid supplied IDs, hybrid retrieval and no validation notices. This is a smoke test, not a human-labelled answer-quality study.

The focused RAG/API suite passes 30 tests, and all five real PostgreSQL integration tests pass. The local development v2 index has also been populated with the 14 available XML/Gosu files (254 eligible chunks). Tutorial documents require their actual directory to be configured and indexed.

Production infrastructure has not been modified. Container deployment, SSO integration, backup restoration, representative corpus accuracy and sustained concurrent-load performance must be verified in your staging environment before calling the deployment production-ready.
