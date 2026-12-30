# Local retrieval benchmark

This is a one-question smoke benchmark run against three BGE-M3 chunks and one RAPTOR summary from a three-page PolicyCenter document. The question asked what an underwriter reviews during Risk Analysis. Page 3, source chunk 41349, is the reviewed relevance judgment. The retrieval query was the quoted phrase "Risk Analysis," limited to that source file with one top-level hit. Database evaluation result 1 contains the measured runs.

| Strategy | Precision | Recall | Elapsed |
| --- | ---: | ---: | ---: |
| A. Semantic | 1.00 | 1.00 | 4,969 ms |
| Keyword only | 0.00 | 0.00 | Less than 1 ms |
| B. Semantic and keyword | 0.00 | 0.00 | 4,812 ms |
| C. Hybrid and graph, graph unavailable | 0.00 | 0.00 | 4,859 ms |
| D. Hybrid, RAPTOR and graph, graph unavailable | 0.00 | 0.00 | 9,704 ms |
| RAPTOR only, expanded to original chunks | 0.33 | 1.00 | 4,828 ms |

The top keyword hit was chunk 41348. Its mention of Risk Analysis did not contain the reviewed answer. RAPTOR returned one summary spanning all three pages, so its expanded evidence included one relevant chunk out of three.

In a separate agent run, LangGraph retrieved up to three chunks for the full question, passed their evidence to the installed qwen2.5:3b model and returned an answer citing chunk 41349. The run took 60,969 ms and reported that Neo4j graph publication was unavailable. The typed factor lookup workflow separately verified source citations using the deterministic SQL tool.

For the same three embeddings, PostgreSQL returned the same ordered top two neighbors with exact search and the HNSW index. A single `EXPLAIN ANALYZE` run measured 2.289 ms for the exact plan and 0.867 ms for the HNSW index scan. These timings include query execution only and are too small a sample for a performance conclusion.

These observations apply to this document and question. The complete Neo4j-backed variants, corpus-wide recall, answer correctness across multiple requests, index overhead, and resource use still require an evaluation set and service availability.
