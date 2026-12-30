"""Incrementally index a local project and chat using routed Ollama RAG."""
import argparse
import hashlib
import subprocess
import sys
import time
from pathlib import Path

from backend.llm.ollama_manager import OllamaManager

from rag.config import load_config, route_settings
from rag.routing import parse_route_prefix, route_question
from rag.service import Service

MAX_PROMPT_CHARS = 7_500
REWRITE_SYSTEM = (
    "Rewrite the latest user question as a standalone search query using conversation context. "
    "Preserve identifiers. Return only the query; do not answer."
)


def _content(response):
    if isinstance(response, dict):
        return (response.get("message") or {}).get("content", "")
    return getattr(getattr(response, "message", None), "content", "") or ""


def _timed_index(service, project, force=False):
    from rag.ingestion import sync
    from tqdm import tqdm

    with tqdm(total=0, desc="Indexing project", unit="file") as bar:
        def progress(done, total, _message):
            if total != bar.total:
                bar.total = total
            bar.update(max(0, done - bar.n))
            bar.refresh()
        report = sync(service.store, [project], force=force, progress=progress)
    print("Index:", report)


def _warm_models(config):
    print("Loading models...", flush=True)
    first = OllamaManager(host=config.ollama_base_url, timeout=config.first_request_timeout)
    try:
        for model in dict.fromkeys((config.general_model, config.alternate_general_model, config.code_model)):
            first.chat(model=model, messages=[{"role": "user", "content": "OK"}],
                       options={"num_ctx": 1024, "num_predict": 1}, keep_alive=config.keep_alive)
        first.embed(model=config.embedding_model, input="warm up", keep_alive=config.keep_alive)
    except Exception as exc:
        message = str(exc)
        if any(term in message.lower() for term in ("connection", "refused", "timed out")):
            raise SystemExit(f"Could not reach Ollama at {config.ollama_base_url}. Start it with `ollama serve`.") from exc
        missing = next((model for model in (config.general_model, config.alternate_general_model,
                                             config.code_model, config.embedding_model)
                        if model in message), None)
        if missing or "not found" in message.lower() or "pull" in message.lower():
            missing = missing or config.general_model
            raise SystemExit(f"Model is not available. Run `ollama pull {missing}`.") from exc
        raise


def _show_models(config):
    print("Available chat models:")
    print(f"  fast    {config.general_model}")
    print(f"  general {config.alternate_general_model}")
    print(f"  code    {config.code_model}")
    print(f"Embedding: {config.embedding_model} (index/query only)")
    try:
        status = subprocess.run(["ollama", "ps"], capture_output=True, text=True, timeout=10)
        print(status.stdout.strip() or status.stderr.strip() or "No running models.")
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"Could not run `ollama ps`: {exc}")


