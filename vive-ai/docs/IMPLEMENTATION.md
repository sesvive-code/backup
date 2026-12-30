# Implementation and verification status

## Source and environment inspection

- PolicyCenter contains configuration, schema, and script modules. Source inspection sampled Gosu rating engines, PCF, entity and typelist XML, product and coverage patterns, and the territory system table.
- All 106 observed ratebook imports parsed into 106 edition records, 2,171 tables, 21,728 factor rows, 2,747 routines, and 27,103 routine steps. The parser resolves export-local public IDs before publishing a source version.
- The documentation corpus contains 18 PDFs, nine PowerPoint presentations, four Word documents, and one text file. All 32 were indexed. An initial PDF extraction surfaced a null-character incompatibility with PostgreSQL. A targeted retry succeeded after sanitizing extracted text.
- The full PolicyCenter scan completed with 10,877 eligible files. It published or reused 10,868 files and reported nine failures. Seven files declared a DTD, which the XML parser rejects. Two Android Studio SDK templates failed strict XML parsing. Job 6 retains the affected paths.
- PostgreSQL 18.7 accepted the schema migrations. pgvector 0.8.7 is installed. Ollama was reachable and BGE-M3 returned 1,024 dimensions. Neo4j had no listener on port 7687.
- The original directories were read-only. The ignored local environment uses the supplied development database credentials and the installed qwen2.5:3b chat model.

## Delivered components

| Area | Implementation | Verification |
| --- | --- | --- |
| Foundation | FastAPI, Angular 21, PowerShell, Compose, Alembic, pinned npm and Python dependencies | Four applied local migrations, production bundle, OpenAPI import, diagnostics |
| Ingestion | Bounded discovery, content hashing, versioned files, per-file checkpoints, archives, code and document extractors | Real export and document jobs completed, PolicyCenter code job resumed after a backend restart |
| Keyword and structured retrieval | PostgreSQL GIN and full-text search, exact identifiers, exact SQL factor lookup, edition filters | Live retrieval returned original XML locations. Michigan edition 1 reproduced factor 0.6000000 for the selected exact match |
| Semantic retrieval | BGE-M3, content and model cache, cosine retrieval and HNSW through pgvector | Three scoped embeddings published and retrieved |
| Graph and impact | Version-aware dependency links, bounded forward and reverse walks, cycle detection, Neo4j publication adapter, Cytoscape viewer | PostgreSQL graph walks and cycle tests passed. Neo4j publication needs a running service |
| RAPTOR | Per-source or archive-member version partitioning, UMAP and mixture clustering, Ollama summaries, pgvector, source lineage | One real summary produced and traced back to three original pages |
| Hybrid and agent | Reciprocal rank fusion, LangGraph, typed exact lookup, evidence filters, citation validation, durable jobs and SSE | Live deterministic and Ollama-backed runs completed. One reviewed benchmark is recorded separately |
| Comparison, validation, and migration | Edition diff, exported operation flow, validation reports, draft, dry-run, independent approval and verified local snapshot | Live comparison, fingerprint gate, approval separation, artifact hash and idempotent retry tested |
| Frontend | Eighteen routed views, real API integration, graph and dashboard charts, index and job controls | Angular TestBed and Edge Playwright, plus production bundle |

## Files by area

- Backend API and runtime live in `backend/app`. Source extraction and jobs use `parsers.py`, `ingestion.py`, and `jobs.py`. Business and retrieval services use `business.py`, `ai.py`, and `graph.py`.
- Postgres migrations are in `backend/migrations`. The Angular workspace, API client, navigation, styles, and tests are in `frontend`.
- Windows entry points are in `scripts`. Optional container infrastructure is in `docker-compose.yml` and `infrastructure`.
- Backend and integration tests are in `backend/tests`. [Benchmark results](BENCHMARK.md)

## Open verification and scope

The semantic and RAPTOR smoke checks used one selected document. Production-scale embedding and RAPTOR coverage, full Neo4j-backed retrieval, real Guidewire synchronization, enterprise SSO and identity lifecycle, and broad multi-question evaluation remain open. The Windows sample runs used a local snapshot adapter and role-scoped bearer tokens. The adapter can be replaced when an authorized target and its import contract are supplied.
