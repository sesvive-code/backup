import math
import logging
import re
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile

import httpx
from docx import Document
from pgvector import Vector
from pgvector.psycopg import register_vector
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from pptx import Presentation
from psycopg.types.json import Jsonb

from .config import BATCH, DIMENSION, EMBED_MODEL, OLLAMA, SOURCES, THRESHOLD, TOP_K
from .domain import source_path
from .store import db

PROFILE = f"{EMBED_MODEL}:{DIMENSION}:v1"
CODE = {".gs", ".gsx", ".gsp", ".gst"}
DOCS = {".pdf", ".docx", ".pptx", ".txt", ".md"}
LIMIT = 64 * 1024 * 1024
LOCKS = {"ratebooks": 624075402, "rating_docs": 624075403, "pc_code": 624075404}
COMMON_WORDS = {"the", "and", "for", "from", "what", "who", "which", "does", "how", "when", "where",
                "are", "was", "were", "this", "that", "with", "have", "you", "explain"}
LOG = logging.getLogger(__name__)


def suffixes(folder):
    return CODE if folder == "pc_code" else {".xml"} if folder == "ratebooks" else DOCS


def catalog(folder):
    root = SOURCES[folder].resolve()
    if not root.is_dir():
        raise FileNotFoundError("Source directory is unavailable.")
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*")
                  if path.suffix.lower() in suffixes(folder) and path.is_file()
                  and path.resolve().is_relative_to(root))


def read_units(path):
    kind = path.suffix.lower()
    if kind == ".pdf":
        for index, page in enumerate(PdfReader(path).pages, 1):
            yield f"page {index}", page.extract_text() or ""
    elif kind == ".docx":
        document = Document(path)
        for index, paragraph in enumerate(document.paragraphs, 1):
            yield f"paragraph {index}", paragraph.text
        for index, table in enumerate(document.tables, 1):
            yield f"table {index}", "\n".join(" | ".join(cell.text for cell in row.cells) for row in table.rows)
    elif kind == ".pptx":
        for index, slide in enumerate(Presentation(path).slides, 1):
            yield f"slide {index}", "\n".join(shape.text for shape in slide.shapes if shape.has_text_frame)
    else:
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        for start in range(0, len(lines), 60):
            end = min(start + 75, len(lines))
            yield f"lines {start + 1}-{end}", "\n".join(lines[start:end])
            if end == len(lines):
                break


def chunks(path):
    for location, body in read_units(path):
        for start in range(0, len(body), 4000):
            paragraph = body[start:start + 4500].strip()
            if paragraph:
                yield f"{location}, excerpt {start // 4000 + 1}", paragraph
            if start + 4500 >= len(body):
                break


def embed(client, values):
    vectors = []
    for start in range(0, len(values), BATCH):
        batch = values[start:start + BATCH]
        response = client.post(OLLAMA + "/api/embed", json={"model": EMBED_MODEL, "input": batch})
        response.raise_for_status()
        data = response.json()["embeddings"]
        if len(data) != len(batch) or any(len(v) != DIMENSION or not all(math.isfinite(x) for x in v) for v in data):
            raise ValueError("Embedding model returned an unexpected dimension or invalid values.")
        vectors.extend(data)
    return vectors


