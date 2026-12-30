"""Run locally with streamlit run app.py."""

import html
import os
import re
from pathlib import Path
from queue import Empty
from uuid import uuid4

import pandas as pd
import psycopg
import streamlit as st

from agent import FAILURE_PREFIX, MAX_ROUNDS
from workspace_db import browse_chunks, browse_files, list_chats, load_turns, save_feedback, save_turn
from workspace_jobs import answer_question, check_connections, reindex, submit

FOLDERS = ("All", "ratebooks", "rating_docs")
DEFAULT_MODEL = os.getenv("OLLAMA_CHAT_MODEL", "qwen3:8b")
BOOK_TYPES = {".xlsx", ".xlsm", ".xls", ".csv"}
STATE = st.session_state


def bounded_setting(name, default, maximum):
    try:
        value = int(os.getenv(name, default))
    except ValueError:
        return default
    return min(max(1, value), maximum)


def sync_chats():
    if not STATE.health.get("history"):
        STATE.chats = []
        return
    try:
        STATE.chats = list_chats()
        STATE.history_error = False
    except psycopg.Error:
        STATE.history_error = True


def initialize():
    if "chat_id" not in STATE:
        STATE.chat_id = str(uuid4())
        STATE.conversations = {}
        STATE.health = {}
        STATE.chats = []
        STATE.history_error = False
        STATE.health_job = submit(check_connections)
        STATE.chat_job = None
        STATE.index_job = None
        STATE.index_lines = []
        STATE.index_notice = None
        STATE.folder = "All"


def queue_events(job):
    for _ in range(512):
        try:
            yield job["events"].get_nowait()
        except Empty:
            return


@st.fragment(run_every=0.5)
def check_status():
    job = STATE.health_job
    if job["future"].done():
        try:
            STATE.health = job["future"].result()
        except Exception:
            STATE.health = {}
        STATE.health_job = None
        sync_chats()
        st.rerun()
    st.caption("Checking local services…")


@st.fragment(run_every=0.5)
def show_index_progress():
    job = STATE.index_job
    for _, line in queue_events(job):
        STATE.index_lines.append(line)
    STATE.index_lines = STATE.index_lines[-30:]
    if job["future"].done() and job["events"].empty():
        try:
            error = job["future"].result()
        except Exception:
            error = "Indexing stopped unexpectedly. See indexer.log."
        STATE.index_notice = (error, STATE.index_lines.copy())
        STATE.index_job = None
        STATE.health_job = submit(check_connections)
        st.rerun()
    st.info("Re-indexing data…")
    if STATE.index_lines:
        st.code("\n".join(STATE.index_lines), language=None)


def open_chat(chat_id):
    if chat_id not in STATE.conversations:
        try:
            STATE.conversations[chat_id] = load_turns(chat_id)
        except psycopg.Error:
            st.warning("This chat could not be opened. Check PostgreSQL and try again.")
            return
    STATE.chat_id = chat_id
    STATE.page = "Chat"


def sidebar():
    with st.sidebar:
        st.markdown("### Rating workspace")
        st.radio("View", ("Chat", "Browse documents"), key="page", label_visibility="collapsed")
        running_chat = STATE.chat_job is not None
        st.button("New chat", icon=":material/add:", width="stretch", disabled=running_chat,
                  on_click=lambda: STATE.update(chat_id=str(uuid4()), page="Chat"))

        st.divider()
        st.markdown("**Retrieval**")
        folder = st.selectbox("Folder filter", FOLDERS, key="folder")
        models = STATE.health.get("models", [])
        if models and STATE.get("chat_model") not in models:
            STATE.chat_model = DEFAULT_MODEL if DEFAULT_MODEL in models else models[0]
        model = st.selectbox("Ollama model", models, index=None,
                             placeholder="No local chat models detected", key="chat_model",
                             disabled=not models)
        with st.expander("Settings"):
            k = st.slider("Top-k", 1, 20, bounded_setting("APP_TOP_K", 5, 20))
            rounds = st.slider("Max tool rounds", 1, MAX_ROUNDS,
                               bounded_setting("APP_MAX_TOOL_ROUNDS", MAX_ROUNDS, MAX_ROUNDS))
            st.toggle("Show tool trace", value=True, key="show_trace")

        st.divider()
        st.markdown("**Chat history**")
        stored_ids = {chat["id"] for chat in STATE.chats}
        session_chats = [
            {"id": chat_id, "title": turns[0]["question"][:100]}
            for chat_id, turns in reversed(tuple(STATE.conversations.items()))
            if turns and chat_id not in stored_ids
        ]
        chats = session_chats + STATE.chats
        if STATE.history_error:
            st.caption("Chat history is temporarily unavailable.")
        elif not chats:
            st.caption("Saved conversations will appear here.")
        with st.container(height=180, border=False) if len(chats) > 4 else st.container():
            for chat in chats:
                st.button(
                    chat["title"], key=f"chat-{chat['id']}", width="stretch",
                    disabled=running_chat, type="primary" if chat["id"] == STATE.chat_id else "secondary",
                    on_click=open_chat, args=(chat["id"],),
                )

        st.divider()
        st.markdown("**Local connections**")
        if STATE.health_job is not None:
            check_status()
        else:
            for key, label in (("postgres", "PostgreSQL"), ("ollama", "Ollama"), ("mcp", "MCP server")):
                if STATE.health.get(key):
                    st.markdown(f":green[:material/check_circle:] {label} · Connected")
                else:
                    st.markdown(f":orange[:material/error:] {label} · Unavailable")
            if not STATE.health.get("history"):
                st.caption("Chat storage unavailable. Check the history database role.")
            if st.button("Refresh connections", icon=":material/refresh:", width="stretch"):
                STATE.health_job = submit(check_connections)
                st.rerun()

        st.divider()
        if st.button("Re-index data", icon=":material/sync:", width="stretch", disabled=STATE.index_job is not None):
            STATE.index_job = submit(reindex)
            STATE.index_lines = []
            STATE.index_notice = None
            st.rerun()
        if STATE.index_job is not None:
            show_index_progress()
        elif STATE.index_notice:
            error, lines = STATE.index_notice
            if error:
                st.warning(error)
            elif any(line.startswith("A document") or re.search(r"failed: [1-9]", line) for line in lines):
                st.warning("Indexing completed with warnings.")
            else:
                st.success("Indexing complete.")
            if lines:
                with st.expander("Indexing output"):
                    st.code("\n".join(lines), language=None)

    return model, {"folder": None if folder == "All" else folder, "top_k": k, "max_rounds": rounds}


