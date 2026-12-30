import json
import logging
from threading import Event, Thread

from .ai import AgentRequest, agent_execute, raptor_index, vectors
from .config import settings
from .database import engine, one, query, source_access
from .graph import publish_graph
from .ingestion import Cancelled, index_state, ingest, progress

logger = logging.getLogger(__name__)
LOCK = 1397052246


def enqueue(conn, kind, owner, payload):
    encoded = json.dumps(payload)
    query(conn, "SELECT pg_advisory_xact_lock(hashtextextended(:owner, 0))", owner=owner)
    existing = one(conn, """SELECT * FROM ingestion.jobs
        WHERE owner=:owner AND kind=:kind AND status IN ('queued','running') AND NOT cancel
        AND input=CAST(:payload AS jsonb) ORDER BY id LIMIT 1""", owner=owner, kind=kind, payload=encoded)
    if existing:
        return existing
    queued = query(conn, """SELECT count(*) FROM ingestion.jobs
        WHERE owner=:owner AND status IN ('queued','running') AND NOT cancel""", owner=owner).scalar_one()
    if queued >= 10:
        raise ValueError("This role already has ten queued or running jobs")
    return one(conn, """INSERT INTO ingestion.jobs(kind,owner,input) VALUES(:kind,:owner,CAST(:payload AS jsonb))
        RETURNING *""", kind=kind, owner=owner, payload=encoded)


def process(job):
    id_, kind, payload = job["id"], job["kind"], job["input"]
    status, result, error = "completed", None, None
    try:
        progress(id_)
        if kind == "ingestion":
            result = ingest(id_, payload["scopes"], payload["include"])
        elif kind == "agent":
            allowed = set(payload.get("authorized_scopes", []))
            allowed &= set(settings.allowed_scopes(payload.get("actor_role", "reader")))
            context = source_access.set(",".join(sorted(allowed)))
            try:
                result = agent_execute(id_, AgentRequest.model_validate(payload),
                                       lambda done, total=None: progress(id_, done, total))
            finally:
                source_access.reset(context)
        else:
            method = {"semantic": vectors.index, "graph": publish_graph, "raptor": raptor_index}[kind]
            with engine.begin() as conn:
                index_state(conn, kind, "IN_PROGRESS")
            callback = lambda done, total=None: progress(id_, done, total)
            result = method(callback) if kind == "graph" else method(callback, payload.get("file_id"))
        progress(id_)
    except Cancelled:
        status = "cancelled"
    except Exception as exc:
        status, error = "failed", type(exc).__name__
        logger.error("Job %s (%s) failed: %s", id_, kind, error)
    with engine.begin() as conn:
        if status != "completed" and kind != "agent":
            for name in (("structured", "keyword") if kind == "ingestion" else (kind,)):
                index_state(conn, name, "FAILED" if status == "failed" else "PARTIALLY_READY", error or status)
        query(conn, """UPDATE ingestion.jobs SET status=:status,error=:error,
            result=CAST(:result AS jsonb),updated_at=now() WHERE id=:id""",
              status=status, error=error, result=json.dumps(result) if result is not None else None, id=id_)


def worker(stop, interactive):
    lock = LOCK + int(interactive)
    while not stop.is_set():
        try:
            with engine.connect() as leader:
                acquired = query(leader, "SELECT pg_try_advisory_lock(:lock)", lock=lock).scalar_one()
                leader.commit()
                if acquired:
                    try:
                        query(leader, """UPDATE ingestion.jobs SET status='queued'
                            WHERE status='running' AND (kind='agent')=:interactive""", interactive=interactive)
                        leader.commit()
                        while not stop.is_set():
                            job = one(leader, """UPDATE ingestion.jobs SET status='running',updated_at=now()
                                WHERE id=(SELECT id FROM ingestion.jobs WHERE status='queued'
                                  AND (kind='agent')=:interactive ORDER BY id LIMIT 1)
                                RETURNING *""", interactive=interactive)
                            leader.commit()
                            if job:
                                process(job)
                            else:
                                stop.wait(0.5)
                    finally:
                        leader.rollback()
                        query(leader, "SELECT pg_advisory_unlock(:lock)", lock=lock)
                        leader.commit()
        except Exception as exc:
            logger.warning("Job worker unavailable: %s", type(exc).__name__)
        stop.wait(3)


def start_worker():
    stop = Event()
    threads = [
        Thread(target=worker, args=(stop, interactive), daemon=True, name=name)
        for interactive, name in ((False, "sesvive-index-worker"), (True, "sesvive-agent-worker"))
    ]
    for thread in threads:
        thread.start()
    return stop, threads
