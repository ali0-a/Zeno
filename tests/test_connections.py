import json
import stat
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import FakeDesktop

from zeno.app import create_app
from zeno.config import MODEL, Settings
from zeno.provider import ChatCompletions

KEY = "test-connection-key"
CUSTOM = {
    "provider": "custom",
    "name": "Test gateway",
    "model": "test-vision",
    "base_url": "https://gateway.example/v1",
}


def test_manage_connections_and_use_saved_model_after_restart(tmp_path, monkeypatch):
    calls = []

    def respond(request):
        calls.append((str(request.url), request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Ready"}}]
            },
        )

    def provider(settings, *, connection):
        return ChatCompletions(settings, httpx.MockTransport(respond), connection=connection)

    monkeypatch.setattr("zeno.app.ChatCompletions", provider)
    settings = Settings(data_dir=tmp_path, api_key="existing-test-key")
    headers = {"x-zeno-token": settings.access_token}
    with TestClient(create_app(settings, FakeDesktop())) as client:
        assert client.get("/api/connections").status_code == 401
        assert client.post("/api/connections", json=CUSTOM | {"api_key": KEY}).status_code == 401
        client.headers.update(headers)
        result = client.post("/api/connections", json=CUSTOM | {"api_key": KEY})
        assert result.status_code == 201 and KEY not in result.text
        connection = result.json()["connections"][-1]
        connection_id = connection["id"]
        assert result.json()["active"] == "environment"
        assert connection["key_configured"]
        assert stat.S_IMODE((tmp_path / "api-connections.json").stat().st_mode) == 0o600
        updated = client.put(f"/api/connections/{connection_id}", json=CUSTOM | {"model": "vision-v2"})
        assert updated.status_code == 200 and KEY not in updated.text
        changed = client.put(
            f"/api/connections/{connection_id}", json=CUSTOM | {"base_url": "https://other.example/v1"}
        )
        assert changed.status_code == 422 and KEY not in changed.text
        assert client.post(f"/api/connections/{connection_id}/activate").status_code == 200

    with TestClient(create_app(settings, FakeDesktop()), headers=headers) as client:
        assert client.get("/api/state").json()["model"] == "vision-v2"
        job = client.post("/api/tasks", json={"prompt": "Say ready."})
        assert job.status_code == 201
        path = f"/api/tasks/{job.json()['id']}"
        for _ in range(100):
            if client.get(path).json()["status"] == "completed":
                break
            time.sleep(0.01)
        else:
            pytest.fail("Task did not complete")
        url, authorization, body = calls[-1]
        assert url == "https://gateway.example/v1/chat/completions"
        assert authorization == f"Bearer {KEY}"
        assert body["model"] == "vision-v2" and "provider" not in body
        assert KEY not in json.dumps(body)
        assert client.delete(f"/api/connections/{connection_id}").status_code == 200
        assert client.get("/api/state").json()["model"] == MODEL
        assert client.get("/api/connections").json()["active"] == "environment"


def test_first_key_activates_and_validation_never_echoes_credentials(tmp_path):
    settings = Settings(data_dir=tmp_path)
    with TestClient(
        create_app(settings, FakeDesktop()), headers={"x-zeno-token": settings.access_token}
    ) as client:
        assert client.post("/api/tasks", json={"prompt": "Hello"}).status_code == 503
        invalid = (
            CUSTOM | {"api_key": {"invalid": KEY}},
            CUSTOM | {"api_key": KEY, "base_url": "https://user:password@gateway.example/v1"},
            CUSTOM | {"api_key": KEY, "base_url": "http://gateway.example/v1"},
        )
        for body in invalid:
            response = client.post("/api/connections", json=body)
            assert response.status_code == 422
            assert KEY not in response.text and "password" not in response.text
        result = client.post("/api/connections", json=CUSTOM | {"api_key": KEY})
        assert result.status_code == 201
        assert result.json()["active"] == result.json()["connections"][-1]["id"]
        assert client.get("/api/state").json()["key_configured"]