def copy_button(answer):
    safe_answer = html.escape(answer, quote=True)
    st.iframe(
        """<!doctype html><meta name="color-scheme" content="light dark">
        <style>
        body {margin: 0; font: 14px system-ui; color-scheme: light dark}
        button {font: inherit; color: CanvasText; background: Canvas;
                border: 1px solid GrayText; border-radius: .45rem; padding: .42rem .65rem; cursor: pointer}
        </style>
        <button type="button" id="copy" data-answer=\"""" + safe_answer + """\">Copy answer</button>
        <script>
        const copy = document.getElementById('copy');
        copy.addEventListener('click', async () => {
          const value = copy.dataset.answer;
          try {
            await navigator.clipboard.writeText(value);
            copy.textContent = 'Copied';
          } catch {
            const field = document.createElement('textarea');
            field.value = value;
            document.body.append(field);
            field.select();
            const copied = document.execCommand('copy');
            field.remove();
            copy.textContent = copied ? 'Copied' : 'Select answer text to copy';
          }
        });
        </script>""",
        height=38,
    )


def indexed_table(content):
    lines = content.splitlines()
    if lines and lines[0].startswith("[") and lines[0].endswith("]"):
        lines = lines[1:]
    items = []
    for line in lines:
        record = {}
        for cell in line.split(" | "):
            label, separator, value = cell.partition(": ")
            if separator:
                record[label] = value
        if record:
            items.append(record)
    return pd.DataFrame(items).fillna("")


def show_source(source):
    title = f"{source.get('id', '')} · {source['file']}".lstrip(" ·")
    label = f"{source['path']} · {source['location']}"
    st.text(title)
    st.text(label)
    if source.get("rows"):
        rows = source["rows"]
        width = max(len(row["cells"]) for row in rows)
        frame = pd.DataFrame(
            [[str(value) if value is not None else "" for value in row["cells"]] for row in rows],
            columns=[str(index + 1) for index in range(width)],
        ).fillna("")
        frame.insert(0, "Row", [row["row"] for row in rows])
        st.dataframe(frame, hide_index=True, width="stretch")
    content = source.get("content")
    if content:
        if Path(source["path"]).suffix.lower() in BOOK_TYPES:
            table = indexed_table(content)
            if not table.empty:
                st.caption("Indexed cells")
                st.dataframe(table, hide_index=True, width="stretch")
                return
        st.text(content)


def record_vote(turn, vote):
    try:
        save_feedback(turn["id"], vote)
        turn["vote"] = vote
    except psycopg.Error:
        st.warning("Feedback could not be saved. Check PostgreSQL and try again.")


def persist_again(turn):
    try:
        save_turn(STATE.chat_id, turn)
    except psycopg.Error:
        st.warning("This turn is still unsaved. Check PostgreSQL and try again.")
        return
    turn["saved"] = True
    sync_chats()
    st.rerun()


def markdown_answer(answer):
    # The local UI must not fetch remote images embedded in generated Markdown.
    st.markdown(re.sub(r"!\[", "[", answer))


