"""Regression coverage for XML-grounded questions in Rating Desk."""
import asyncio
import hashlib
import shutil
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from core.ask_ratebook import Routine
from rating_rag_app.backend import main
from rating_rag_app.backend.routine_evidence import routine_answer


CODE = "Adjusted_Rate_Calculation_PC_RR"
SOURCE = "pa_on_rtm_demo_rating_1.xml"
BOOK_ID = "64f1ea8904d8026b1977a34e"


@pytest.fixture
def desk(tmp_path, monkeypatch):
    ratebooks = tmp_path / "data" / "ratebooks"
    ratebooks.mkdir(parents=True)
    shutil.copyfile(Path(__file__).parents[1] / "data" / "ratebooks" / SOURCE, ratebooks / SOURCE)
    monkeypatch.setattr(main, "WORKSPACE", tmp_path)
    monkeypatch.setattr(main, "APP_DIR", tmp_path / "desk")
    monkeypatch.setattr(main, "STATE", {"projects": {}, "selected_general": "fast", "general_model": "existing"})
    dataset_id = hashlib.sha256(str(ratebooks.resolve()).encode()).hexdigest()[:20]
    return TestClient(main.app), {"dataset_id": dataset_id, "book_id": BOOK_ID}


def test_ontario_routine_uses_only_step_evidence(desk, monkeypatch):
    client, selection = desk

    def unexpected(*_):
        pytest.fail("Verified routine answers must not call Ollama or a vector index")

    monkeypatch.setattr(main, "_make_service", unexpected)
    monkeypatch.setattr(main, "_get_langchain_chat_model", unexpected)
    response = client.post("/api/insights/ask", json={
        **selection,
        "question": f"Does {CODE} invoke Standard_Premium_Calculation_PC_RR or gx_state_tax_rr?",
        "history": [{"role": "assistant", "content": "The policyline.PatternCode and PAMultiCarDiscount affect premium."}],
    })
    assert response.status_code == 200
    result = response.json()
    assert result["kind"] == "routine_evidence"
    answer = result["answer"]
    assert "No direct routine invocation can be verified" in answer
    assert "BaseStateRate" in answer and "BasisRates" in answer
    assert "policyline.NewlyImported" in answer
    assert "No exported operand reads" in answer
    assert "no evidence that these assignments affect later calculations" in answer
    assert "costdata.AdjustedRate = (costdata.Basis * costdata.BaseRate)" in answer
    assert "costdata.TermAmount = ROUND_HALFUP(scale=0)(costdata.AdjustedRate)" in answer
    assert "basestate=?" in answer and "basis=?" in answer
    assert "policyline" in result["citations"][0]["excerpt"]
    assert all(cite["path"] == SOURCE for cite in result["citations"])
    steps = [cite for cite in result["citations"] if cite["kind"] == "rating_routine_step"]
    assert len(steps) == 9
    assert all(CODE in cite["location"] for cite in steps)
    assert "XML step 3" in steps[2]["location"] and "BaseStateRate" in steps[2]["excerpt"]
    assert "XML step 4" in steps[3]["location"] and "BasisRates" in steps[3]["excerpt"]
    for unrelated in ("Standard_Premium_Calculation_PC_RR", "gx_state_tax_rr",
                      "Base_State_Rate_Calculation_PC_RR", "Composite_Rate_Calculation_PC_RR",
                      "PAMultiCarDiscount", "PatternCode"):
        assert unrelated not in str(result)
    assert "catalog_seconds" in result["timings"] and "retrieval_seconds" in result["timings"]
    assert "ollama_seconds" not in result["timings"]


def test_explicit_call_resolves_but_step_owner_is_never_a_call():
    target = Routine("Actual_RR", "Actual", [], set(), public_id="pc:2")
    caller = Routine("Caller_RR", "Caller", [], set(), public_id="pc:1", source_xml="""
      <CalcRoutineDefinition public-id="pc:1"><Steps>
        <CalcStepDefinition public-id="pc:11">
          <CalcRoutineDefinition public-id="pc:1"/>
          <StepType>assignment</StepType><StoreLocation>result</StoreLocation><SortOrder>3</SortOrder>
          <Operands>
            <CalcStepDefinitionOperand><OperandType>routine</OperandType>
              <CalcRoutineDefinition public-id="pc:2"/></CalcStepDefinitionOperand>
            <CalcStepDefinitionOperand><OperandType>routine</OperandType>
              <RoutineCode>Missing_RR</RoutineCode></CalcStepDefinitionOperand>
          </Operands>
        </CalcStepDefinition>
      </Steps></CalcRoutineDefinition>""")
    detail = {"dataset_name": "fixture", "book": {"source_file": "test.xml"},
              "parsed_routines": {caller.code: caller, target.code: target}}
    result = routine_answer(detail, {"code": caller.code, "references": []})
    assert "Routine " + chr(96) + "Actual_RR" + chr(96) + " [XML step 3]" in result["answer"]
    assert "unresolved routine call target (Missing_RR)" in result["answer"]
    assert "Routine " + chr(96) + "Caller_RR" not in result["answer"]


