import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from mcp.types import CallToolResult, Tool

from agent import AgentError, INDEX_WARNING, InsuranceAgent, NO_EVIDENCE, Ollama, open_agent
from evaluate_agent import evaluate, grounding_checks, load_cases

SEARCH = Tool(name="search_documents", inputSchema={
    "type": "object", "properties": {"query": {"type": "string"}, "folder": {"type": "string"}},
    "required": ["query"],
})
HIT = {"file": "guide.pdf", "path": "rating_docs/guide.pdf",
       "location": "page 2", "content": "Minimum premium is $125."}


def call(query="minimum", **extra):
    return {"tool_calls": [{"function": {
        "name": "search_documents", "arguments": {"query": query, **extra},
    }}]}


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def make_agent(self):
        session = MagicMock()
        session.search_result = {"results": [HIT], "grounded": True}
        session.index_status = {"total_chunks": 1, "indexing_in_progress": False}
        session.call_tool = AsyncMock(side_effect=lambda name, *args, **kwargs: CallToolResult(
            content=[], structuredContent=session.index_status if name == "get_index_status" else session.search_result,
        ))
        ollama = MagicMock()
        ollama.chat = AsyncMock()
        return InsuranceAgent(session, [SEARCH], ollama), session, ollama.chat

    async def test_tool_loop_and_cited_sources(self):
        agent, session, chat = self.make_agent()
        chat.side_effect = [call(folder="rating_docs"), {"content": "Ready"},
                            {"content": "The minimum premium is $125 [S1] (guide.pdf, page 2)."}]
        result = await agent.answer("What is the minimum premium?")
        self.assertEqual(session.call_tool.await_count, 2)
        self.assertEqual(result["status"], "GROUNDED")
        self.assertEqual(session.call_tool.await_args.args, ("search_documents", {
            "query": "minimum", "folder": "rating_docs",
        }))
        self.assertEqual(agent.definitions[0]["function"]["parameters"], SEARCH.inputSchema)
        self.assertEqual(result["sources"][0]["location"], "page 2")
        self.assertEqual(result["tool_calls"][0]["status"], "ok")
        self.assertIn('"source_id": "S1"', chat.await_args.args[0][-2]["content"])

    async def test_workspace_settings_and_progress_apply_to_execution(self):
        _, session, chat = self.make_agent()
        ollama = MagicMock(chat=chat)
        chat.side_effect = [call(folder="rating_docs"), {"content": "Factor [S1]"}]
        agent = InsuranceAgent(session, [SEARCH], ollama, folder="ratebooks", top_k=2, max_rounds=1)
        progress = []
        result = await agent.answer("Factor?", on_progress=progress.append)
        self.assertEqual(session.call_tool.await_args.args[1], {
            "query": "minimum", "folder": "ratebooks", "k": 2,
        })
        self.assertIn("Searching ratebooks…", progress)
        self.assertEqual(result["status"], "GROUNDED")
        self.assertEqual(result["sources"][0]["content"], HIT["content"])

    async def test_malformed_call_retried_once(self):
        agent, session, chat = self.make_agent()
        chat.side_effect = [call(query=7), call(), {"content": "done"}, {"content": "$125 [S1]"}]
        result = await agent.answer("Minimum?")
        self.assertEqual([step["status"] for step in result["tool_calls"]], ["malformed", "ok"])
        self.assertEqual(session.call_tool.await_count, 2)
        chat.reset_mock()
        chat.side_effect = [call(query=7)] * 2
        result = await agent.answer("Again?")
        self.assertEqual(chat.await_count, 2)
        self.assertEqual(result["status"], "NOT_FOUND")

    async def test_hard_limit_streams_answer_and_notice(self):
        agent, session, chat = self.make_agent()

        async def respond(messages, tools=None, on_token=None):
            if tools:
                return call()
            return {"content": "$125 [S1]"}

        chat.side_effect = respond
        tokens = []
        result = await agent.answer("Minimum?", tokens.append)
        self.assertEqual(session.call_tool.await_count, 7)
        self.assertEqual(result["status"], "GROUNDED")
        self.assertEqual("".join(tokens), result["answer"])
        self.assertEqual(len(result["sources"]), 1)

    async def test_clarification_and_bounded_memory(self):
        agent, _, chat = self.make_agent()
        agent.memory = agent.memory.__class__(maxlen=1)
        snapshots = []

        async def respond(messages, tools=None, on_token=None):
            snapshots.append(list(messages))
            return {"content": "Which state?"}

        chat.side_effect = respond
        agent.memory.append(("Florida", "Check the minimum."))
        self.assertEqual((await agent.answer("What is the rate?"))["answer"], NO_EVIDENCE)
        await agent.answer("Florida")
        await agent.answer("Effective in June")
        self.assertIn({"role": "user", "content": "Florida"}, snapshots[-1])
        self.assertNotIn({"role": "user", "content": "What is the rate?"}, snapshots[-1])

    async def test_empty_results_and_ollama_failure(self):
        agent, session, chat = self.make_agent()
        session.search_result = {"results": [HIT], "grounded": False}
        chat.side_effect = [call(), {"content": "The invented rate is 45."}]
        result = await agent.answer("Minimum?")
        self.assertEqual(result["answer"], NO_EVIDENCE)
        self.assertEqual(result["status"], "NOT_FOUND")
        self.assertEqual(result["searched"], ["minimum"])
        self.assertNotIn(HIT["content"], chat.await_args.args[0][-1]["content"])
        self.assertEqual(result["tool_calls"][0]["status"], "empty")
        chat.side_effect = AgentError("Ollama is not running.")
        self.assertIn("Ollama is not running", (await agent.answer("Minimum?"))["answer"])

    async def test_empty_index_warns_and_skips_model_even_in_general_mode(self):
        agent, session, chat = self.make_agent()
        session.index_status = {"total_chunks": 0, "indexing_in_progress": True}
        result = await agent.answer("Minimum?", mode="GENERAL")
        self.assertEqual(result["status"], "NO_INDEX")
        self.assertEqual(result["warnings"], [INDEX_WARNING])
        chat.assert_not_awaited()

    async def test_general_answer_is_labeled_and_uses_no_search(self):
        agent, session, chat = self.make_agent()
        chat.return_value = {"content": "A deductible is the amount the insured pays first."}
        result = await agent.answer("What is a deductible?", mode="GENERAL")
        self.assertEqual(result["status"], "GENERAL_KNOWLEDGE")
        self.assertTrue(result["answer"].startswith("Not from your documents:"))
        self.assertEqual(result["sources"], [])
        session.call_tool.assert_awaited_once()

    async def test_calculate_blocks_untraceable_operands(self):
        agent, session, _ = self.make_agent()
        trace = []
        result = await agent.execute("calculate", {"expression": "2*999"}, {}, trace, "Use 2.", set())
        self.assertIn("Calculation operands", result["content"])
        session.call_tool.assert_not_awaited()

    async def test_grounding_evaluation_fixtures(self):
        report = await grounding_checks()
        self.assertEqual(report["accuracy"], 1)
        self.assertEqual(report["correct_not_found_rate"], 1)

    async def test_opens_actual_stdio_server_and_uses_discovered_tools(self):
        from agent import ROOT

        def handler(request):
            body = json.loads(request.content)
            if body["messages"][-1]["role"] != "tool":
                self.assertIn("calculate", {tool["function"]["name"] for tool in body["tools"]})
                message = {"content": "", "tool_calls": [{"function": {
                    "name": "calculate", "arguments": {"expression": "2+2"},
                }}]}
            else:
                result = json.loads(body["messages"][-1]["content"])
                self.assertEqual(result["result"], 4)
                message = {"content": "No document result."}
            return httpx.Response(200, json={"message": message})

        client_type = httpx.AsyncClient
        transport = httpx.MockTransport(handler)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("mcp_server.py", "db.py", "search.py", "calculator.py", "table_rows.py"):
                (root / name).write_bytes((ROOT / name).read_bytes())
            with patch("agent.ROOT", root), patch("agent.configure_logging"), patch(
                "agent.httpx.AsyncClient", side_effect=lambda **kwargs: client_type(transport=transport, **kwargs),
            ):
                async with open_agent(model="qwen3:8b") as agent:
                    original = agent.session.call_tool
                    async def call_tool(name, args, **kwargs):
                        if name == "get_index_status":
                            return CallToolResult(content=[], structuredContent={"total_chunks": 1})
                        return await original(name, args, **kwargs)
                    with patch.object(agent.session, "call_tool", side_effect=call_tool):
                        result = await agent.answer("What is 2 plus 2?")
            self.assertEqual(result["tool_calls"][0]["name"], "calculate")
            self.assertEqual(result["tool_calls"][0]["status"], "ok")

    async def test_local_http_stream_and_missing_model(self):
        def handler(request):
            payload = json.loads(request.content)
            if payload["model"] == "missing":
                return httpx.Response(404)
            self.assertTrue(payload["stream"])
            return httpx.Response(200, text='{"message":{"content":"one "},"done":false}\n'
                                           '{"message":{"content":"two"},"done":true}\n')

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            tokens = []
            ollama = Ollama(client, "http://localhost:11434", "qwen3:8b")
            result = await ollama.chat([], on_token=tokens.append)
            self.assertEqual(tokens, ["one ", "two"])
            self.assertEqual(result["content"], "one two")
            with self.assertRaisesRegex(AgentError, "ollama pull missing"):
                await Ollama(client, "http://localhost", "missing").chat([])
            with self.assertRaisesRegex(AgentError, "loopback"):
                Ollama(client, "https://ollama.com", "qwen3:8b")

    async def test_csv_evaluation_and_failure_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "eval.csv"
            path.write_text("question,expected_answer\nMinimum?,$125\nOther?,100\n", encoding="utf-8")
            cases = load_cases(path)
        agent = MagicMock()
        agent.answer = AsyncMock(side_effect=[
            {"answer": "$125 [S1]", "tool_calls": [{"status": "ok", "result_summary": "1 item"}]},
            {"answer": "Agent error: unavailable", "tool_calls": [{"status": "error", "result_summary": "Unavailable"}]},
        ])
        report = await evaluate(agent, cases)
        self.assertEqual(report["accuracy"], 0.5)
        self.assertEqual(report["total_tool_calls"], 2)
        self.assertEqual(report["tool_failures"], 1)
        self.assertEqual(report["failed_cases"], 1)
