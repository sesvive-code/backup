import hashlib
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Literal
from uuid import UUID, uuid4

import httpx
import psycopg
from defusedxml.common import DefusedXmlException
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from starlette.middleware.trustedhost import TrustedHostMiddleware
from xml.etree.ElementTree import ParseError

from .config import EMBED_MODEL
from .domain import parse_ratebook
from .retrieval import PROFILE, catalog, index_folder
from .store import db, migrate
from .workflows import answer_workflow, comparison_workflow

Folder = Literal["ratebooks", "rating_docs", "pc_code"]
LOG = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    migrate()
    yield


app = FastAPI(title="Ratebook platform", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=os.getenv(
    "PLATFORM_ALLOWED_HOSTS", "localhost,127.0.0.1").split(","))


@app.middleware("http")
async def restrict_browser_writes(request: Request, call_next):
    allowed = os.getenv("PLATFORM_ALLOWED_ORIGINS", "http://localhost:4200,http://127.0.0.1:4200").split(",")
    if request.method == "POST" and request.headers.get("origin") not in [None, *allowed]:
        return JSONResponse(status_code=403, content={"detail": "Unrecognized browser origin."})
    return await call_next(request)


@app.exception_handler(psycopg.Error)
async def database_error(request, exc):
    return JSONResponse(status_code=503, content={"detail": "The platform database is unavailable."})


def require_actor(role):
    def authenticate(authorization: str = Header(default="")):
        configured = json.loads(os.getenv("PLATFORM_TOKEN_DIGESTS") or "{}")
        scheme, _, token = authorization.partition(" ")
        supplied = hashlib.sha256(token.encode()).hexdigest()
        if scheme.lower() == "bearer" and token:
            for name, record in configured.items():
                if role in record["roles"] and hmac.compare_digest(supplied, record["digest"]):
                    return name
        raise HTTPException(403, f"A configured {role} token is required.")
    return authenticate


operator = require_actor("operator")
reviewer = require_actor("reviewer")


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    folder: Folder | None = None
    ratebook: str | None = Field(default=None, max_length=1024)
    mode: Literal["STRICT", "GENERAL"] = "STRICT"


class Comparison(BaseModel):
    before: str = Field(min_length=1, max_length=1024)
    after: str = Field(min_length=1, max_length=1024)


class Decision(BaseModel):
    digest: str = Field(pattern="^[a-f0-9]{64}$")
    decision: Literal["approved", "rejected"]


def document_action(function, *args):
    try:
        return function(*args)
    except (ValueError, ParseError, DefusedXmlException):
        raise HTTPException(422, "The source path or file format is invalid.") from None
    except OSError:
        raise HTTPException(404, "The source file or directory is unavailable.") from None


@app.get("/api/index/status")
def index_status():
    with db() as conn:
        counts = conn.execute("""SELECT folder,count(*) AS files,max(version_time) AS updated
            FROM ratebook_platform.files WHERE profile=%s GROUP BY folder""", (PROFILE,)).fetchall()
        chunks = conn.execute("""SELECT folder,count(*) AS chunks FROM ratebook_platform.chunks
            WHERE profile=%s GROUP BY folder""", (PROFILE,)).fetchall()
        jobs = conn.execute("""SELECT DISTINCT ON (folder) * FROM ratebook_platform.jobs
            ORDER BY folder, CASE WHEN state='running' THEN 0 ELSE 1 END, started_at DESC""").fetchall()
    return {"model": EMBED_MODEL, "counts": counts, "chunks": chunks, "jobs": jobs}


@app.get("/api/sources/{folder}")
def sources(folder: Folder):
    return document_action(catalog, folder)


@app.post("/api/index/{folder}", status_code=202)
def start_index(folder: Folder, tasks: BackgroundTasks, actor: str = Depends(operator)):
    job_id = uuid4()
    with db() as conn:
        conn.execute("INSERT INTO ratebook_platform.jobs(id,folder,state,actor) VALUES (%s,%s,'queued',%s)",
                     (job_id, folder, actor))
    tasks.add_task(run_index, job_id, folder)
    return {"id": job_id}


def run_index(job_id, folder):
    try:
        if index_folder(job_id, folder):
            return
        state = "busy"
    except Exception:
        LOG.exception("Index worker failed for %s", folder)
        state = "failed"
    with db() as conn:
        conn.execute("UPDATE ratebook_platform.jobs SET state=%s,finished_at=now() WHERE id=%s",
                     (state, job_id))


@app.post("/api/answers")
def answer(request: Question):
    if not request.question.strip():
        raise HTTPException(422, "Enter a question.")
    try:
        return document_action(answer_workflow.invoke, request.model_dump())["result"]
    except (httpx.HTTPError, KeyError):
        return {"status": "UNVERIFIED", "answer": "The configured model could not complete the request.", "sources": []}


@app.get("/api/ratebooks/analysis")
def analyze(path: str):
    return document_action(parse_ratebook, path)


@app.post("/api/ratebooks/compare")
def compare(request: Comparison):
    return document_action(comparison_workflow.invoke, request.model_dump())["result"]


@app.post("/api/plans", status_code=201)
def stage(request: Comparison, actor: str = Depends(operator)):
    artifact = {"type": "guidewire-ratebook-dry-run", "comparison": compare(request)}
    digest = hashlib.sha256(json.dumps(artifact, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with db() as conn:
        return conn.execute("""INSERT INTO ratebook_platform.plans(id,artifact,digest,author)
            VALUES (%s,%s,%s,%s) RETURNING *""", (uuid4(), Jsonb(artifact), digest, actor)).fetchone()


@app.get("/api/plans")
def list_plans():
    with db() as conn:
        return conn.execute("""SELECT id, digest, author, state, reviewer, created_at, reviewed_at, artifact
            FROM ratebook_platform.plans ORDER BY created_at DESC LIMIT 100""").fetchall()


@app.post("/api/plans/{plan_id}/decision")
def decide(plan_id: UUID, request: Decision, actor: str = Depends(reviewer)):
    with db() as conn:
        row = conn.execute("""UPDATE ratebook_platform.plans SET state=%s,reviewer=%s,reviewed_at=now()
            WHERE id=%s AND digest=%s AND state='pending' AND author<>%s RETURNING *""",
            (request.decision, actor, plan_id, request.digest, actor)).fetchone()
    if row is None:
        raise HTTPException(409, "Pending plan, matching artifact, and a separate reviewer are required.")
    return row


@app.get("/api/plans/{plan_id}/export")
def export(plan_id: UUID):
    with db() as conn:
        row = conn.execute("SELECT * FROM ratebook_platform.plans WHERE id=%s AND state='approved'",
                           (plan_id,)).fetchone()
    if not row:
        raise HTTPException(409, "Approval is required before export.")
    return row
