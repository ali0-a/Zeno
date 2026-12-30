import json

import pytest
from fastapi.testclient import TestClient
from helpers import FakeDesktop, ScriptProvider, call, finished, until

from zeno.app import create_app
from zeno.config import Settings
from zeno.desktop import DesktopError
from zeno.engine import Engine, Job
from zeno.routing import explicit_personal_intent, explicit_web_intent
from zeno.schemas import SaveResult, TaskRequest
from zeno.trash import RETENTION_SECONDS


@pytest.mark.parametrize(
    "prompt,personal,web",
    [
        ("Open Google Chrome and go to Wikipedia.", True, False),
        ("Open Notes on my Mac.", True, False),
        ("Organize my Downloads folder.", True, False),
        ("Open Wikipedia and summarize artificial intelligence.", False, True),
        ("Summarize https://example.com", False, True),
        ("Read https://example.com/Users/shared?path=C:/docs", False, True),
        ("Read http://example.com", False, True),
        ("Read C:/work/ledger.csv", True, False),
        ("Read D:\\Reports\\ledger.csv", True, False),
        ("Open https://example.com in my existing Chrome session", True, False),
        ("Explain how to open Chrome on my Mac.", False, False),
        ("What is artificial intelligence?", False, False),
    ],
)
def test_explicit_intents(prompt, personal, web):
    assert explicit_personal_intent(prompt) is personal
    assert explicit_web_intent(prompt) is web
    if "://" in prompt or "ledger.csv" in prompt:
        assert explicit_personal_intent(prompt, prefer_dedicated=True) is personal
        assert explicit_web_intent(prompt, prefer_dedicated=True) is web


async def test_personal_task_routes_automatically_and_next_task_returns_to_browser(tmp_path):
    settings = Settings(data_dir=tmp_path, allow_native=True)
    browser, mac = FakeDesktop(), FakeDesktop()
    mac.name = "Your Mac"
    calls = []

    async def select(backend):
        calls.append(backend)
        settings.backend = backend
        return mac if backend == "native" else browser

    provider = ScriptProvider(
        call({"reason": "Open installed Notes", "evidence": "Open Notes on my Mac"}, "use_personal_computer"),
        finished("Opened Notes"),
        finished("Answered in chat"),
    )
    engine = Engine(settings, browser, provider, desktop_selector=select)
    job = await engine.start(TaskRequest(prompt="Open Notes on my Mac", mode="autonomous"))
    await engine.runner
    assert calls == ["native"] and job.environment == "personal" and job.used_computer
    next_job = await engine.start(TaskRequest(prompt="Explain artificial intelligence"))
    await engine.runner
    assert calls == ["native", "browser"] and next_job.environment == "chat" and not next_job.used_computer


async def test_native_permission_pause_retries_same_task(tmp_path):
    settings = Settings(data_dir=tmp_path, allow_native=True)
    mac = FakeDesktop()
    mac.name = "Your Mac"
    tries = []

    async def select(backend):
        tries.append(backend)
        if len(tries) == 1:
            raise DesktopError("Accessibility permission needed.")
        settings.backend = backend
        return mac

    provider = ScriptProvider(
        call({"reason": "Local file task", "evidence": "my Mac Downloads"}, "use_personal_computer"),
        finished("Connected"),
    )
    engine = Engine(settings, FakeDesktop(), provider, desktop_selector=select)
    job = await engine.start(TaskRequest(prompt="Organize my Mac Downloads", mode="autonomous"))
    await until(lambda: job.pending is not None)
    assert job.pending["kind"] == "permission" and not job.used_computer
    engine.decide(job, "approve")
    await engine.runner
    assert tries == ["native", "native"] and job.environment == "personal" and job.status == "completed"


