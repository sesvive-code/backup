import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier
from unittest.mock import MagicMock, patch

import numpy as np
import requests
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp.exceptions import ToolError
from openpyxl import Workbook

import mcp_server
import search
import db
import rag_index_pg


class ToolTests(unittest.TestCase):
    def test_database_connections_default_to_read_only(self):
        with patch.object(db.psycopg, "connect") as connect:
            db.connect()
            settings = connect.call_args.kwargs
        self.assertFalse(settings["autocommit"])
        self.assertIn("default_transaction_read_only=on", settings["options"])

    def test_shared_embeddings_use_the_configured_model_and_prefix(self):
        with patch.dict("os.environ", {"OLLAMA_URL": "http://localhost:11434/", "OLLAMA_EMBED_MODEL": "example"}):
            with patch.object(search.requests, "post") as post:
                post.return_value.json.return_value = {"embeddings": [[0.5] * 768]}
                vector, = search.embed(["sample"])
                self.assertEqual(vector.shape, (768,))
                self.assertEqual(post.call_args.args, ("http://localhost:11434/api/embed",))
                self.assertEqual(post.call_args.kwargs["json"], {
                    "model": "example", "input": ["search_document: sample"],
                })

    def test_search_uses_both_rankings_and_caps_k(self):
        records = [(i, "rates.xlsx", "ratebooks/rates.xlsx", "sheet 'Rates' rows 1-20", str(i))
                   for i in range(1, 26)]
        with patch.object(search, "connect") as connect, patch.object(
            search, "embed", return_value=[np.zeros(768, dtype=np.float32)]
        ) as embed, patch.object(search, "register_vector"):
            conn = connect.return_value.__enter__.return_value
            conn.execute.side_effect = [
                MagicMock(**{"fetchone.return_value": (True,)}),
                MagicMock(**{"fetchone.return_value": (True,)}),
                MagicMock(**{"fetchone.return_value": (True,)}),
                MagicMock(**{"fetchall.return_value": [(*record, 0.5) for record in records]}),
                MagicMock(**{"fetchall.return_value": [(*records[1], 1)]}),
            ]
            result = mcp_server.search_documents("base rate", "ratebooks", 99)
        embed.assert_called_once_with(["base rate"], "search_query: ")
        self.assertTrue(result["grounded"])
        self.assertEqual(result["best_vector_similarity"], 0.5)
        self.assertEqual(result["keyword_match_count"], 1)
        hits = result["results"]
        self.assertEqual(len(hits), 20)
        self.assertEqual(hits[0]["chunk_id"], 2)
        self.assertAlmostEqual(hits[0]["score"], 1 / 61 + 1 / 62)
        self.assertIn('"ratebook_chunks"', conn.execute.call_args_list[3].args[0].as_string())
        self.assertEqual(conn.execute.call_args_list[4].args[1], (
            "base | rate", "ratebooks", "ratebooks", "base | rate", 30,
        ))

    def test_search_validation_and_ollama_error(self):
        with self.assertRaisesRegex(ToolError, "Folder"):
            mcp_server.search_documents("rates", "../../")
        with self.assertRaisesRegex(ToolError, "positive integer"):
            mcp_server.search_documents("rates", k=0)
        with patch.dict("os.environ", {"OLLAMA_URL": "http://localhost:11434", "OLLAMA_EMBED_MODEL": "example"}):
            with patch.object(search.requests, "post", side_effect=requests.ConnectionError), patch.object(
                search, "connect"
            ), patch.object(search, "has_chunks", return_value=True), patch.object(search, "register_vector"):
                with self.assertRaisesRegex(ToolError, "Ollama is not running"):
                    mcp_server.search_documents("rates")

    def test_get_chunk_and_missing_chunk(self):
        with patch.object(mcp_server, "connect") as connect, patch.object(mcp_server, "has_chunks", return_value=True):
            conn = connect.return_value.__enter__.return_value
            conn.execute.return_value.fetchone.side_effect = [
                (True,),
                (42, "key", "rating_docs", "guide.pdf", "rating_docs/guide.pdf", "pdf", "page 2", "complete"),
                (True,),
                None,
            ]
            hit = mcp_server.get_chunk(42)
            self.assertEqual(hit["content"], "complete")
            self.assertEqual(hit["location"], "page 2")
            with self.assertRaisesRegex(ToolError, "not found"):
                mcp_server.get_chunk(111)
            self.assertEqual(conn.execute.call_args.args[1], (111, None, None))
        with self.assertRaisesRegex(ToolError, "positive"):
            mcp_server.get_chunk(-5)

    def test_list_files_includes_empty_documents(self):
        with patch.object(mcp_server, "connect") as connect, patch.object(mcp_server, "has_chunks", return_value=True):
            conn = connect.return_value.__enter__.return_value
            conn.execute.return_value.fetchall.return_value = [("rating_docs/guide.PDF", 0)]
            result = mcp_server.list_files("rating_docs")
            self.assertIn('LEFT JOIN "rating_doc_chunks"', conn.execute.call_args.args[0].as_string())
            self.assertEqual(conn.execute.call_args.args[1][-2:], ("rating_docs", "rating_docs"))
        self.assertEqual(result, [{"file": "guide.PDF", "path": "rating_docs/guide.PDF",
                                  "folder": "rating_docs", "type": "pdf", "chunk_count": 0}])
        with self.assertRaisesRegex(ToolError, "Folder"):
            mcp_server.list_files("other")

    def test_get_table_rows_preserves_cell_positions_and_validates_source(self):
        with tempfile.TemporaryDirectory() as directory, patch("table_rows.DATA_DIR", Path(directory)):
            path = Path(directory) / "ratebooks" / "rates.xlsx"
            path.parent.mkdir()
            workbook = Workbook()
            worksheet = workbook.active
            worksheet.title = "Rates"
            worksheet.append(["Region", "Note", "Factor"])
            worksheet.append(["West", None, 1.25])
            worksheet.append([None, None, None])
            worksheet.append(["East", "", 2])
            workbook.save(path)
            workbook.close()
            stat = path.stat()
            record = ("ratebooks/rates.xlsx", stat.st_mtime, stat.st_size)
            with patch.object(mcp_server, "connect") as connect, patch.object(mcp_server, "has_chunks", return_value=True):
                conn = connect.return_value.__enter__.return_value
                result = conn.execute.return_value.fetchall
                result.return_value = [record]
                hit = mcp_server.get_table_rows("rates.xlsx", "Rates", 1, 2)
                self.assertEqual(hit["rows"], [{"row": 1, "cells": ["West", None, 1.25]},
                                               {"row": 2, "cells": [None, None, None]}])
                self.assertEqual(path.stat().st_mtime, stat.st_mtime)
                result.return_value = [record, ("rating_docs/rates.xlsx", *record[1:])]
                with self.assertRaisesRegex(ToolError, "Multiple"):
                    mcp_server.get_table_rows("rates.xlsx", "Rates", 1, 2)
                result.return_value = [(record[0], stat.st_mtime - 1, stat.st_size)]
                with self.assertRaisesRegex(ToolError, "changed"):
                    mcp_server.get_table_rows("rates.xlsx", "Rates", 1, 2)
                result.return_value = [("ratebooks/../rates.xlsx", *record[1:])]
                with self.assertRaisesRegex(ToolError, "Invalid indexed"):
                    mcp_server.get_table_rows("rates.xlsx", "Rates", 1, 2)
        with self.assertRaisesRegex(ToolError, "inclusive range"):
            mcp_server.get_table_rows("rates.xlsx", "Rates", 2, 1)

    def test_calculate_restricted_arithmetic(self):
        expression = "round((125 + 5) * 1.1 / 3, 2) - 2**3 + 7 % 4"
        self.assertEqual(mcp_server.calculate(expression), {"expression": expression, "result": 42.67})
        for rejected in ("abs(3)", "4//2", "__import__('os')", "True", "1/0", "2**1000", "1j"):
            with self.subTest(rejected=rejected), self.assertRaises(ToolError):
                mcp_server.calculate(rejected)

    def test_empty_index_short_circuits_all_document_tools(self):
        with patch.object(search, "connect"), patch.object(search, "has_chunks", return_value=False), patch.object(
            search, "embed"
        ) as embed, patch.object(mcp_server, "connect"), patch.object(mcp_server, "has_chunks", return_value=False):
            for response in (mcp_server.search_documents("unrelated"), mcp_server.get_chunk(1),
                             mcp_server.list_files(), mcp_server.get_table_rows("file.xlsx", "Rates", 1, 1)):
                self.assertEqual(response, db.INDEX_EMPTY)
            embed.assert_not_called()

    def test_partial_index_counts_and_active_lock(self):
        conn = MagicMock()
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        conn.execute.side_effect = [
            MagicMock(**{"fetchall.return_value": [(db.INDEX_WORKER_LOCKS["ratebooks"],)]}),
            MagicMock(**{"fetchone.return_value": (True,)}),
            MagicMock(**{"fetchall.return_value": [("ratebooks", 7)]}),
            MagicMock(**{"fetchall.return_value": [("ratebooks", 2, now)]}),
        ]
        status = db.read_index_status(conn)
        self.assertEqual(status["total_chunks"], 7)
        self.assertEqual(status["total_files"], 2)
        self.assertEqual(status["per_folder_counts"]["rating_docs"], {"chunks": 0, "files": 0})
        self.assertEqual(status["last_indexed_at"], now.isoformat())
        self.assertTrue(status["indexing_in_progress"])
        self.assertTrue(status["healthy"])

    def test_worker_status_is_independent_by_folder(self):
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [(db.INDEX_WORKER_LOCKS["rating_docs"],)]
        self.assertEqual(db.active_index_workers(conn), {"ratebooks": False, "rating_docs": True})

    def test_both_index_workers_start_concurrently(self):
        barrier = Barrier(2, timeout=5)

        def wait_for_other_worker(folder):
            barrier.wait()

        with patch.object(rag_index_pg, "run_index_worker", side_effect=wait_for_other_worker) as worker:
            rag_index_pg.run_index_workers()
        self.assertCountEqual([call.args[0] for call in worker.call_args_list], db.FOLDERS)

    def test_worker_acquires_only_its_folder_lock_and_records_failure(self):
        with patch.object(rag_index_pg, "connect") as connect, patch.object(
            rag_index_pg, "register_vector"
        ), patch.object(rag_index_pg, "index", return_value=["rating_docs/example.pdf"]) as index:
            conn = connect.return_value.__enter__.return_value
            conn.execute.return_value.fetchone.return_value = (True,)
            rag_index_pg.run_index_worker("rating_docs")
        index.assert_called_once_with(conn, ("rating_docs",))
        self.assertEqual(conn.execute.call_args_list[0].args[1], (db.INDEX_WORKER_LOCKS["rating_docs"],))
        state, failures, folder = conn.execute.call_args.args[1]
        self.assertEqual((state, failures.obj, folder), ("failed", ["rating_docs/example.pdf"], "rating_docs"))

    def test_irrelevant_vector_hit_does_not_ground_search(self):
        with patch.object(search, "connect") as connect, patch.object(search, "has_chunks", return_value=True), patch.object(
            search, "embed", return_value=[np.zeros(768)]
        ), patch.object(search, "register_vector"), patch.dict("os.environ", {"MIN_SIMILARITY": "0.55"}):
            conn = connect.return_value.__enter__.return_value
            conn.execute.side_effect = [
                MagicMock(**{"fetchone.return_value": (True,)}),
                MagicMock(**{"fetchall.return_value": [(1, "rates.xlsx", "ratebooks/rates.xlsx", "sheet Rates", "x", 0.7)]}),
                MagicMock(**{"fetchall.return_value": []}),
            ]
            result = search.hybrid_search("unrelated")
        self.assertFalse(result["grounded"])
        self.assertFalse(result["results"][0]["grounded"])
        self.assertEqual(result["keyword_match_count"], 0)
        self.assertAlmostEqual(result["best_vector_similarity"], 0.3)

    def test_audit_records_success_and_invalid_calls(self):
        async def call_tools():
            await mcp_server.mcp.call_tool("calculate", {"expression": "2+2"})
            with self.assertRaises(ToolError):
                await mcp_server.mcp.call_tool("calculate", {"expression": "bad()"})

        with self.assertLogs(mcp_server.audit, level="INFO") as audit:
            asyncio.run(call_tools())
        events = [json.loads(event.getMessage()) for event in audit.records]
        self.assertEqual([event["tool"] for event in events], ["calculate"] * 2)
        self.assertEqual(events[1]["arguments"], {"expression": "bad()"})
        self.assertGreaterEqual(events[1]["duration_ms"], 0)

    def test_stdio_client_lists_and_calls_tools(self):
        async def check():
            # Copy the entry point so the subprocess audit log stays in a temporary directory.
            import shutil
            server_path = Path(mcp_server.__file__).resolve()
            with tempfile.TemporaryDirectory() as directory:
                temporary = Path(directory)
                for name in ("mcp_server.py", "db.py", "search.py", "calculator.py", "table_rows.py"):
                    shutil.copyfile(server_path.with_name(name), temporary / name)
                params = StdioServerParameters(command=sys.executable, args=[str(temporary / server_path.name)])
                async with stdio_client(params) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        tools = await session.list_tools()
                        self.assertEqual({tool.name for tool in tools.tools}, {
                            "search_documents", "get_chunk", "get_table_rows", "list_files", "calculate", "get_index_status",
                        })
                        result = await session.call_tool("calculate", {"expression": "2**3"})
                        self.assertFalse(result.isError)
                        self.assertEqual(result.structuredContent["result"], 8)
                        invalid = await session.call_tool("calculate", {"expression": "2**101"})
                        self.assertTrue(invalid.isError)
                records = (temporary / "mcp_calls.log").read_text(encoding="utf-8").splitlines()
                self.assertEqual(len(records), 2)
                self.assertEqual(json.loads(records[0])["call"]["arguments"], {"expression": "2**3"})

        asyncio.run(asyncio.wait_for(check(), timeout=90))