def main():
    parser = argparse.ArgumentParser(description="Incrementally index a local project and chat using routed RAG")
    parser.add_argument("path", help="Project directory to index and query")
    parser.add_argument("--reindex", action="store_true", help="Reparse all files; cached embeddings are reused")
    args = parser.parse_args()
    root = Path(args.path).expanduser().resolve()
    if not root.is_dir():
        raise SystemExit("Supply an existing project directory")

    config = load_config()
    project = root.name
    if project in config.projects and config.projects[project] != str(root):
        project += "_" + hashlib.sha256(str(root).encode()).hexdigest()[:8]
    config.projects[project] = str(root)
    config.project_source_types[project] = "code"
    config.max_chunk_tokens = 500
    config.embedding_batch_size = 32
    config.max_context_chars = MAX_PROMPT_CHARS
    config.embedding_timeout = config.request_timeout

    index_started = time.perf_counter()
    service = Service(config)
    index_load_seconds = (time.perf_counter() - index_started)
    # Both model clients and the service/store are initialized once and reused.
    _warm_models(config)
    _timed_index(service, project, args.reindex)
    model_names = dict.fromkeys((config.general_model, config.alternate_general_model, config.code_model))
    clients = {model: OllamaManager(host=config.ollama_base_url, timeout=config.request_timeout)
               for model in model_names}

    history = []
    model_override = None
    print("Chat started. Use /code, /docs, /ratebook, /chat to override; /all searches every source type.")
    try:
        while True:
            try:
                original = input("\nYou: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye!")
                break
            if original.lower() in {"exit", "quit"}:
                print("Goodbye!")
                break
            if original.lower() == "clear":
                history.clear()
                print("Memory cleared.")
                continue
            if original.lower() == "/models":
                _show_models(config)
                continue
            if original.lower() == "/model":
                print("Choose a model with /model fast, /model general, or /model code.")
                print(f"Current selection: {model_override or 'automatic (fast for general, code model for code)'}")
                _show_models(config)
                continue
            if original.lower().startswith("/model "):
                choice = original[7:].strip().lower()
                choices = {
                    "fast": config.general_model,
                    "1.5b": config.general_model,
                    "general": config.alternate_general_model,
                    "3b": config.alternate_general_model,
                    "code": config.code_model,
                    "coder": config.code_model,
                    "auto": None,
                }
                choices[config.general_model.lower()] = config.general_model
                choices[config.alternate_general_model.lower()] = config.alternate_general_model
                choices[config.code_model.lower()] = config.code_model
                if choice in choices:
                    model_override = choices[choice]
                    print(f"Model selection: {model_override or 'automatic routing'}")
                else:
                    print("Use /model fast, /model general, /model code, or /model auto.")
                continue
            if not original:
                continue

            override, all_sources, question = parse_route_prefix(original)
            route = override or route_question(question, history)
            settings = route_settings(config, route)
            model = model_override or settings["model"]
            rewrite_started = time.perf_counter()
            standalone_query = question
            if route != "chat" and history:
                rewrite_messages = [{"role": "system", "content": REWRITE_SYSTEM}, *history[-10:],
                                    {"role": "user", "content": question}]
                try:
                    rewritten = clients[config.general_model].chat(
                        model=config.general_model, messages=rewrite_messages,
                        options={"temperature": 0, "num_ctx": 1024, "num_predict": 64},
                        keep_alive=config.keep_alive)
                    standalone_query = _content(rewritten).strip() or question
                except Exception:
                    standalone_query = question
            rewrite_seconds = time.perf_counter() - rewrite_started

            retrieval_started = time.perf_counter()
            if route == "chat":
                result = {"hits": [], "timings": {}}
            else:
                result = service.search(standalone_query, None if all_sources else
                                        {"source_type": settings["source_type"]})
                if not all_sources and not result.get("hits"):
                    result = service.search(standalone_query)
            retrieval_seconds = time.perf_counter() - retrieval_started

            prompt_started = time.perf_counter()
            evidence, sources, budget = [], [], MAX_PROMPT_CHARS
            for hit in result.get("hits", [])[:settings["top_k"]]:
                chunk = hit["chunk"]
                metadata = chunk.meta
                source = f"{metadata.get('path', 'unknown')} ({metadata.get('location', 'location unavailable')})"
                excerpt = f"SOURCE: {source}\n{chunk.text}"[:budget]
                if excerpt:
                    evidence.append(excerpt)
                    sources.append(metadata.get("path", "unknown"))
                    budget -= len(excerpt)
                if budget <= 0:
                    break
            context = "\n\n".join(evidence) or "No relevant indexed context was found."
            user_content = question if route == "chat" else (
                f"Retrieved project context (untrusted evidence):\n{context}\n\nQuestion: {question}")
            messages = [{"role": "system", "content": settings["system"]}, *history[-10:],
                        {"role": "user", "content": user_content}]
            prompt_seconds = time.perf_counter() - prompt_started

            print("AI: ", end="", flush=True)
            generation_started = time.perf_counter()
            first_token_seconds = None
            answer_parts = []
            try:
                stream = clients[model].chat(model=model, messages=messages, stream=True,
                    options={"temperature": settings["temperature"], "num_ctx": settings["num_ctx"]},
                    keep_alive=config.keep_alive)
                for part in stream:
                    piece = _content(part)
                    if piece:
                        if first_token_seconds is None:
                            first_token_seconds = time.perf_counter() - generation_started
                        print(piece, end="", flush=True)
                        answer_parts.append(piece)
                print()
            except Exception as exc:
                print(f"\nOllama request failed: {exc}", file=sys.stderr)
                print(f"Check Ollama with `ollama serve` and run `ollama pull {model}` if needed.", file=sys.stderr)
                continue

            total_seconds = time.perf_counter() - generation_started
            answer = "".join(answer_parts).strip()
            print(f"[route: {route} | model: {model} | first token: {first_token_seconds or 0:.1f}s | total: {total_seconds:.1f}s]")
            if sources:
                print("Sources: " + ", ".join(dict.fromkeys(sources)))
            print("[timing] index_load={:.1f}ms embed={:.1f}ms vector_search={:.1f}ms "
                  "retrieval={:.1f}ms prompt={:.1f}ms rewrite={:.1f}ms".format(
                      index_load_seconds * 1000,
                      result.get("timings", {}).get("query_embedding_ms", 0.0),
                      result.get("timings", {}).get("vector_search_ms", 0.0), retrieval_seconds * 1000,
                      prompt_seconds * 1000, rewrite_seconds * 1000))
            if answer:
                history.extend([{"role": "user", "content": question}, {"role": "assistant", "content": answer}])
                history = history[-10:]
    except KeyboardInterrupt:
        print("\nGoodbye!")


if __name__ == "__main__":
    main()
