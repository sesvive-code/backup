import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from hmac import compare_digest
import json
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from . import business, graph
from .ai import AgentRequest, Search, EVIDENCE, embed, ollama, search
from .config import settings
from .database import engine, one, query, rows, source_access
from .jobs import enqueue, start_worker
from .parsers import discover


@asynccontextmanager
async def lifespan(app):
    stop, threads = start_worker()
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(*(run_in_threadpool(thread.join, 2) for thread in threads))


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[settings.cors_origin],
                   allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])


@app.middleware("http")
async def correlation(request, call_next):
    request.state.request_id = str(uuid4())
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    return response


@app.exception_handler(business.NotFound)
@app.exception_handler(PermissionError)
@app.exception_handler(ValueError)
@app.exception_handler(SQLAlchemyError)
async def problems(request, exc):
    code, detail = (404, "Record unavailable") if isinstance(exc, business.NotFound) else (
        (403, "Permission denied") if isinstance(exc, PermissionError) else
        (422, str(exc)) if isinstance(exc, ValueError) else (503, "Database operation unavailable"))
    return JSONResponse({"detail": detail, "request_id": request.state.request_id}, status_code=code)


bearer = HTTPBearer(auto_error=False)


async def identity(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
    if credentials:
        token = credentials.credentials.encode()
        for role, secret in (("approver", settings.approver_token), ("operator", settings.operator_token), ("reader", settings.reader_token)):
            value = secret.get_secret_value()
            if value and compare_digest(token, value.encode()):
                source_access.set(",".join(settings.allowed_scopes(role)))
                return role, sha256(token).hexdigest()[:24]
    raise HTTPException(401, "A configured access token is required", headers={"WWW-Authenticate": "Bearer"})


Identity = Annotated[tuple[str, str], Depends(identity)]
Limit = Annotated[int, Query(ge=1, le=500)]
Offset = Annotated[int, Query(ge=0)]


def operator(who):
    if who[0] != "operator":
        raise PermissionError()


class Inventory(BaseModel):
    scopes: list[Literal["ratebooks", "code", "documents"]] = Field(default_factory=lambda: ["ratebooks"], min_length=1, max_length=3)
    include: str = Field(default=settings.source_include, max_length=300)


class EntityInput(BaseModel):
    id: int


class ComparisonInput(BaseModel):
    left: int
    right: int


class LookupInput(BaseModel):
    values: dict[str, str | None] = Field(default_factory=dict, max_length=30)


class MigrationInput(BaseModel):
    id: int
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


class Benchmark(BaseModel):
    query: Search
    expected_source_ids: list[int] = Field(min_length=1, max_length=100)


@app.get("/api/health")
def health():
    return {"status": "running", "application": settings.app_name}


@app.get("/api/system/models")
def models(who: Identity):
    try:
        return {"models": [m["name"] for m in ollama("/api/tags")["models"]],
                "chat_model": settings.ollama_chat_model, "embedding_model": settings.ollama_embedding_model}
    except Exception as exc:
        raise HTTPException(503, "Ollama model discovery unavailable") from exc


def statuses(conn):
    found = {r["name"]: r for r in rows(conn, "SELECT * FROM ingestion.index_status ORDER BY name")}
    return [found.get(name, {"name": name, "state": "NOT_STARTED"})
            for name in ("structured", "keyword", "semantic", "graph", "raptor")]


@app.get("/api/index/status")
def index_status(who: Identity):
    with engine.connect() as conn:
        return statuses(conn)


@app.get("/api/system/status")
def status(who: Identity):
    with engine.connect() as conn:
        counts = rows(conn, """SELECT kind,count(*) AS count FROM knowledge.current_entities
            WHERE kind IN ('ratebook','table','routine','symbol','document') GROUP BY kind""")
        jobs = rows(conn, """SELECT id,kind,status,done,total,created_at FROM ingestion.jobs
            WHERE owner=:owner ORDER BY id DESC LIMIT 8""", owner=who[1])
        return {"counts": {r["kind"]: r["count"] for r in counts}, "indexes": statuses(conn), "jobs": jobs}


@app.get("/api/system/diagnostics")
def diagnostics(who: Identity):
    result = {"sources": {k: {"path": str(settings.sources[k]), "available": settings.sources[k].is_dir()}
                          for k in settings.allowed_scopes(who[0])}}
    try:
        with engine.connect() as conn:
            result["postgres"] = {"available": True, "version": query(conn, "SHOW server_version").scalar()}
            result["pgvector"] = one(conn, "SELECT extversion AS version FROM pg_extension WHERE extname='vector'")
    except SQLAlchemyError:
        result["postgres"] = {"available": False}
    try:
        result["ollama"] = {"available": True, "models": [m["name"] for m in ollama("/api/tags")["models"]],
                            "embedding_dimensions": len(embed(["dimension verification"])[0])}
    except Exception:
        result["ollama"] = {"available": False}
    try:
        with graph.driver() as driver:
            driver.verify_connectivity()
        result["neo4j"] = {"available": True}
    except Exception:
        result["neo4j"] = {"available": False}
    result["settings"] = {"chat_model": settings.ollama_chat_model, "embedding_model": settings.ollama_embedding_model,
                          "retrieval_top_k": settings.retrieval_top_k, "graph_max_depth": settings.graph_max_depth,
                          "raptor_max_depth": settings.raptor_max_depth}
    return result


@app.get("/api/ingestion/sources")
def sources(who: Identity):
    with engine.connect() as conn:
        counts = {item["scope"]: item for item in rows(conn, """SELECT scope,count(*) AS files,
            count(digest)-count(DISTINCT digest) AS duplicates,count(*) FILTER (WHERE error IS NOT NULL) AS failed
            FROM ingestion.authorized_files WHERE active GROUP BY scope""")}
    return [{"scope": key, "path": str(settings.sources[key]), "available": settings.sources[key].is_dir(),
             "files": counts.get(key, {}).get("files", 0), "duplicates": counts.get(key, {}).get("duplicates", 0),
             "failed": counts.get(key, {}).get("failed", 0)} for key in settings.allowed_scopes(who[0])]


@app.post("/api/ingestion/scan")
def scan(body: Inventory, who: Identity):
    operator(who)
    if set(body.scopes) - set(settings.allowed_scopes(who[0])):
        raise PermissionError()
    return [{"scope": key, "files": sum(1 for _ in discover(settings.sources[key], body.include, settings.max_file_bytes, key))}
            for key in dict.fromkeys(body.scopes)]


@app.post("/api/ingestion/start", status_code=202)
def start(body: Inventory, who: Identity):
    operator(who)
    if set(body.scopes) - set(settings.allowed_scopes(who[0])):
        raise PermissionError()
    with engine.begin() as conn:
        return enqueue(conn, "ingestion", who[1], {**body.model_dump(), "scopes": list(dict.fromkeys(body.scopes))})


@app.post("/api/index/{kind}/reindex", status_code=202)
def reindex(kind: Literal["semantic", "graph", "raptor"], who: Identity, file_id: int | None = None):
    operator(who)
    if file_id is None and set(settings.allowed_scopes(who[0])) != set(settings.sources):
        raise PermissionError()
    with engine.begin() as conn:
        if file_id is not None and (kind == "graph" or not one(conn, """SELECT id FROM ingestion.authorized_files
            WHERE id=:id AND active AND error IS NULL""", id=file_id)):
            raise ValueError("Select an active source file for semantic or RAPTOR indexing")
        return enqueue(conn, kind, who[1], {"file_id": file_id})


@app.post("/api/raptor/reindex", status_code=202)
def reindex_raptor(who: Identity):
    return reindex("raptor", who)


def job_list(conn, owner, agent_only, limit, offset):
    return rows(conn, """SELECT id,kind,status,done,total,error,created_at,updated_at FROM ingestion.jobs
        WHERE owner=:owner AND (kind='agent')=:agent ORDER BY id DESC LIMIT :limit OFFSET :offset""",
                owner=owner, agent=agent_only, limit=limit, offset=offset)


@app.get("/api/ingestion/jobs")
def ingestion_jobs(who: Identity, limit: Limit = 100, offset: Offset = 0):
    with engine.connect() as conn:
        return job_list(conn, who[1], False, limit, offset)


@app.get("/api/agent/executions")
def agent_jobs(who: Identity, limit: Limit = 100, offset: Offset = 0):
    with engine.connect() as conn:
        return job_list(conn, who[1], True, limit, offset)


def load_job(conn, id_, owner, agent_only):
    job = one(conn, "SELECT * FROM ingestion.jobs WHERE id=:id AND owner=:owner AND (kind='agent')=:agent",
              id=id_, owner=owner, agent=agent_only)
    if job is None:
        raise business.NotFound()
    if agent_only and source_access.get() != "*":
        previous = set(job["input"].get("authorized_scopes", []))
        allowed = set(source_access.get().split(","))
        if previous - allowed:
            raise business.NotFound()
    return job


@app.get("/api/agent/executions/{id_}")
@app.get("/api/ingestion/jobs/{id_}")
def job_details(id_: int, request: Request, who: Identity):
    with engine.connect() as conn:
        result = load_job(conn, id_, who[1], request.url.path.startswith("/api/agent"))
        result["items"] = rows(conn, "SELECT * FROM ingestion.job_items WHERE job_id=:id AND status='failed' ORDER BY path LIMIT 100", id=id_)
        return result


@app.post("/api/agent/executions/{id_}/cancel")
@app.post("/api/ingestion/jobs/{id_}/cancel")
def cancel(id_: int, request: Request, who: Identity):
    agent_only = request.url.path.startswith("/api/agent")
    with engine.begin() as conn:
        load_job(conn, id_, who[1], agent_only)
        return one(conn, """UPDATE ingestion.jobs SET cancel=true,updated_at=now()
            WHERE id=:id AND status IN ('queued','running') RETURNING id,status,cancel""", id=id_) or {"id": id_, "cancel": False}


@app.post("/api/ingestion/jobs/{id_}/retry", status_code=202)
def retry(id_: int, who: Identity):
    operator(who)
    with engine.begin() as conn:
        job = load_job(conn, id_, who[1], False)
        if job["status"] not in {"failed", "cancelled", "completed"}:
            raise ValueError("The original job is still active")
        return enqueue(conn, job["kind"], who[1], job["input"])


@app.get("/api/agent/executions/{id_}/events")
@app.get("/api/ingestion/jobs/{id_}/events")
async def job_events(id_: int, request: Request, who: Identity):
    is_agent = request.url.path.startswith("/api/agent")

    def read():
        with engine.connect() as conn:
            result = load_job(conn, id_, who[1], is_agent)
            return {k: result[k] for k in ("id", "status", "done", "total", "error", "updated_at")}

    await run_in_threadpool(read)

    async def stream():
        previous = None
        while not await request.is_disconnected():
            job = await run_in_threadpool(read)
            payload = json.dumps(job, default=str)
            if payload != previous:
                yield f"data: {payload}\n\n"
                previous = payload
            else:
                yield ": keepalive\n\n"
            if job["status"] in {"completed", "failed", "cancelled"}:
                return
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/api/catalog")
def catalog(who: Identity, kind: str | None = None, q: str = "", limit: Limit = 100, offset: Offset = 0):
    with engine.connect() as conn:
        return rows(conn, """SELECT id,kind,code,name,path,location,data FROM knowledge.current_entities
            WHERE (CAST(:kind AS text) IS NULL OR kind=:kind)
            AND (:q='' OR strpos(lower(code||' '||name||' '||path),lower(:q))>0)
            ORDER BY code,id LIMIT :limit OFFSET :offset""", kind=kind, q=q, limit=limit, offset=offset)


@app.get("/api/ratebooks")
@app.get("/api/code/symbols")
@app.get("/api/documents")
@app.get("/api/graph/entities")
def entity_list(request: Request, who: Identity, q: str = "", limit: Limit = 100, offset: Offset = 0):
    kind = {"/api/ratebooks": "ratebook", "/api/code/symbols": "symbol", "/api/documents": "document"}.get(request.url.path)
    return catalog(who, kind, q, limit, offset)


@app.get("/api/code/files")
def code_files(who: Identity, limit: Limit = 100, offset: Offset = 0):
    with engine.connect() as conn:
        return rows(conn, """SELECT id,path,error,updated_at FROM ingestion.authorized_files
            WHERE scope='code' AND active ORDER BY path LIMIT :limit OFFSET :offset""", limit=limit, offset=offset)


@app.get("/api/entities/{id_}")
@app.get("/api/ratebooks/{id_}")
@app.get("/api/rate-tables/{id_}")
@app.get("/api/rate-routines/{id_}")
@app.get("/api/code/symbols/{id_}")
@app.get("/api/graph/entities/{id_}")
def entity_detail(id_: int, request: Request, who: Identity):
    prefix = request.url.path.rsplit("/", 1)[0]
    kind = {"/api/ratebooks": "ratebook", "/api/rate-tables": "table", "/api/rate-routines": "routine",
            "/api/code/symbols": "symbol"}.get(prefix)
    with engine.connect() as conn:
        record = business.entity(conn, id_, kind)
        result = {**record, "sources": rows(conn, EVIDENCE + " WHERE e.id=:id ORDER BY c.id LIMIT 30", id=id_)}
        if record["kind"] == "table":
            result["definition"] = business.definition(conn, record)
        elif record["kind"] == "parameter_set":
            result["parameters"] = business.children(conn, record, "parameter")
        return result


@app.get("/api/ratebooks/{id_}/editions")
def editions(id_: int, who: Identity, limit: Limit = 100, offset: Offset = 0):
    with engine.connect() as conn:
        book = business.entity(conn, id_, "ratebook")
        return rows(conn, """SELECT * FROM rating.ratebooks WHERE code=:code
            AND data->>'BookJurisdiction' IS NOT DISTINCT FROM CAST(:jurisdiction AS text)
            ORDER BY data->>'EffectiveDate',id LIMIT :limit OFFSET :offset""",
                    code=book["code"], jurisdiction=book["data"].get("BookJurisdiction"), limit=limit, offset=offset)


@app.get("/api/ratebooks/{id_}/tables")
@app.get("/api/ratebooks/{id_}/routines")
@app.get("/api/ratebooks/{id_}/parameters")
@app.get("/api/rate-tables/{id_}/rows")
@app.get("/api/rate-routines/{id_}/steps")
def related_items(id_: int, request: Request, who: Identity, limit: Limit = 100, offset: Offset = 0):
    leaf = request.url.path.rsplit("/", 1)[-1]
    parent, target = {"tables": ("ratebook", "table"), "routines": ("ratebook", "routine"),
                      "parameters": ("ratebook", "parameter_set"), "rows": ("table", "row"),
                      "steps": ("routine", "step")}[leaf]
    with engine.connect() as conn:
        return business.children(conn, business.entity(conn, id_, parent), target, limit, offset)


@app.get("/api/ratebooks/{id_}/coverages")
def coverages(id_: int, who: Identity, limit: Limit = 100, offset: Offset = 0):
    with engine.connect() as conn:
        b = business.entity(conn, id_, "ratebook")
        return rows(conn, """SELECT code, origin, id, path, location FROM (
            SELECT coalesce(data->>'CovCode',data->>'CoveragePattern') AS code,
                'ratebook_export' AS origin,id,path,location
            FROM knowledge.current_entities WHERE file_id=:file AND digest=:digest
            AND coalesce(location->>'entry','')=:entry
            AND kind IN ('row','parameter')
            UNION ALL
            SELECT code,'product_model' AS origin,id,path,location FROM rating.coverages
            WHERE data->>'policyLinePattern'=:line
        ) sub WHERE code IS NOT NULL ORDER BY code,origin,id LIMIT :limit OFFSET :offset""",
                    file=b["file_id"], digest=b["digest"], entry=b["location"].get("entry", ""),
                    line=b["data"].get("PolicyLine") or "", limit=limit, offset=offset)


@app.post("/api/rate-tables/{id_}/lookup")
def exact(id_: int, body: LookupInput, who: Identity):
    with engine.connect() as conn:
        return business.lookup(conn, id_, body.values)


@app.get("/api/graph/dependencies")
@app.get("/api/graph/reverse-dependencies")
@app.get("/api/graph/relationships")
@app.get("/api/code/symbols/{id_}/references")
@app.get("/api/code/symbols/{id_}/dependencies")
def dependency(id_: int, request: Request, who: Identity, depth: Annotated[int, Query(ge=1, le=12)] = 2):
    reverse = request.url.path.endswith(("reverse-dependencies", "references"))
    with engine.connect() as conn:
        business.entity(conn, id_)
        return graph.traverse(conn, id_, depth, reverse)


@app.post("/api/search/{mode}")
def retrieve(mode: Literal["semantic", "keyword", "hybrid", "structured"], body: Search, who: Identity):
    try:
        return search(body, mode)
    except SQLAlchemyError:
        raise
    except Exception as exc:
        raise HTTPException(503, "Retrieval strategy unavailable") from exc


@app.post("/api/raptor/search")
def hierarchy_search(body: Search, who: Identity):
    return search(body, "raptor")


@app.get("/api/raptor/status")
def hierarchy_status(who: Identity):
    return next(s for s in index_status(who) if s["name"] == "raptor")


@app.get("/api/raptor/trees")
def hierarchy_trees(who: Identity, limit: Limit = 100, offset: Offset = 0):
    with engine.connect() as conn:
        return rows(conn, """SELECT n.file_id,n.digest,n.partition_key,f.path,max(n.level) AS depth,count(*) AS nodes,max(n.id) AS id
            FROM rag.raptor_nodes n JOIN ingestion.authorized_files f ON f.id=n.file_id AND f.digest=n.digest
            WHERE f.active AND f.error IS NULL AND n.chat_model=:chat
            GROUP BY n.file_id,n.digest,n.partition_key,f.path ORDER BY n.file_id,n.partition_key LIMIT :limit OFFSET :offset""",
                    chat=settings.ollama_chat_model, limit=limit, offset=offset)


@app.get("/api/raptor/nodes/{id_}")
@app.get("/api/raptor/nodes/{id_}/children")
@app.get("/api/raptor/nodes/{id_}/sources")
def hierarchy_node(id_: int, request: Request, who: Identity, limit: Limit = 100):
    with engine.connect() as conn:
        sql = """SELECT n.id,n.file_id,n.level,n.summary,n.children,n.leaves,f.path FROM rag.raptor_nodes n
            JOIN ingestion.authorized_files f ON f.id=n.file_id AND f.digest=n.digest WHERE f.active AND f.error IS NULL"""
        node = one(conn, sql + " AND n.id=:id", id=id_)
        if not node:
            raise business.NotFound()
        if request.url.path.endswith("children"):
            return rows(conn, sql + " AND n.id=ANY(:ids) ORDER BY n.id LIMIT :limit", ids=node["children"], limit=limit)
        if request.url.path.endswith("sources"):
            return rows(conn, EVIDENCE + " WHERE c.id=ANY(:ids) ORDER BY c.id LIMIT :limit", ids=node["leaves"], limit=limit)
        return node


@app.post("/api/agent/execute", status_code=202)
def execute_agent(body: AgentRequest, who: Identity):
    if not settings.agentic_rag_enabled:
        raise HTTPException(503, "Agent execution is disabled")
    with engine.begin() as conn:
        return enqueue(conn, "agent", who[1], {**body.model_dump(), "authorized_scopes": settings.allowed_scopes(who[0]),
                                              "actor_role": who[0]})


@app.post("/api/rating-flow/analyze")
def flow(body: EntityInput, who: Identity):
    with engine.connect() as conn:
        item = business.entity(conn, body.id, "routine")
        return {"routine": item, "steps": business.children(conn, item, "step", 500),
                "mode": "Exported operations", "runtime_verified": False}


@app.post("/api/impact/analyze")
def impact(body: EntityInput, who: Identity):
    with engine.connect() as conn:
        business.entity(conn, body.id)
        return graph.traverse(conn, body.id, settings.graph_max_depth, True)


@app.post("/api/ratebooks/compare")
def compare(body: ComparisonInput, who: Identity):
    with engine.connect() as conn:
        return business.comparison(conn, body.left, body.right)


@app.post("/api/ratebooks/validate")
def validate(body: EntityInput, who: Identity):
    with engine.connect() as conn:
        return business.validation(conn, body.id)


@app.post("/api/tests/generate")
def generate(body: EntityInput, who: Identity, limit: Limit = 10):
    with engine.connect() as conn:
        return business.scenarios(conn, body.id, min(limit, 50))


@app.get("/api/migration/targets")
def targets(who: Identity):
    return [{"id": business.adapter.target, "name": "Local verified snapshot", "external": False}]


@app.post("/api/migration/plan")
def plan(body: EntityInput, who: Identity):
    operator(who)
    with engine.begin() as conn:
        return business.create_plan(conn, body.id, who[1])


@app.post("/api/migration/{action}")
def migrate(action: Literal["dry-run", "approve", "reject", "execute"], body: MigrationInput, who: Identity):
    with engine.begin() as conn:
        return business.transition(conn, body.id, action, who[1], who[0], body.fingerprint)


@app.get("/api/migration/jobs")
def migration_jobs(who: Identity, limit: Limit = 100, offset: Offset = 0):
    with engine.connect() as conn:
        return rows(conn, """SELECT p.id,p.entity_id,p.status,p.fingerprint,p.result,p.created_at FROM migration.plans p
            JOIN knowledge.current_entities e ON e.id=p.entity_id
            WHERE p.owner=:owner OR :role='approver' ORDER BY p.id DESC LIMIT :limit OFFSET :offset""",
                    owner=who[1], role=who[0], limit=limit, offset=offset)


@app.get("/api/migration/jobs/{id_}")
@app.get("/api/migration/jobs/{id_}/verification")
@app.get("/api/migration/jobs/{id_}/changes")
def migration_job(id_: int, request: Request, who: Identity, limit: Limit = 50, offset: Offset = 0):
    with engine.connect() as conn:
        plan = one(conn, """SELECT p.id,p.entity_id,p.status,p.fingerprint,p.result,p.created_at FROM migration.plans p
            JOIN knowledge.current_entities e ON e.id=p.entity_id
            WHERE p.id=:id AND (p.owner=:owner OR :role='approver')""", id=id_, owner=who[1], role=who[0])
        if plan and request.url.path.endswith("/changes"):
            return rows(conn, """SELECT entity.value AS artifact, entity.ordinality AS position
                FROM migration.plans p
                CROSS JOIN LATERAL jsonb_array_elements(p.snapshot->'entities') WITH ORDINALITY AS entity(value,ordinality)
                WHERE p.id=:id ORDER BY entity.ordinality LIMIT :limit OFFSET :offset""",
                        id=id_, limit=limit, offset=offset)
    if not plan:
        raise business.NotFound()
    if request.url.path.endswith("verification"):
        if plan["status"] != "verified":
            raise HTTPException(409, "Synchronization has not completed")
        return business.adapter.verify(id_, plan["fingerprint"])
    return plan


@app.post("/api/evaluation/run")
def run_benchmark(body: Benchmark, who: Identity):
    expected = set(body.expected_source_ids)
    result = {"query": body.query.query, "expected_source_ids": sorted(expected), "runs": []}
    for mode in ("semantic", "keyword", "semantic_keyword", "hybrid_graph", "hybrid", "raptor"):
        begin = monotonic()
        try:
            hit = search(body.query, mode)
            items = hit["items"]
            if mode == "raptor":
                items = [source for node in items for source in node["sources"]]
            actual = {i["source_id"] for i in items}
            result["runs"].append({"strategy": mode, "used": hit["strategies"], "retrieved_ids": sorted(actual),
                                   "precision": len(actual & expected) / len(actual) if actual else 0,
                                   "recall": len(actual & expected) / len(expected),
                                   "latency_ms": round((monotonic() - begin) * 1000), "unavailable": hit["unavailable"]})
        except Exception as exc:
            result["runs"].append({"strategy": mode, "status": "unavailable", "error": type(exc).__name__})
    with engine.begin() as conn:
        return one(conn, """INSERT INTO rag.evaluation_results(owner,result)
            VALUES(:owner,CAST(:result AS jsonb)) RETURNING id,result,created_at""", owner=who[1], result=json.dumps(result))


@app.get("/api/evaluation/results")
def evaluation_results(who: Identity, limit: Limit = 100, offset: Offset = 0):
    with engine.connect() as conn:
        return rows(conn, """SELECT id,result,created_at FROM rag.evaluation_results WHERE owner=:owner
            ORDER BY id DESC LIMIT :limit OFFSET :offset""", owner=who[1], limit=limit, offset=offset)


@app.get("/api/evaluation/results/{id_}")
def evaluation_result(id_: int, who: Identity):
    with engine.connect() as conn:
        result = one(conn, "SELECT id,result,created_at FROM rag.evaluation_results WHERE id=:id AND owner=:owner",
                     id=id_, owner=who[1])
        if not result:
            raise business.NotFound()
        return result
