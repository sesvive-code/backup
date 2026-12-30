"""
Index ONLY 'ratebooks' and 'rating_docs' into PostgreSQL (pgvector) and search
them with hybrid (vector + keyword) retrieval.

Prerequisites
  1. PostgreSQL running, database 'rag_data' created, pgvector installed on the server.
  2. Ollama running with an embedding model:   ollama pull nomic-embed-text
  3. pip install -r requirements-index.txt

Usage
    python rag_index_pg.py index
    python rag_index_pg.py query "your question"
    python rag_index_pg.py query "your question" --folder ratebooks -k 8

Connection settings can be overridden with environment variables:
    PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD, RAG_DATA_DIR,
    OLLAMA_URL, OLLAMA_EMBED_MODEL
"""
import argparse
import hashlib
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import psycopg
from pgvector.psycopg import register_vector
from psycopg import sql
from psycopg.types.json import Jsonb

from db import CHUNK_TABLES, DATA_DIR, DOCUMENT_FOLDERS, EMBED_DIM, FOLDERS, INDEX_LOCK_ID, INDEX_WORKER_LOCKS, PC_CODE_DIR, connect
from search import embed, hybrid_search

CHUNK_WORDS = 400
OVERLAP_WORDS = 50
ROWS_PER_CHUNK = 20
TEXT_EXT = {".txt", ".md", ".json", ".xml", ".html", ".htm"}
# ------------------------------------------


# ---------- readers: each yields (location, text, is_table) ----------
def read_pdf(path):
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    for i, page in enumerate(reader.pages, start=1):
        yield f"page {i}", page.extract_text() or "", False


def read_docx(path):
    import docx
    d = docx.Document(str(path))
    yield "body", "\n".join(p.text for p in d.paragraphs if p.text.strip()), False
    for n, table in enumerate(d.tables, start=1):
        rows = [" | ".join(c.text.strip() for c in r.cells) for r in table.rows]
        yield f"table {n}", "\n".join(rows), True


def df_to_units(df, label):
    cols = [str(c) for c in df.columns]
    for start in range(0, len(df), ROWS_PER_CHUNK):
        part = df.iloc[start:start + ROWS_PER_CHUNK]
        lines = []
        for _, row in part.iterrows():
            cells = [f"{c}: {v}" for c, v in zip(cols, row)
                     if pd.notna(v) and str(v).strip()]
            if cells:
                lines.append(" | ".join(cells))
        if lines:
            yield f"{label} rows {start + 1}-{start + len(part)}", "\n".join(lines), True


def read_excel(path):
    # NOTE: assumes the first row of each sheet is the header row.
    for name, df in pd.read_excel(path, sheet_name=None, dtype=str).items():
        yield from df_to_units(df, f"sheet '{name}'")


def read_csv(path):
    yield from df_to_units(pd.read_csv(path, dtype=str, encoding_errors="replace"), "csv")


def read_text(path):
    yield "text", path.read_text(encoding="utf-8", errors="replace"), False


GOSU_SUFFIXES = frozenset({".gs", ".gsx", ".gsp", ".gst"})


def read_gosu(path):
    lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    for start in range(0, len(lines), 65):
        end = min(start + 80, len(lines))
        yield f"lines {start + 1}-{end}", "\n".join(lines[start:end]), True
        if end == len(lines):
            break


READERS = {
    ".pdf": read_pdf, ".docx": read_docx,
    ".xlsx": read_excel, ".xlsm": read_excel, ".xls": read_excel,  # .xls needs xlrd
    ".csv": read_csv,
}
for _ext in TEXT_EXT:
    READERS[_ext] = read_text


# ---------- chunking ----------
def chunk_text(text):
    words = text.split()
    if not words:
        return []
    if len(words) <= CHUNK_WORDS:
        return [" ".join(words)]
    chunks, step = [], CHUNK_WORDS - OVERLAP_WORDS
    for start in range(0, len(words), step):
        chunks.append(" ".join(words[start:start + CHUNK_WORDS]))
        if start + CHUNK_WORDS >= len(words):
            break
    return chunks


