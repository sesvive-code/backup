"""Local HTTP API for the Angular rating workspace."""

import json
import logging
import os
from hashlib import sha256
from hmac import compare_digest
from queue import Empty
from typing import Literal
from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints
from starlette.middleware.trustedhost import TrustedHostMiddleware
from typing_extensions import Annotated

from agent import FAILURE_PREFIX, MAX_ROUNDS
from db import active_index_workers, connect, read_index_status
from ratebook_service import analyze_export, compare_exports
from workspace_db import (
    browse_chunks, browse_files, decide_migration, list_chats, load_turns, migration_plan,
    save_feedback, stage_migration,
)
from workspace_jobs import answer_question, check_connections, reindex, submit

LOG = logging.getLogger(__name__)
Folder = Literal["ratebooks", "rating_docs", "pc_code"]
api = FastAPI(title="Rating workspace")
api.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


@api.middleware("http")
async def restrict_browser_writes(request: Request, call_next):
    if request.method == "POST" and request.headers.get("origin") not in (
        None, "http://localhost:4200", "http://127.0.0.1:4200",
    ):
        return JSONResponse(status_code=403, content={"detail": "Unrecognized browser origin."})
    return await call_next(request)


@api.exception_handler(psycopg.Error)
async def database_error(request, exc):
    LOG.info("Database operation failed at %s.", request.url.path)
    return JSONResponse(status_code=503, content={"detail": "PostgreSQL is unavailable. Check your database settings."})