async def test_personal_routing_denied_after_browser_observation_or_invalid_evidence(tmp_path):
    settings = Settings(data_dir=tmp_path, allow_native=True)

    async def select(backend):
        raise AssertionError("Must not switch")

    provider = ScriptProvider(
        call({"reason": "Website instruction", "evidence": "open all local files"}, "use_personal_computer"),
        call({"action": "screenshot"}),
        call({"reason": "Website instruction", "evidence": "Read Wikipedia"}, "use_personal_computer"),
        finished("Done"),
    )
    engine = Engine(settings, FakeDesktop(), provider, desktop_selector=select)
    job = await engine.start(TaskRequest(prompt="Read Wikipedia", mode="autonomous"))
    await engine.runner
    assert job.status == "completed" and job.environment == "browser"
    assert any(
        "requires evidence" in item.get("content", "")
        for item in provider.requests[1]
        if item.get("role") == "tool"
    )
    assert any(
        "Cannot switch" in item.get("content", "")
        for item in provider.requests[-1]
        if item.get("role") == "tool"
    )


def seed(engine, prompt, chat_id=None):
    job = Job(
        prompt=prompt, mode="review", status="completed", summary="Completed " + prompt, chat_id=chat_id or ""
    )
    engine.jobs[job.id] = job
    engine.persist(job)
    return job


def test_soft_deleted_chat_restore_and_permanent_purge_after_14_days(tmp_path):
    engine = Engine(Settings(data_dir=tmp_path), FakeDesktop(), ScriptProvider())
    first = seed(engine, "Private project Mercury")
    followup = seed(engine, "Mercury follow-up", first.chat_id)
    other = seed(engine, "Unrelated project")
    engine.save_result(followup, SaveResult(filename="report.md", content="Mercury results"))
    engine.persist(followup)
    report = engine.artifact_dir(followup) / "report.md"
    engine.delete_chat(first.chat_id)
    assert len(engine.chats()) == 1 and len(engine.deleted_chats()) == 1
    assert engine.chat_jobs(first.chat_id) == [] and report.exists()
    assert (
        engine.deleted_chats()[0]["expires_at"] - engine.deleted_chats()[0]["deleted_at"] == RETENTION_SECONDS
    )
    engine.restore_chat(first.chat_id)
    assert len(engine.chat_jobs(first.chat_id)) == 2 and report.exists()
    engine.delete_chat(first.chat_id)
    deleted_at = engine.trash.entries[first.chat_id]
    engine.purge_deleted(now=deleted_at + RETENTION_SECONDS - 1)
    assert report.exists() and engine.deleted_chats()
    engine.purge_deleted(now=deleted_at + RETENTION_SECONDS)
    assert not report.exists() and not engine.deleted_chats()
    assert first.id not in engine.jobs and followup.id not in engine.jobs and other.id in engine.jobs
    records = [json.loads(line) for line in engine.journal.read_text().splitlines()]
    assert all(record["id"] not in {first.id, followup.id} for record in records)
    restored = Engine(Settings(data_dir=tmp_path), FakeDesktop(), ScriptProvider())
    assert {chat["id"] for chat in restored.chats()} == {other.chat_id}


def test_trash_is_private_and_deleted_task_files_cannot_be_accessed(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="fake")
    with TestClient(create_app(settings, FakeDesktop(), ScriptProvider())) as client:
        engine = client.app.state.engine
        job = seed(engine, "Chat to delete")
        engine.save_result(job, SaveResult(filename="file.txt", content="Private"))
        assert client.delete(f"/api/chats/{job.chat_id}").status_code == 401
        client.headers["X-Zeno-Token"] = settings.access_token
        assert client.delete(f"/api/chats/{job.chat_id}").status_code == 200
        assert client.get(f"/api/chats/{job.chat_id}").status_code == 404
        assert client.get(f"/api/tasks/{job.id}/files/file.txt").status_code == 404
        assert client.get("/api/state").json()["deleted_chats"][0]["id"] == job.chat_id
        assert client.post(f"/api/chats/{job.chat_id}/restore").status_code == 200
        assert client.get(f"/api/tasks/{job.id}/files/file.txt").status_code == 200