def show_turn(turn):
    result = turn["result"]
    with st.chat_message("user"):
        markdown_answer(turn["question"])
    with st.chat_message("assistant"):
        if result.get("failed") or result["answer"].startswith(FAILURE_PREFIX):
            st.warning(result["answer"].removeprefix(FAILURE_PREFIX))
        else:
            markdown_answer(result["answer"])
        sources = result.get("sources", [])
        with st.expander(f"Sources ({len(sources)})"):
            if not sources:
                st.caption("No sources were cited in this answer.")
            for index, source in enumerate(sources):
                if index:
                    st.divider()
                show_source(source)
        steps = result.get("tool_calls", [])
        if STATE.show_trace:
            with st.expander(f"Agent steps ({len(steps)})"):
                if not steps:
                    st.caption("The agent did not call any tools.")
                for step in steps:
                    st.text(f"{step.get('name') or 'Malformed call'} · {step.get('status', '')} · {step.get('duration_ms', 0):g} ms")
                    st.json({"arguments": step.get("args")}, expanded=False)
                    st.text(step.get("result_summary", ""))
        copy, up, down = st.columns([3, 1, 1], vertical_alignment="center")
        with copy:
            copy_button(result["answer"])
        with up:
            st.button("Thumbs up", icon=":material/thumb_up:", key=f"up-{turn['id']}",
                      type="primary" if turn.get("vote") == 1 else "secondary",
                      disabled=not turn.get("saved"), on_click=record_vote, args=(turn, 1))
        with down:
            st.button("Thumbs down", icon=":material/thumb_down:", key=f"down-{turn['id']}",
                      type="primary" if turn.get("vote") == -1 else "secondary",
                      disabled=not turn.get("saved"), on_click=record_vote, args=(turn, -1))
        if not turn.get("saved"):
            st.caption("This turn is available in this browser session. PostgreSQL could not save it.")
            if st.button("Retry saving", key=f"save-{turn['id']}"):
                persist_again(turn)


@st.fragment(run_every=0.25)
def stream_answer():
    job = STATE.chat_job
    for kind, value in queue_events(job):
        if kind == "token":
            job["text"] += value
        else:
            job["status"] = value
    if job["future"].done() and job["events"].empty():
        try:
            turn = job["future"].result()
        except Exception:
            turn = {**job["turn"], "saved": False, "result": {
                "answer": "The agent stopped unexpectedly. Check the connection status and try again.",
                "sources": [], "tool_calls": [], "failed": True,
            }}
        STATE.conversations.setdefault(job["chat_id"], []).append(turn)
        STATE.chat_job = None
        sync_chats()
        st.rerun()
    with st.chat_message("user"):
        markdown_answer(job["turn"]["question"])
    with st.chat_message("assistant"):
        if job["text"]:
            markdown_answer(job["text"] + " ▍")
        else:
            st.status(job["status"], state="running", expanded=False)


def chat_page(model, options):
    st.title("Insurance rating assistant")
    st.caption("Ask about rating rules, factors, and ratebooks in your local knowledge base.")
    turns = STATE.conversations.get(STATE.chat_id, [])
    if not turns and STATE.chat_job is None:
        with st.container(border=True):
            st.markdown("#### Start with a rating question")
            st.write("Include the state, effective date, and line of business when they affect the answer.")
            st.caption("Example: How is the minimum premium applied for a Texas policy effective July 1?")
    for turn in turns:
        show_turn(turn)
    if STATE.chat_job is not None:
        stream_answer()
    if not model and STATE.health_job is None:
        st.info("Start Ollama, pull a local chat model, and refresh connections.")
    question = st.chat_input("Ask a question about insurance rating…", max_chars=4000,
                             disabled=STATE.chat_job is not None or not model, key="question")
    if question and question.strip():
        turn = {"id": str(uuid4()), "question": question.strip(), "model": model}
        history = [item for item in turns if not item["result"].get("failed")
                   and FAILURE_PREFIX not in item["result"]["answer"]][-20:]
        job = submit(answer_question, STATE.chat_id, turn.copy(), history, options)
        STATE.chat_job = {**job, "turn": turn, "chat_id": STATE.chat_id,
                          "status": "Connecting to the agent…", "text": ""}
        st.rerun()


def documents_page(folder):
    st.title("Browse documents")
    st.caption("Inspect the indexed files and their stored excerpts.")
    try:
        files = browse_files(folder)
        if not files:
            st.info("No documents are indexed for this folder.")
            return
        labels = {path: f"{path} ({count} chunks)" for path, count in files}
        path = st.selectbox("Indexed file", list(labels), format_func=labels.__getitem__, key="browse_file")
        chunk_count = dict(files)[path]
        if not chunk_count:
            st.info("This file has no text chunks to preview.")
            return
        page = st.number_input("Chunk page", 1, (chunk_count + 19) // 20, 1, key=f"page-{path}")
        rows = browse_chunks(path, (page - 1) * 20)[:20]
        if not rows:
            st.info("No chunks are available on this page.")
            return
        selected = st.selectbox("Chunk", range(len(rows)), format_func=lambda i: f"{rows[i][3]} · #{rows[i][0]}",
                                key=f"chunk-{path}-{page}")
        _, file, path, location, content = rows[selected]
        with st.container(border=True):
            show_source({"file": file, "path": path, "location": location, "content": content})
    except psycopg.Error:
        st.warning("The document index is unavailable. Check PostgreSQL and refresh the connection.")


def main():
    st.set_page_config(page_title="Insurance rating assistant", page_icon=":material/library_books:",
                       layout="centered", initial_sidebar_state="expanded")
    initialize()
    model, options = sidebar()
    if STATE.page == "Browse documents":
        documents_page(options["folder"])
    else:
        chat_page(model, options)


if __name__ == "__main__":
    main()