def test_model_receives_only_relevant_table_and_timing_events(desk, monkeypatch):
    client, selection = desk
    model = AsyncMock(return_value=SimpleNamespace(
        content="### Exported factors\n\n- **Rate**",
        response_metadata={"load_duration": 50_000_000, "prompt_eval_duration": 100_000_000,
                           "eval_duration": 250_000_000},
    ))
    monkeypatch.setattr(main, "_get_langchain_chat_model", lambda *_: SimpleNamespace(ainvoke=model))
    response = client.post("/api/insights/ask?stream=true", json={
        **selection, "routine_code": CODE, "question": "What dimensions and factors does BaseStateRate export?",
    })
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text.index("Loading selected ratebook") < response.text.index("Checking exported evidence")
    assert response.text.index("Generating explanation with Ollama") < response.text.index("Exported factors")
    assert '"model_load_seconds": 0.05' in response.text
    assert '"generation_seconds": 0.25' in response.text
    prompt = model.await_args.args[0][-1].content
    assert "RateTable BaseStateRate" in prompt
    assert "BasisRates" not in prompt and CODE not in prompt


def test_unknown_routine_never_falls_back_to_selected_routine(desk):
    client, selection = desk
    result = client.post("/api/insights/ask", json={
        **selection, "routine_code": CODE, "question": "Which routines does Unavailable_RR call?",
    }).json()
    assert result["kind"] == "abstention"
    assert result["citations"] == []


@pytest.mark.parametrize("question", [
    "How many ratebooks are there ..?",
    "/ratebook What is the total number of rate books in the XML catalog?",
])
def test_general_chat_counts_ratebook_xml_without_ollama(desk, monkeypatch, question):
    client, _ = desk
    messages = []

    def append(*args):
        messages.append(args)
        return "test-conversation"

    def unexpected(*_):
        pytest.fail("An XML inventory question must not call Ollama or a vector index")

    monkeypatch.setattr(main.history_store, "append_message", append)
    monkeypatch.setattr(main, "_make_service", unexpected)
    monkeypatch.setattr(main, "_get_langchain_chat_model", unexpected)
    response = client.post("/api/ask", json={"question": question})
    assert response.status_code == 200
    assert "**1 ratebook edition** across **1 distinct ratebook code**" in response.text
    assert "XML RateBook headers" in response.text
    assert '"model": "XML catalog"' in response.text
    assert messages[0][1:3] == ("user", question)
    assert messages[1][1] == "assistant"


def test_index_counts_do_not_initialize_models_or_scan_sources(desk, monkeypatch):
    from rag import postgres

    client, _ = desk
    cursor = SimpleNamespace(execute=lambda _: None, fetchone=lambda: (12, 34))

    @contextmanager
    def connect(config):
        assert config.postgres_schema == main.VECTOR_SCHEMA
        yield cursor

    def unexpected():
        pytest.fail("Index counts must be available without initializing the embedding service")

    monkeypatch.setattr(postgres, "connect", connect)
    monkeypatch.setattr(main, "_configure_rag_database", lambda: None)
    monkeypatch.setattr(main, "_make_service", unexpected)
    response = client.get("/api/insights/index-status?scan=false")
    assert response.status_code == 200
    assert response.json() == {"files": 12, "chunks": 34}


def test_shared_table_is_supported_by_both_routines(desk):
    client, selection = desk
    other = "Base_State_Rate_Calculation_PC_RR"
    result = client.post("/api/insights/ask", json={
        **selection, "question": f"Which tables do {CODE} and {other} share?",
    }).json()
    assert "BaseStateRate" in result["answer"]
    assert "shared table references" in result["answer"]
    assert {cite["location"].split(",")[0] for cite in result["citations"]} == {
        f"CalcRoutineDefinition {CODE}", f"CalcRoutineDefinition {other}",
    }


def test_disconnect_cancels_model_generation(desk, monkeypatch):
    _, selection = desk

    async def exercise():
        model_started = asyncio.Event()
        model_cancelled = asyncio.Event()
        sent = []

        async def generate(_):
            model_started.set()
            try:
                await asyncio.Future()
            finally:
                model_cancelled.set()

        async def receive():
            await model_started.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        monkeypatch.setattr(main, "_get_langchain_chat_model", lambda *_: SimpleNamespace(ainvoke=generate))
        response = await main.insights_ask(main.RatebookQuestion(
            **selection, question="What dimensions and factors does BaseStateRate export?"
        ), stream=True)
        await asyncio.wait_for(response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send), timeout=5)
        assert model_cancelled.is_set()
        assert b"Generating explanation with Ollama" in b"".join(message.get("body", b"") for message in sent)

    asyncio.run(exercise())

