# Upload and ask across categories

Open **Upload knowledge** in the sidebar, choose a category, select or drop one or more files, and click **Upload & index**. Accepted files continue processing if you leave the page. The uploaded-source list shows queued, indexing, indexed, or needs-attention status. Failed files can be retried explicitly. Identical content in the same category reuses its existing record; existing source files are never overwritten.

Choose **Assistant → All knowledge & actions** for a request combining knowledge retrieval and connected tools. Use **Document search → All categories** for a source-focused answer across ratebooks, rating documents, code and general knowledge, or choose an individual knowledge scope to restrict retrieval. The selected ratebook and dataset do not restrict these modes. Answers include source citations, and generation failures show retrieved evidence or insufficient-evidence status. The AI insights page remains restricted to its selected ratebook.

## Categories and storage

- Ratebooks → configured `ratebooks` root, default `data/ratebooks/`.
- Ratebook documents → configured `rating_docs` root, default `data/rating_docs/`.
- Rating code → configured `rating_code` root, default `data/rating/`.
- General knowledge → configured `general` root, default `data/knowledge/`.

Files receive a unique prefix while retaining the original filename in the upload list. XML uploaded to Ratebooks must be a valid supported ratebook export; it appears in the local catalog after refresh. PDFs and other supporting documents in this category are searchable but are not parsed ratebook entries. A duplicate book code/edition in a different XML file is reported by the existing catalog validation; choose a distinct edition for a new book.

Staging files are in `data/uploads/staging/`. The persistent processing registry is `data/indexes/uploads.sqlite3`. Vectors, chunks and file manifests use the existing configured local or PostgreSQL RAG store. Back up the source roots, upload registry and RAG index/database together. Processing resumes on application startup; a failed embedding request retains the source for manual retry.

## Supported input and limits

The page obtains its exact extension allowlist and size limit from `/api/uploads`. It supports text-based PDFs, DOCX, PPTX, XLSX, XML, text/Markdown, CSV/TSV and supported source-code/configuration extensions. XLSX extraction reads stored values and formulas with sheet/row locations; it does not recalculate formulas. No archives, executables, legacy DOC/XLS, encrypted Office files or OCR/image-only documents are supported. Files are limited to 20 MB (or the lower configured RAG file limit). Office extraction is capped at 100 MB and 3,000 archive entries; extracted chunks are capped at 20,000 per upload. Oversized source lines may need formatting before indexing. Credential filenames and recognizable secret values are rejected.

## Operations

Install `requirements/web.txt` or `requirements/production.txt`; both include `python-multipart`. Indexing runs in a serialized background worker in the API process, under the same store writer lock used by CLI jobs. The queue has a 100-pending-file limit. Source files must reside on storage shared with every serving worker; use one app instance with persistent mounted storage for this internal-team setup. This is not a distributed object-storage upload service.

The upload worker requires write privileges to the selected source roots, staging/registry paths and RAG store. A read-only PostgreSQL runtime role can serve retrieval but cannot index uploads; supply an ingestion-capable role for this deployment, or move the upload worker to a separate ingestion service before using a read-only API role. Never use a database superuser. Persist writable `data/` paths when running the container.

API routes: `GET /api/uploads` (paged inventory/settings), `POST /api/uploads` (multipart `category` and `file`), and `POST /api/uploads/{id}/retry` (JSON `{}`). Existing same-origin, deployment authentication and request-size checks apply. No emails or Teams messages are automatically imported by this feature.