def init_schema(conn):
    statements = [
        f"""CREATE TABLE IF NOT EXISTS chunks (
            id        BIGSERIAL PRIMARY KEY,
            chunk_key TEXT UNIQUE NOT NULL,
            folder    TEXT,
            file_name TEXT,
            path      TEXT,
            file_type TEXT,
            location  TEXT,
            content   TEXT NOT NULL,
            embedding vector({EMBED_DIM}),
            tsv       tsvector GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED
        )""",
    ]
    for statement in statements:
        conn.execute(statement)

    conn.execute("ALTER TABLE chunks ADD COLUMN IF NOT EXISTS path TEXT, ADD COLUMN IF NOT EXISTS file_type TEXT")
    statements = [
        "CREATE INDEX IF NOT EXISTS chunks_emb_idx ON chunks USING hnsw (embedding vector_cosine_ops)",
        "CREATE INDEX IF NOT EXISTS chunks_tsv_idx ON chunks USING gin (tsv)",
        "CREATE INDEX IF NOT EXISTS chunks_folder_idx ON chunks (folder)",
        "CREATE INDEX IF NOT EXISTS chunks_path_idx ON chunks (path)",
        """CREATE TABLE IF NOT EXISTS indexed_files (
            path  TEXT PRIMARY KEY,
            mtime DOUBLE PRECISION,
            size  BIGINT
        )""",
    ]
    for s in statements:
        conn.execute(s)
    conn.execute("ALTER TABLE indexed_files ADD COLUMN IF NOT EXISTS indexed_at timestamptz")
    conn.execute("""CREATE TABLE IF NOT EXISTS index_worker_status (
        folder text PRIMARY KEY, state text NOT NULL,
        failures jsonb NOT NULL DEFAULT '[]'::jsonb
    )""")


# ---------- indexing ----------
def migrate_chunk_storage(conn):
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (624075302,))
        if conn.execute("SELECT to_regclass('rag_chunks') IS NOT NULL").fetchone()[0]:
            return
        if conn.execute(
            """SELECT EXISTS (SELECT 1 FROM chunks
               WHERE folder = ANY(%s) AND (path IS NULL OR path = ''))""", (list(DOCUMENT_FOLDERS),)
        ).fetchone()[0]:
            raise ValueError("Existing chunks lack source paths. Restore their indexed relative paths before migrating.")
        columns = sql.SQL("id, chunk_key, folder, file_name, path, file_type, location, content, embedding")
        if conn.execute(
            "SELECT 1 FROM pg_attribute WHERE attrelid = 'chunks'::regclass AND attname = 'metadata' AND NOT attisdropped"
        ).fetchone():
            columns += sql.SQL(", metadata")
        for folder in DOCUMENT_FOLDERS:
            name = CHUNK_TABLES[folder]
            table = sql.Identifier(name)
            conn.execute(sql.SQL("CREATE TABLE {} (LIKE chunks INCLUDING ALL)").format(table))
            conn.execute(sql.SQL("""ALTER TABLE {} DROP COLUMN tsv,
                ADD COLUMN tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED""").format(table))
            conn.execute(sql.SQL("CREATE INDEX ON {} USING gin (tsv)").format(table))
            conn.execute(sql.SQL("ALTER TABLE {} ADD CHECK (folder IS NOT NULL AND folder = {})").format(
                table, sql.Literal(folder),
            ))
            conn.execute(sql.SQL("INSERT INTO {} ({}) SELECT {} FROM chunks WHERE folder = %s").format(
                table, columns, columns,
            ), (folder,))
        conn.execute(
            """CREATE VIEW rag_chunks AS
               SELECT * FROM rating_doc_chunks UNION ALL SELECT * FROM ratebook_chunks"""
        )