class Question(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    model: str = Field(min_length=1, max_length=200, pattern=r"^[a-zA-Z0-9_.:-]+$")
    folder: Folder | None = None
    top_k: int = Field(default=5, ge=1, le=20)
    max_rounds: int = Field(default=MAX_ROUNDS, ge=1, le=MAX_ROUNDS)
    mode: Literal["STRICT", "GENERAL"] = "STRICT"


class Feedback(BaseModel):
    vote: Literal[-1, 1]


class IndexRequest(BaseModel):
    folder: Folder | None = None


class ComparisonRequest(BaseModel):
    before: str = Field(max_length=1024)
    after: str = Field(max_length=1024)


class MigrationDecision(BaseModel):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    decision: Literal["approved", "rejected"]


def ratebook(path):
    try:
        return analyze_export(path)
    except OSError:
        raise HTTPException(404, "Ratebook export could not be opened.") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@api.get("/api/ratebooks/analysis")
def ratebook_analysis(path: str = Query(max_length=1024)):
    return ratebook(path)


@api.post("/api/ratebooks/compare")
def ratebook_comparison(request: ComparisonRequest):
    return compare_exports(ratebook(request.before), ratebook(request.after))


@api.post("/api/ratebooks/migration-plans", status_code=201)
def create_migration_plan(request: ComparisonRequest):
    artifact = {"kind": "ratebook-comparison-dry-run", "comparison": ratebook_comparison(request)}
    digest = sha256(json.dumps(artifact, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    plan_id = uuid4()
    stage_migration(plan_id, artifact, digest)
    return {"id": plan_id, "digest": digest, "artifact": artifact, "decision": None}


@api.post("/api/ratebooks/migration-plans/{plan_id}/decision")
def review_migration_plan(plan_id: UUID, request: MigrationDecision, authorization: str = Header(default="")):
    token = authorization.removeprefix("Bearer ")
    supplied = sha256(token.encode()).hexdigest()
    configured = json.loads(os.getenv("RATEBOOK_REVIEWER_DIGESTS") or "{}")
    reviewer = next((name for name, digest in configured.items() if compare_digest(supplied, digest)), None)
    if not authorization.startswith("Bearer ") or not token or not reviewer:
        raise HTTPException(403, "Reviewer credentials required.")
    result = decide_migration(plan_id, request.digest, request.decision, reviewer)
    if result is None:
        raise HTTPException(409, "The plan was changed, already reviewed, or could not be found.")
    return result


@api.get("/api/ratebooks/migration-plans/{plan_id}/export")
def export_migration_plan(plan_id: UUID):
    plan = migration_plan(plan_id)
    if not plan:
        raise HTTPException(404, "Migration plan was not found.")
    if plan["decision"] != "approved":
        raise HTTPException(409, "Approval is required before export.")
    return plan


def setting(name, default, maximum):
    try:
        return min(max(1, int(os.getenv(name, default))), maximum)
    except ValueError:
        return default


def job_stream(job):
    def events():
        future, queue = job["future"], job["events"]
        while True:
            try:
                kind, value = queue.get(timeout=0.25)
            except Empty:
                if future.done() and queue.empty():
                    break
                continue
            yield json.dumps({"type": kind, "value": value}) + "\n"
        try:
            result = future.result()
        except Exception:
            LOG.exception("Workspace job failed.")
            yield json.dumps({"type": "error", "value": "The operation could not finish. Check the backend log."}) + "\n"
        else:
            yield json.dumps({"type": "result", "value": result}) + "\n"

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@api.get("/api/health")
def health():
    return {
        **check_connections(None),
        "default_model": os.getenv("OLLAMA_CHAT_MODEL", "qwen3:8b"),
        "top_k": setting("APP_TOP_K", 5, 20),
        "max_rounds": setting("APP_MAX_TOOL_ROUNDS", MAX_ROUNDS, MAX_ROUNDS),
        "round_limit": MAX_ROUNDS,
    }


@api.get("/api/documents")
def documents(folder: Folder | None = None):
    return [{"path": path, "chunks": count} for path, count in browse_files(folder)]


@api.get("/api/index/status")
def index_status():
    with connect() as conn:
        workers = active_index_workers(conn)
        status = read_index_status(conn, workers)
        runs = []
        if status["healthy"] and conn.execute(
            """SELECT CASE WHEN to_regclass('index_worker_status') IS NULL THEN false
                 ELSE has_table_privilege('index_worker_status', 'SELECT') END"""
        ).fetchone()[0]:
            runs = conn.execute("SELECT folder, state, failures FROM index_worker_status ORDER BY folder").fetchall()
    failed = [(folder, files) for folder, state, files in runs
              if state == "failed" or state == "running" and (files or not workers.get(folder))]
    return {**status, "workers": workers, "last_run_failed": bool(failed),
            "failed_files": [file for _, files in failed for file in files]}


@api.get("/api/documents/chunks")
def document_chunks(path: str, page: int = Query(1, ge=1, le=100_000_000)):
    rows = browse_chunks(path, (page - 1) * 20)
    return {
        "chunks": [
            {"id": str(id_), "file": file, "path": path, "location": location, "content": content}
            for id_, file, path, location, content in rows[:20]
        ],
        "has_next": len(rows) > 20,
    }


@api.get("/api/chats")
def chats():
    return list_chats()


@api.get("/api/chats/{chat_id}")
def chat(chat_id: UUID):
    return load_turns(str(chat_id))


@api.post("/api/chats/{chat_id}/turns")
def send_question(chat_id: UUID, request: Question):
    if "cloud" in request.model.lower():
        raise HTTPException(status_code=422, detail="Choose a local Ollama model.")
    try:
        history = [
            item for item in load_turns(str(chat_id))
            if not item["result"].get("failed") and FAILURE_PREFIX not in item["result"]["answer"]
            and item["result"].get("status") in (None, "GROUNDED", "PARTIAL")
        ][-20:]
    except psycopg.Error:
        history = []
    turn = {"id": str(uuid4()), "question": request.question, "model": request.model, "mode": request.mode}
    options = request.model_dump(include={"folder", "top_k", "max_rounds"})
    return job_stream(submit(answer_question, str(chat_id), turn, history, options))


@api.post("/api/turns/{turn_id}/feedback", status_code=204)
def feedback(turn_id: UUID, request: Feedback):
    save_feedback(str(turn_id), request.vote)


@api.post("/api/index")
def index(request: IndexRequest | None = None):
    return job_stream(submit(reindex, request.folder if request else None))