def index_folder(job_id, folder):
    with db() as conn:
        conn.autocommit = True
        if not conn.execute("SELECT pg_try_advisory_lock(%s) AS locked", (LOCKS[folder],)).fetchone()["locked"]:
            return False
        conn.execute("""UPDATE ratebook_platform.jobs SET state='interrupted', finished_at=now()
                        WHERE folder=%s AND state='running' AND id<>%s""", (folder, job_id))
        conn.execute("UPDATE ratebook_platform.jobs SET state='running' WHERE id=%s", (job_id,))
        failed, completed = [], 0
        state = "failed"
        try:
            register_vector(conn)
            with httpx.Client(timeout=httpx.Timeout(300, connect=5), trust_env=False) as client:
                for name in catalog(folder):
                    try:
                        path = source_path(folder, name, suffixes(folder))
                        if path.stat().st_size > LIMIT:
                            raise ValueError("Source is larger than the indexing limit.")
                        before = sha256(path.read_bytes()).hexdigest()
                        existing = conn.execute("""SELECT digest FROM ratebook_platform.files
                            WHERE (folder,path,profile)=(%s,%s,%s)""", (folder, name, PROFILE)).fetchone()
                        if not existing or existing["digest"] != before:
                            entries = list(chunks(path))
                            vectors = embed(client, [f"{name}\n{body}" for _, body in entries])
                            if sha256(path.read_bytes()).hexdigest() != before:
                                raise ValueError("Source changed during indexing.")
                            with conn.transaction():
                                conn.execute("""INSERT INTO ratebook_platform.files(folder,path,profile,digest)
                                    VALUES (%s,%s,%s,%s) ON CONFLICT(folder,path,profile) DO UPDATE
                                    SET digest=excluded.digest, version_time=now()""", (folder, name, PROFILE, before))
                                conn.execute("""DELETE FROM ratebook_platform.chunks
                                    WHERE (folder,path,profile)=(%s,%s,%s)""", (folder, name, PROFILE))
                                with conn.cursor() as cursor:
                                    cursor.executemany("""INSERT INTO ratebook_platform.chunks
                                      (folder,path,profile,location,body,embedding) VALUES (%s,%s,%s,%s,%s,%s)""",
                                      [(folder,name,PROFILE,location,body,Vector(vector))
                                       for (location,body),vector in zip(entries,vectors,strict=True)])
                        completed += 1
                    except (OSError, ValueError, KeyError, BadZipFile, PdfReadError, httpx.HTTPError):
                        LOG.warning("Could not index %s/%s", folder, name, exc_info=True)
                        failed.append(name)
                    conn.execute("UPDATE ratebook_platform.jobs SET completed=%s, failed=%s WHERE id=%s",
                                 (completed, Jsonb(failed), job_id))
            state = "partial" if failed else "finished"
        finally:
            conn.execute("UPDATE ratebook_platform.jobs SET state=%s, finished_at=now() WHERE id=%s",
                         (state, job_id))
    return True


def has_index(folder=None):
    with db() as conn:
        return conn.execute("""SELECT EXISTS(SELECT 1 FROM ratebook_platform.chunks
            WHERE profile=%s AND (%s::text IS NULL OR folder=%s)) AS present""",
            (PROFILE, folder, folder)).fetchone()["present"]


def retrieve(question, folder=None):
    if not has_index(folder):
        return None
    with db() as conn:
        scope = (PROFILE, folder, folder)
        register_vector(conn)
        with httpx.Client(timeout=60, trust_env=False) as client:
            vector, = embed(client, [question])
        matches = conn.execute("""SELECT folder,path,location,body,1-(embedding <=> %s) AS similarity
            FROM ratebook_platform.chunks WHERE profile=%s AND (%s::text IS NULL OR folder=%s)
            ORDER BY embedding <=> %s LIMIT 30""", (Vector(vector), *scope, Vector(vector))).fetchall()
        words = [word for word in dict.fromkeys(re.findall(r"[A-Za-z0-9_]{3,}", question.lower()))
                 if word not in COMMON_WORDS][:32]
        lexical = conn.execute("""SELECT folder,path,location,body FROM ratebook_platform.chunks
            WHERE profile=%s AND (%s::text IS NULL OR folder=%s) AND terms @@ to_tsquery('simple',%s)
            ORDER BY ts_rank_cd(terms,to_tsquery('simple',%s)) DESC, path,location LIMIT 30""",
            (*scope, " | ".join(words), " | ".join(words))).fetchall() if words else []
    eligible = {(r["folder"], r["path"], r["location"]) for r in lexical}
    eligible.update((r["folder"], r["path"], r["location"]) for r in matches
                    if r["similarity"] is not None and r["similarity"] >= THRESHOLD)
    scores, records = defaultdict(float), {}
    for rows in (matches, lexical):
        for rank, row in enumerate(rows, 1):
            key = (row["folder"], row["path"], row["location"])
            if key in eligible:
                records[key] = {field: row[field] for field in ("folder", "path", "location", "body")}
                scores[key] += 1 / (60 + rank)
    return [records[key] for key in sorted(scores, key=lambda key: (-scores[key], key))[:TOP_K]]
