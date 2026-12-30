"""Opt-in read-only integration tests using artifacts already indexed in the workspace."""
import os

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app import business
from app.ai import AgentRequest, agent_execute
from app.database import engine

pytestmark = pytest.mark.skipif(os.getenv("SESVIVE_LIVE_TESTS") != "1", reason="Requires configured local PostgreSQL and ingested ratebooks")


@pytest.fixture
def client():
    return TestClient(app, headers={"Authorization": "Bearer " + settings.reader_token.get_secret_value()})


def test_step_explanation_uses_only_selected_step(client, monkeypatch):
    from app import ai

    book = client.get("/api/ratebooks", params={"q": "pa_mi_rtm_demo_rating"}).json()[0]
    routine = client.get(f"/api/ratebooks/{book['id']}/routines").json()[0]
    step = client.get(f"/api/rate-routines/{routine['id']}/steps").json()[0]
    monkeypatch.setattr(settings, "ollama_chat_model", "test-model")

    def compose(_prompt, payload, **kwargs):
        evidence = payload["evidence"]
        assert evidence
        assert all(item["entity_id"] == step["id"] for item in evidence)
        return ai.Composition(claims=[{"text": "Selected step explanation", "ids": [evidence[0]["source_id"]]}])

    monkeypatch.setattr(ai, "generate", compose)
    result = agent_execute(1, AgentRequest(query="Explain this step", routine_step_id=step["id"]), lambda *args: None)
    assert result["tools_used"] == ["routine_step"]
    assert result["source_citations"][0]["entity_id"] == step["id"]


def test_inventory_and_exact_factor(client):
    books = client.get("/api/ratebooks", params={"q": "pa_mi_rtm_demo_rating"}).json()
    book = next(b for b in books if b["data"]["BookEdition"] == "1")
    tables = client.get(f"/api/ratebooks/{book['id']}/tables").json()
    scenarios = []
    for table in tables:
        response = client.post("/api/tests/generate?limit=1", json={"id": table["id"]})
        assert response.status_code == 200
        scenarios.extend(response.json()["items"])
    scenario = next(s for s in scenarios if s["inputs"] == {"MEDICAL": "10", "DEDUCTIBLE": "250", "MED_ONLY": "false"})
    assert scenario["expected_factors"] == {"Factor": "0.6000000"}
    assert scenario["source"]["location"]["line"] > 0


def test_keyword_citations_and_graph(client):
    hits = client.post("/api/search/keyword", json={"query": "pa_mi_rtm_demo_rating", "kind": "ratebook"})
    assert hits.status_code == 200
    result = hits.json()["items"][0]
    assert result["location"]["xml"]
    response = client.get("/api/graph/reverse-dependencies", params={"id_": result["entity_id"], "depth": 2})
    assert response.status_code == 200
    assert any(node["kind"] == "table" for node in response.json()["nodes"])


def test_reader_cannot_enqueue_or_sync(client):
    assert client.post("/api/ingestion/start", json={}).status_code == 403
    assert client.post("/api/migration/plan", json={"id": 1}).status_code == 403


def test_source_scope_restricts_profiles_and_retrieval(client, monkeypatch):
    keyword = {"query": "pa_mi_rtm_demo_rating", "scope": "ratebooks"}
    assert client.post("/api/search/keyword", json=keyword).json()["items"]
    monkeypatch.setattr(settings, "reader_scopes", "documents")
    assert client.get("/api/ratebooks").json() == []
    assert client.post("/api/search/keyword", json=keyword).json()["items"] == []
    assert {item["scope"] for item in client.get("/api/ingestion/sources").json()} == {"documents"}


def test_edition_comparison(client):
    books = client.get("/api/ratebooks", params={"q": "pa_mi_rtm_demo_rating"}).json()
    editions = {book["data"]["BookEdition"]: book["id"] for book in books}
    result = client.post("/api/ratebooks/compare", json={"left": editions["1"], "right": editions["2"]})
    assert result.status_code == 200
    assert result.json()["change_count"] > 0
    assert result.json()["changes"][0]["kind"] == "ratebook"


def test_exact_factor_agent_uses_sql_and_cites_row(client):
    books = client.get("/api/ratebooks", params={"q": "pa_mi_rtm_demo_rating"}).json()
    book = next(b for b in books if b["data"]["BookEdition"] == "1")
    tables = client.get(f"/api/ratebooks/{book['id']}/tables").json()
    values = {"MEDICAL": "10", "DEDUCTIBLE": "250", "MED_ONLY": "false"}
    table = next(t for t in tables if any(s["inputs"] == values for s in
                 client.post("/api/tests/generate?limit=1", json={"id": t["id"]}).json()["items"]))
    result = agent_execute(1, AgentRequest(query="Look up the specified factor", exact_factor={
        "table_id": table["id"], "values": values}), lambda *args: None)
    assert result["tools_used"] == ["factor_lookup"]
    assert result["findings"][0]["factors"] == {"Factor": "0.6000000"}
    assert result["source_citations"][0]["location"]["xml"]


def test_migration_approval_fingerprint_and_retry(client, tmp_path, monkeypatch):
    monkeypatch.setattr(business.adapter, "directory", tmp_path)
    selected = client.get("/api/ratebooks", params={"q": "gx_rtm_demo_rating"}).json()[0]["id"]
    with engine.connect() as conn:
        plan = business.create_plan(conn, selected, "test-operator")
        id_, fingerprint = plan["id"], plan["fingerprint"]
        with pytest.raises(ValueError, match="approved"):
            business.transition(conn, id_, "execute", "test-operator", "operator", fingerprint)
        with pytest.raises(ValueError, match="fingerprint"):
            business.transition(conn, id_, "dry-run", "test-operator", "operator", "0" * 64)
        assert business.transition(conn, id_, "dry-run", "test-operator", "operator", fingerprint)["status"] == "previewed"
        with pytest.raises(PermissionError):
            business.transition(conn, id_, "approve", "test-operator", "operator", fingerprint)
        assert business.transition(conn, id_, "approve", "test-approver", "approver", fingerprint)["status"] == "approved"
        for _ in range(2):
            execution = business.transition(conn, id_, "execute", "test-operator", "operator", fingerprint)
            assert execution["result"]["verified"]
        conn.rollback()
