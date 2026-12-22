import httpx
from fastapi.testclient import TestClient
from helpers import FakeDesktop, ScriptProvider, call, finished

from zeno.app import create_app
from zeno.config import Settings
from zeno.desktop import BrowserDesktop
from zeno.engine import Engine
from zeno.provider import OpenRouter
from zeno.schemas import SaveResult, TaskRequest


async def test_plan_and_downloadable_report(tmp_path):
    plan = {"completed": ["Read source"], "next_steps": ["Write report"], "notes": "Observed source URL"}
    provider = ScriptProvider(
        call(plan, "update_plan"),
        call({"filename": "report.md", "content": "# Findings\nA source was read."}, "save_result"),
        finished("Report saved."),
    )
    engine = Engine(Settings(data_dir=tmp_path), FakeDesktop(), provider)
    job = await engine.start(TaskRequest(prompt="Research and save a report", mode="autonomous"))
    await engine.runner
    assert job.status == "completed"
    assert job.plan == plan
    assert (
        engine.artifact_dir(job) / job.artifacts[0]["name"]
    ).read_text() == "# Findings\nA source was read."
    restored = Engine(Settings(data_dir=tmp_path), FakeDesktop(), ScriptProvider())
    assert restored.current.id == job.id
    assert restored.current.plan == plan
    assert restored.current.artifacts == job.artifacts


def test_task_artifact_requires_session_auth_and_membership(tmp_path):
    app = create_app(Settings(data_dir=tmp_path), FakeDesktop(), ScriptProvider())
    with TestClient(app) as client:
        engine = app.state.engine
        from zeno.engine import Job

        job = Job(prompt="Test", mode="autonomous", status="completed")
        engine.jobs[job.id] = job
        engine.save_result(job, SaveResult(filename="report.md", content="Report body"))
        path = f"/api/tasks/{job.id}/files/report.md"
        assert client.get(path).status_code == 401
        headers = {"x-zeno-token": engine.settings.access_token}
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        assert response.text == "Report body"
        assert "attachment" in response.headers["content-disposition"]
        assert client.get(f"/api/tasks/{job.id}/files/unknown.txt", headers=headers).status_code == 404


async def test_browser_denies_private_addresses_and_file_urls(tmp_path):
    desktop = BrowserDesktop(tmp_path)
    assert not await desktop.public_url("http://127.0.0.1:8765/")
    assert not await desktop.public_url("http://10.0.0.1/")
    assert not await desktop.public_url("http://[::1]/")
    assert not await desktop.public_url("file:///tmp/report.txt")
    assert not await desktop.public_url("https://user:password@example.com/")


async def test_provider_exposes_browser_operations_only_for_browser_backend(tmp_path):
    import json

    for backend in ("browser", "native", "remote"):

        def response(request):
            names = {entry["function"]["name"] for entry in json.loads(request.content)["tools"]}
            assert ("browser" in names) == (backend == "browser")
            assert {"update_plan", "save_result", "computer"} <= names
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": finished()}]})

        provider = OpenRouter(Settings(api_key="test", backend=backend), httpx.MockTransport(response))
        try:
            await provider.complete([])
        finally:
            await provider.close()
