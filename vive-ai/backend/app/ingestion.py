from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json

from sqlalchemy import text

from .config import settings
from .database import engine, one, query, rows
from .parsers import chunks, discover, parse, read_source


def save_file(scope, path, contents):
    digest = sha256(contents).hexdigest()
    with engine.begin() as conn:
        file = one(conn, """INSERT INTO ingestion.source_files(scope,path) VALUES(:scope,:path)
            ON CONFLICT(scope,path) DO UPDATE SET updated_at=now() RETURNING *""", scope=scope, path=path)
        cached = one(conn, """SELECT digest FROM ingestion.source_file_versions
            WHERE file_id=:id AND digest=:digest""", id=file["id"], digest=digest)
        if not cached:
            records = list(parse(path, contents, scope))
            query(conn, "INSERT INTO ingestion.source_file_versions VALUES(:id,:digest,now())",
                  id=file["id"], digest=digest)
            inserted = rows(conn, """INSERT INTO knowledge.entities
                (file_id,digest,kind,ref,code,name,parent_ref,ordinal,location,data)
                SELECT :file,:digest,input.kind,input.ref,input.code,input.name,input.parent_ref,input.ordinal,
                    input.location,input.data
                FROM jsonb_to_recordset(CAST(:items AS jsonb)) AS input(
                    kind text,ref text,code text,name text,parent_ref text,ordinal int,location jsonb,data jsonb)
                RETURNING id,kind,ref""", file=file["id"], digest=digest,
                            items=json.dumps([{"kind": r.kind, "ref": r.ref, "code": r.code, "name": r.name,
                                               "parent_ref": r.parent, "ordinal": r.ordinal,
                                               "location": r.location, "data": r.data} for r in records]))
            ids = {(item["kind"], item["ref"]): item["id"] for item in inserted}
            blocks = []
            links = []
            for record in records:
                entity_id = ids[record.kind, record.ref]
                blocks.extend({"id": entity_id, "content": body, "location": json.dumps(loc),
                               "hash": sha256(body.encode()).hexdigest()}
                              for body, loc in chunks(record.content, record.location))
                links.extend({"id": entity_id, "kind": kind, "ref": ref, "rel": relation, "certainty": certainty}
                             for kind, ref, relation, certainty in record.links)
            for start in range(0, len(blocks), 500):
                conn.execute(text("""INSERT INTO knowledge.chunks(entity_id,content,location,fingerprint)
                    VALUES(:id,:content,CAST(:location AS jsonb),:hash)"""), blocks[start:start + 500])
            for start in range(0, len(links), 500):
                conn.execute(text("""INSERT INTO knowledge.references VALUES(:id,:kind,:ref,:rel,:certainty)
                    ON CONFLICT DO NOTHING"""), links[start:start + 500])
        changed = file["digest"] != digest or not file["active"] or file["error"] is not None
        query(conn, """UPDATE ingestion.source_files SET digest=:digest,active=true,error=NULL
            WHERE id=:id""", digest=digest, id=file["id"])
        if changed:
            for name in ("semantic", "graph", "raptor"):
                index_state(conn, name, "STALE", "Structured source version changed")
    return "indexed" if not cached else "unchanged"


def index_state(conn, name, state, detail=None):
    query(conn, """INSERT INTO ingestion.index_status(name,state,detail) VALUES(:name,:state,:detail)
        ON CONFLICT(name) DO UPDATE SET state=excluded.state,detail=excluded.detail,updated_at=now()""",
        name=name, state=state, detail=detail)


class Cancelled(Exception):
    pass


def progress(job, done=None, total=None):
    with engine.begin() as conn:
        result = one(conn, """UPDATE ingestion.jobs SET done=coalesce(:done,done),
            total=coalesce(:total,total),updated_at=now() WHERE id=:id RETURNING cancel""",
            id=job, done=done, total=total)
        if result["cancel"]:
            raise Cancelled()


def ingest(job, scopes, pattern):
    with engine.begin() as conn:
        for name in ("structured", "keyword"):
            index_state(conn, name, "IN_PROGRESS")
    inventory = {scope: list(discover(settings.sources[scope], pattern, settings.max_file_bytes, scope))
                 for scope in scopes}
    previous = {}
    with engine.connect() as conn:
        for item in rows(conn, "SELECT * FROM ingestion.job_items WHERE job_id=:id", id=job):
            previous[item["scope"], item["path"]] = item["status"]
    total = sum(map(len, inventory.values()))
    counts = Counter()
    progress(job, 0, total)
    done = 0
    def process_file(item):
        scope, path = item
        status = previous.get((scope, path))
        if status in {"indexed", "unchanged"}:
            return status
        error = None
        try:
            contents = read_source(settings.sources[scope], path, settings.max_file_bytes)
            status = save_file(scope, path, contents)
        except Exception as exc:
            status, error = "failed", type(exc).__name__
        with engine.begin() as conn:
            if error:
                query(conn, """INSERT INTO ingestion.source_files(scope,path,error)
                    VALUES(:scope,:path,:error) ON CONFLICT(scope,path) DO UPDATE
                    SET error=excluded.error,updated_at=now()""", scope=scope, path=path, error=error)
                for name in ("semantic", "graph", "raptor"):
                    index_state(conn, name, "STALE", "Source could not be republished")
            query(conn, """INSERT INTO ingestion.job_items VALUES(:id,:scope,:path,:status,:error)
                ON CONFLICT(job_id,scope,path) DO UPDATE SET status=excluded.status,error=excluded.error""",
                id=job, scope=scope, path=path, status=status, error=error)
        return status

    with ThreadPoolExecutor(max_workers=settings.ingestion_max_workers) as executor:
        for scope, paths in inventory.items():
            batch_size = settings.ingestion_batch_size
            for start in range(0, len(paths), batch_size):
                progress(job, done)
                batch = [(scope, path) for path in paths[start:start + batch_size]]
                for status in executor.map(process_file, batch):
                    counts[status] += 1
                    done += 1
            progress(job, done)
            if pattern == "*":
                with engine.begin() as conn:
                    removed = query(conn, """UPDATE ingestion.source_files SET active=false,updated_at=now()
                        WHERE scope=:scope AND active AND NOT (path=ANY(:paths))""", scope=scope, paths=paths).rowcount
                    counts["removed"] += removed
                    if removed:
                        for name in ("semantic", "graph", "raptor"):
                            index_state(conn, name, "STALE", "Source removed")
    progress(job, done)
    with engine.begin() as conn:
        errors = query(conn, "SELECT count(*) FROM ingestion.source_files WHERE active AND error IS NOT NULL").scalar()
        for name in ("structured", "keyword"):
            index_state(conn, name, "PARTIALLY_READY" if errors else "READY")
    return dict(counts)