def prepare_storage(conn):
    with conn.transaction():
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        init_schema(conn)
        migrate_chunk_storage(conn)
        if not conn.execute("SELECT to_regclass('pc_code_chunks') IS NOT NULL").fetchone()[0]:
            conn.execute("CREATE TABLE pc_code_chunks (LIKE rating_doc_chunks INCLUDING ALL)")
            conn.execute("ALTER TABLE pc_code_chunks ADD CHECK (folder IS NOT NULL AND folder = 'pc_code')")
            conn.execute("""CREATE OR REPLACE VIEW rag_chunks AS SELECT * FROM rating_doc_chunks
                         UNION ALL SELECT * FROM ratebook_chunks UNION ALL SELECT * FROM pc_code_chunks""")


def build_rows(path, rel, folder, reader):
    rows = []
    for location, text, is_table in reader(path):
        pieces = [text.strip()] if is_table else chunk_text(text)
        for i, piece in enumerate(pieces):
            if piece:
                rows.append({
                    "key": hashlib.sha1(f"{rel}|{location}|{i}".encode()).hexdigest(),
                    "folder": folder, "file": path.name, "path": rel,
                    "type": path.suffix.lower().lstrip("."), "location": location,
                    "content": f"[{rel} - {location}]\n{piece}",
                })
    return rows


def source_root(folder):
    return PC_CODE_DIR if folder == "pc_code" else DATA_DIR / folder


def index(conn, folders=DOCUMENT_FOLDERS):
    seen, skipped, failed = set(), [], []
    indexed = unchanged = 0
    all_folders_found = True

    for folder in folders:
        print(f"Scanning {folder}…")
        table = sql.Identifier(CHUNK_TABLES[folder])
        root = source_root(folder)
        scan_root = root / "modules" / "configuration" / "gsrc" if folder == "pc_code" else root
        if not scan_root.is_dir():
            print(f"!! folder not found: {root}")
            all_folders_found = False
            continue
        for path in sorted(scan_root.rglob("*")):
            if not path.is_file() or path.name.startswith("~$") or (
                folder == "pc_code" and not path.resolve().is_relative_to(scan_root.resolve())
            ):
                continue
            suffix = path.suffix.lower()
            reader = (read_gosu if suffix in GOSU_SUFFIXES else None) if folder == "pc_code" else READERS.get(suffix)
            if reader is None:
                skipped.append(path.name)
                continue
            rel = f"{folder}/{path.relative_to(root).as_posix()}"
            seen.add(rel)
            st = path.stat()
            row = conn.execute("SELECT mtime, size FROM indexed_files WHERE path=%s", (rel,)).fetchone()
            if row and row[0] == st.st_mtime and row[1] == st.st_size:
                unchanged += 1
                continue
            try:
                rows = build_rows(path, rel, folder, reader)
                vectors = embed([r["content"] for r in rows]) if rows else []
                with conn.transaction():
                    conn.execute(sql.SQL("DELETE FROM {} WHERE path=%s").format(table), (rel,))
                    with conn.cursor() as cur:
                        cur.executemany(
                            sql.SQL("""INSERT INTO {}
                               (chunk_key, folder, file_name, path, file_type, location, content, embedding)
                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""").format(table),
                            [(r["key"], r["folder"], r["file"], r["path"], r["type"],
                              r["location"], r["content"], np.array(v, dtype=np.float32))
                             for r, v in zip(rows, vectors)])
                    conn.execute(
                        """INSERT INTO indexed_files (path, mtime, size, indexed_at) VALUES (%s,%s,%s,now())
                           ON CONFLICT (path) DO UPDATE SET mtime=EXCLUDED.mtime, size=EXCLUDED.size,
                           indexed_at=EXCLUDED.indexed_at""",
                        (rel, st.st_mtime, st.st_size))
                indexed += 1
                print(f"ok   {rel}  ({len(rows)} chunks)")
            except Exception as e:  # keep going if one file is bad
                failed.append((rel, str(e)))
                print(f"FAIL {rel}: {e}")

    removed = 0
    if all_folders_found:  # remove chunks of files that no longer exist
        for (p,) in conn.execute("SELECT path FROM indexed_files").fetchall():
            folder = p.split("/", 1)[0]
            if p not in seen and folder in folders:
                name = CHUNK_TABLES[folder]
                with conn.transaction():
                    conn.execute(sql.SQL("DELETE FROM {} WHERE path=%s").format(sql.Identifier(name)), (p,))
                    conn.execute("DELETE FROM indexed_files WHERE path=%s", (p,))
                removed += 1

    total = conn.execute("SELECT count(*) FROM rag_chunks").fetchone()[0]
    print(f"\nDone. New/updated: {indexed}, unchanged: {unchanged}, removed: {removed}, "
          f"failed: {len(failed)}. Total chunks in DB: {total}")
    if skipped:
        print(f"Skipped {len(skipped)} unsupported files, types: {sorted({Path(s).suffix.lower() for s in skipped})}")
    return [path for path, _ in failed] + [folder for folder in folders if not (
        source_root(folder) / "modules/configuration/gsrc" if folder == "pc_code" else source_root(folder)
    ).is_dir()]


