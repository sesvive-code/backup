"""Worker entry points. Streamlit state stays on the UI thread."""

import asyncio
import logging
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from queue import SimpleQueue

import httpx
import psycopg
from psycopg import sql

from agent import AgentError, Ollama, ROOT, mcp_session, open_agent
from db import chunk_relation, connect
from workspace_db import init_history, save_turn

LOG = logging.getLogger(__name__)
WORKERS = ThreadPoolExecutor(max_workers=6, thread_name_prefix="insurance-ui")


def submit(function, *args):
    events = SimpleQueue()
    return {"future": WORKERS.submit(function, events, *args), "events": events}


def check_connections(events):
    async def probe_mcp():
        try:
            async with mcp_session() as session:
                return bool((await session.list_tools()).tools)
        except Exception:
            return False

    result = {"postgres": False, "ollama": False, "mcp": False, "history": False, "models": []}
    try:
        with connect() as conn:
            conn.execute(sql.SQL("SELECT id FROM {} LIMIT 0").format(chunk_relation(conn)))
            conn.execute("SELECT path FROM indexed_files LIMIT 0")
        result["postgres"] = True
    except psycopg.Error:
        LOG.info("Document index connection check failed.")
    try:
        result["mcp"] = asyncio.run(probe_mcp())
    except Exception:
        LOG.info("MCP connection check failed.")
    try:
        with httpx.Client(timeout=3, trust_env=False) as client:
            ollama = Ollama(client, os.getenv("OLLAMA_URL", "http://localhost:11434"), "qwen3:8b")
            response = client.get(ollama.url.removesuffix("/chat") + "/tags")
            response.raise_for_status()
            result["models"] = sorted({
                name for entry in response.json()["models"] if (name := entry.get("name"))
                and "cloud" not in name.lower() and "/" not in name
            })
            result["ollama"] = True
    except (AgentError, httpx.HTTPError, ValueError, KeyError, TypeError):
        LOG.info("Ollama model listing failed.")
    try:
        init_history()
        result["history"] = True
    except psycopg.Error:
        LOG.info("Chat storage initialization failed.")
    return result


def answer_question(events, chat_id, turn, history, options):
    async def run():
        async with open_agent(model=turn["model"], **options) as agent:
            agent.memory.extend((item["question"], item["result"]["answer"]) for item in history)
            return await agent.answer(
                turn["question"], lambda token: events.put(("token", token)),
                on_progress=lambda text: events.put(("status", text)),
                mode=turn.get("mode", "STRICT"),
            )

    try:
        turn["result"] = asyncio.run(run())
    except AgentError as exc:
        turn["result"] = {"status": "UNVERIFIED", "answer": str(exc), "sources": [], "tool_calls": [], "failed": True}
    except Exception:
        LOG.exception("Agent job failed.")
        turn["result"] = {"status": "UNVERIFIED", "answer": "The agent could not complete this request. Check the connections and try again.",
                          "sources": [], "tool_calls": [], "failed": True}
    turn["saved"] = False
    try:
        save_turn(chat_id, turn)
        turn["saved"] = True
    except psycopg.Error:
        LOG.info("Chat turn could not be saved.")
    return turn


def reindex(events, folder=None):
    try:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        command = [sys.executable, "-u", str(ROOT / "rag_index_pg.py"), "index"]
        if folder:
            command.extend(("--folder", folder))
        logfile = "indexer.log" if not folder else f"indexer.log.{folder}"
        with (ROOT / logfile).open("a", encoding="utf-8") as log, subprocess.Popen(
            command,
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
        ) as process:
            for line in process.stdout:
                text = line.strip()
                if text.startswith("FAIL "):
                    events.put(("line", f"A document could not be indexed. See {logfile} for details."))
                elif text.startswith(("ok ", "Done.", "Skipped ", "Scanning ")):
                    events.put(("line", text))
                elif text.startswith("!! folder not found:"):
                    events.put(("line", "A document folder is missing. Check RAG_DATA_DIR."))
                log.write(line)
                log.flush()
                if "already running" in text:
                    events.put(("line", text))
            if process.wait():
                return f"Indexing could not finish. Check the indexer settings and {logfile}."
        return None
    except OSError:
        return "The indexer could not start. Check the Python environment and log permissions."
