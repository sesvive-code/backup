from fastapi.testclient import TestClient

from app.main import app


def test_health_openapi_and_authentication_without_database():
    client = TestClient(app)
    assert client.get("/api/health").json()["status"] == "running"
    assert client.get("/api/system/status").status_code == 401
    assert client.post("/api/agent/execute", json={"query": "ratebook"}).status_code == 401
    api = client.get("/openapi.json").json()
    assert "/api/ingestion/jobs/{id_}/events" in api["paths"]
    assert "/api/migration/{action}" in api["paths"]