def run_index_worker(folder):
    with connect(read_only=False) as conn:
        if not conn.execute("SELECT pg_try_advisory_lock(%s)", (INDEX_WORKER_LOCKS[folder],)).fetchone()[0]:
            raise ValueError(f"An indexing worker for {folder} is already running.")
        conn.execute("""INSERT INTO index_worker_status (folder, state) VALUES (%s, 'running')
            ON CONFLICT (folder) DO UPDATE SET state = 'running'""", (folder,))
        failures = []
        state = "failed"
        try:
            register_vector(conn)
            failures = index(conn, (folder,))
            state = "failed" if failures else "finished"
        finally:
            conn.execute("UPDATE index_worker_status SET state = %s, failures = %s WHERE folder = %s",
                         (state, Jsonb(failures), folder))


def run_index_workers():
    with ThreadPoolExecutor(max_workers=len(DOCUMENT_FOLDERS)) as workers:
        tasks = [workers.submit(run_index_worker, folder) for folder in DOCUMENT_FOLDERS]
        for task in tasks:
            task.result()


def query(question, folder=None, k=5):
    result = hybrid_search(question, folder, k)
    if "error" in result:
        print(result["message"])
    for row in result.get("results", []):
        print("=" * 80)
        print(f"{row['path']}  |  {row['location']}  |  score {row['score']:.4f}  |  via {'+'.join(row['sources'])}")
        print(row["content"][:800])



if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    index_parser = sub.add_parser("index")
    index_parser.add_argument("--folder", choices=FOLDERS, help="Update only the selected document folder.")
    sub.add_parser("migrate-storage", help="Create separate chunk tables and copy the existing index.")
    q = sub.add_parser("query")
    q.add_argument("question")
    q.add_argument("--folder", choices=FOLDERS)
    q.add_argument("-k", type=int, default=5)
    args = ap.parse_args()

    try:
        if args.cmd in ("index", "migrate-storage"):
            with connect(read_only=False) as conn:
                conn.execute("SELECT pg_advisory_lock(%s)", (INDEX_LOCK_ID,))
                prepare_storage(conn)
            if args.cmd == "migrate-storage":
                print("Chunk storage is ready: rating_doc_chunks and ratebook_chunks.")
            elif args.folder:
                run_index_worker(args.folder)
            else:
                run_index_workers()
        else:
            query(args.question, args.folder, args.k)
    except ValueError as exc:
        ap.exit(1, f"{exc}\n")
    except psycopg.OperationalError:
        ap.exit(1, "Could not connect to PostgreSQL. Check the connection settings and password in .env.\n")
    except psycopg.errors.InsufficientPrivilege:
        ap.exit(1, "The PostgreSQL role needs permission to create and update the index. Check RAG_INDEX_DATABASE_URL.\n")
