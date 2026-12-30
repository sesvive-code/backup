import hashlib
import json
from contextlib import contextmanager
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend import domain, main, retrieval, workflows


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setitem(domain.SOURCES, "ratebooks", tmp_path)
    template = """<import xmlns="urn:test">
    <RateBook public-id="b"><BookCode>CP</BookCode></RateBook>
    <RateTableDefinition public-id="t"><TableCode>CPBASE</TableCode><Rate>{rate}</Rate></RateTableDefinition>
    <CalcRoutineDefinition public-id="r"><Code>CPPREM</Code><RateTableDefinition public-id="t"/></CalcRoutineDefinition>
    </import>"""
    for name, value in (("before.xml", 100), ("after.xml", 125)):
        (tmp_path / name).write_text(template.format(rate=value), encoding="utf-8")
    return tmp_path


def test_structured_diff_traces_transitive_impact(files):
    result = workflows.comparison_workflow.invoke({"before": "before.xml", "after": "after.xml"})["result"]
    assert result["changed"] == ["RateTableDefinition:CPBASE@t"]
    assert result["affected"] == ["CalcRoutineDefinition:CPPREM@r", "RateTableDefinition:CPBASE@t"]
    assert result["findings"] == []


def test_rejects_path_traversal_and_external_entities(files):
    with pytest.raises(ValueError):
        domain.parse_ratebook("../before.xml")
    (files / "unsafe.xml").write_text('<!DOCTYPE a [<!ENTITY x SYSTEM "file:///local">]><a>&x;</a>')
    client = TestClient(main.app, base_url="http://localhost")
    assert client.get("/api/ratebooks/analysis", params={"path": "unsafe.xml"}).status_code == 422


def test_chunks_preserve_gosu_line_locations(tmp_path):
    path = tmp_path / "Rating.gs"
    path.write_text("\n".join(f"line {i}" for i in range(1, 90)), encoding="utf-8")
    parts = list(retrieval.chunks(path))
    assert parts[0][0] == "lines 1-75, excerpt 1"
    assert parts[1][0] == "lines 61-89, excerpt 1"
    assert "line 75" in parts[0][1]


@pytest.mark.parametrize(("result", "expected"), [(None, "NO_INDEX"), ([], "NOT_FOUND")])
def test_search_guard_skips_model(monkeypatch, result, expected):
    monkeypatch.setattr(workflows, "retrieve", lambda *_: result)
    monkeypatch.setattr(workflows.httpx, "Client", lambda **_: pytest.fail("The model must not be called"))
    answer = workflows.answer_workflow.invoke({"question": "What is the premium?", "mode": "STRICT"})["result"]
    assert answer["status"] == expected
    assert not answer["sources"]


def test_approval_rejects_unauthenticated_and_invalid_digests(monkeypatch):
    monkeypatch.setenv("PLATFORM_TOKEN_DIGESTS", json.dumps({
        "reviewer": {"roles": ["reviewer"], "digest": hashlib.sha256(b"test-token").hexdigest()},
    }))
    client = TestClient(main.app, base_url="http://localhost")
    route = f"/api/plans/{uuid4()}/decision"
    body = {"digest": "a" * 64, "decision": "approved"}
    assert client.post(route, json=body).status_code == 403

    @contextmanager
    def fake_db():
        class Connection:
            def execute(self, stmt, params):
                assert "state='pending'" in stmt and "author<>%s" in stmt
                assert params[-1] == "reviewer"
                return self
            def fetchone(self):
                return None
        yield Connection()

    monkeypatch.setattr(main, "db", fake_db)
    result = client.post(route, json=body, headers={"Authorization": "Bearer test-token"})
    assert result.status_code == 409
