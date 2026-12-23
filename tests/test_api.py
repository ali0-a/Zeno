import pytest
from fastapi.testclient import TestClient
from helpers import FakeDesktop, ScriptProvider, finished

from zeno.app import create_app
from zeno.config import Settings
from zeno.worker import create_worker


def test_dashboard_and_screen_require_session_token(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="fake-test-key", access_token="session-for-test-only")
    app = create_app(settings, FakeDesktop(), ScriptProvider(finished()))
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        for path in ("/api/state", "/api/screen"):
            assert client.get(path).status_code == 401
        assert client.post("/api/tasks", json={"prompt": "test"}).status_code == 401
        client.headers["x-zeno-token"] = settings.access_token
        response = client.get("/api/state")
        assert response.status_code == 200
        assert settings.api_key not in response.text
        assert settings.access_token not in response.text
        assert response.headers["cache-control"] == "no-store"
        assert client.get("/api/screen").headers["content-type"] == "image/png"
        assert client.post("/api/tasks", json={"prompt": "  "}).status_code == 422


def test_host_header_does_not_accept_arbitrary_origins(tmp_path):
    app = create_app(Settings(data_dir=tmp_path), FakeDesktop(), ScriptProvider())
    with TestClient(app) as client:
        assert client.get("/", headers={"host": "untrusted.example"}).status_code == 400


def test_mobile_dashboard_keeps_session_auth_on_its_configured_host(tmp_path):
    settings = Settings(data_dir=tmp_path, dashboard_host="mac.private.example")
    app = create_app(settings, FakeDesktop(), ScriptProvider())
    with TestClient(app, base_url="https://mac.private.example") as client:
        manifest = client.get("/manifest.webmanifest")
        assert manifest.headers["content-type"] == "application/manifest+json"
        assert manifest.json()["start_url"] == "/"
        assert manifest.json()["display"] == "standalone"
        for icon in manifest.json()["icons"]:
            assert client.get(icon["src"]).headers["content-type"] == "image/png"
        assert client.get("/service-worker.js").status_code == 200
        assert client.get("/api/state").status_code == 401
        assert client.get("/api/state", headers={"x-zeno-token": settings.access_token}).status_code == 200
        assert client.get("/", headers={"host": "other.private.example"}).status_code == 400


@pytest.mark.parametrize("host", ["*", "*.private.example", "https://mac.private.example", "localhost:8765"])
def test_dashboard_host_only_accepts_a_single_hostname(host):
    with pytest.raises(ValueError, match="single hostname"):
        Settings(dashboard_host=host)


def test_worker_auth_and_bounds_before_native_input():
    desktop = FakeDesktop()
    token = "worker-test-token-24-characters-long"
    with TestClient(create_worker(token, desktop)) as client:
        assert client.get("/screen").status_code == 401
        assert client.post("/action", json={"action": "click", "x": 10, "y": 10}).status_code == 401
        client.headers["authorization"] = "Bearer " + token
        assert client.get("/screen").status_code == 200
        assert client.post("/action", json={"action": "click", "x": 640, "y": 10}).status_code == 422
        assert not desktop.actions
        assert client.post("/action", json={"action": "click", "x": 10, "y": 10}).status_code == 200
        assert len(desktop.actions) == 1
