import unittest
from concurrent.futures import Future
from pathlib import Path
from queue import SimpleQueue
from unittest.mock import MagicMock, patch

try:
    from streamlit.testing.v1 import AppTest
except ModuleNotFoundError as exc:
    if exc.name != "streamlit":
        raise
    raise unittest.SkipTest("Install requirements-ui.txt to run the Streamlit tests.") from exc

import workspace_db
import workspace_jobs

APP = Path(__file__).resolve().parents[1] / "app.py"
HEALTH = {"postgres": True, "ollama": True, "mcp": True, "history": True, "models": ["qwen3:8b"]}
SOURCE = {
    "id": "S1", "file": "rates.xlsx", "path": "ratebooks/rates.xlsx",
    "location": "sheet 'Rates' rows 1-1", "rows": [{"row": 1, "cells": ["Texas", 1.25]}],
}


def completed(value):
    future = Future()
    future.set_result(value)
    return {"future": future, "events": SimpleQueue()}


class WorkspaceTests(unittest.TestCase):
    def test_storage_groups_chat_and_turn_in_one_transaction(self):
        turn = {"id": "ea8376f5-af3a-4fa0-9b9a-a14fe4bfa6c6", "model": "qwen3:8b",
                "question": "  What is the factor? ", "result": {"answer": "1.25"}}
        with patch.object(workspace_db, "history_connection") as connect:
            conn = connect.return_value.__enter__.return_value
            workspace_db.save_turn("592fe73a-3afe-4f14-898e-4cfb13afdb5a", turn)
            self.assertEqual(conn.execute.call_count, 2)
            self.assertEqual(conn.execute.call_args_list[0].args[1][1], "What is the factor?")
            self.assertIn("ON CONFLICT", conn.execute.call_args_list[1].args[0])
            workspace_db.save_feedback(turn["id"], -1)
            self.assertEqual(conn.execute.call_args.args[1][1], -1)

    def test_sidebar_chat_and_document_table(self):
        recorded = []
        turn_result = {
            "answer": "The factor is 1.25 [S1].", "sources": [SOURCE], "tool_calls": [
                {"name": "get_table_rows", "args": {"file": "rates.xlsx"},
                 "result_summary": "1 row", "duration_ms": 15, "status": "ok"},
            ],
        }

        def submit(function, *args):
            if function is workspace_jobs.check_connections:
                return completed(HEALTH)
            if function is workspace_jobs.answer_question:
                _, turn, _, options = args
                recorded.append(options)
                return completed({**turn, "result": turn_result, "saved": True})
            if function is workspace_jobs.reindex:
                job = completed(None)
                job["events"].put(("line", "Done. New/updated: 1"))
                return job
            raise AssertionError(function)

        with patch.object(workspace_jobs, "submit", side_effect=submit), patch.object(
            workspace_db, "list_chats", return_value=[]
        ), patch.object(workspace_db, "browse_files", return_value=[("ratebooks/rates.xlsx", 1)]), patch.object(
            workspace_db, "browse_chunks", return_value=[(
                1, "rates.xlsx", "ratebooks/rates.xlsx", "sheet 'Rates' rows 1-1",
                "[source]\nState: Texas | Factor: 1.25",
            )]
        ), patch.object(workspace_db, "save_feedback") as vote:
            app = AppTest.from_file(str(APP), default_timeout=12).run()
            self.assertFalse(app.exception)
            app.selectbox(key="folder").set_value("ratebooks").run()
            self.assertEqual(app.selectbox(key="chat_model").value, "qwen3:8b")
            app.chat_input(key="question").set_value("What is the factor?").run()
            self.assertFalse(app.exception)
            self.assertEqual(recorded[0], {"folder": "ratebooks", "top_k": 5, "max_rounds": 6})
            self.assertEqual(len(app.dataframe), 1)
            self.assertTrue(any(item.label.startswith("Agent steps") for item in app.expander))
            next(button for button in app.button if button.label == "Thumbs up").click().run()
            vote.assert_called_once()
            app.toggle(key="show_trace").set_value(False).run()
            self.assertFalse(any(item.label.startswith("Agent steps") for item in app.expander))
            next(button for button in app.button if button.label == "Re-index data").click().run()
            self.assertTrue(any("Indexing complete" in item.value for item in app.success))
            app.radio(key="page").set_value("Browse documents").run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.dataframe), 1)
            next(button for button in app.button if button.label == "New chat").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.radio(key="page").value, "Chat")
            self.assertFalse(app.chat_message)
