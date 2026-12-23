import json

import pytest
from fastapi.testclient import TestClient
from helpers import FakeDesktop, ScriptProvider, call, finished

from zeno.app import create_app
from zeno.config import Settings
from zeno.engine import Engine, Job
from zeno.memory import Memory, relevant_tasks
from zeno.schemas import Preference, RememberPreference, TaskRequest


async def test_separate_chats_keep_followups_and_memory_across_restart(tmp_path):
    provider = ScriptProvider(
        call(
            {"key": "report_style", "value": "Two bullet points", "evidence": "always use two bullet points"},
            "remember_preference",
        ),
        finished("Preference saved."),
        finished("Bluebird research complete."),
        finished("Here is the Bluebird follow-up."),
    )
    settings = Settings(data_dir=tmp_path)
    engine = Engine(settings, FakeDesktop(), provider)
    first = await engine.start(TaskRequest(prompt="For reports, always use two bullet points"))
    await engine.runner
    assert engine.memory.public()["preferences"][0]["value"] == "Two bullet points"
    second = await engine.start(TaskRequest(prompt="Research Bluebird"))
    await engine.runner
    assert first.chat_id != second.chat_id
    followup = await engine.start(
        TaskRequest(prompt="Continue the Bluebird comparison", chat_id=second.chat_id)
    )
    await engine.runner
    assert followup.chat_id == second.chat_id
    assert len(engine.chats()) == 2
    assert [job.id for job in engine.chat_jobs(second.chat_id)] == [second.id, followup.id]
    context = engine.conversation_context(followup)
    assert context["same_chat"][0]["request"] == "Research Bluebird"
    assert context["preferences"][0]["value"] == "Two bullet points"
    restored = Engine(settings, FakeDesktop(), ScriptProvider())
    assert len(restored.chats()) == 2
    assert restored.memory.public() == engine.memory.public()
    assert restored.current.id == followup.id


async def test_memory_disabled_still_keeps_same_chat(tmp_path):
    settings = Settings(data_dir=tmp_path)
    engine = Engine(settings, FakeDesktop(), ScriptProvider(finished("Done"), finished("Follow-up")))
    engine.memory.put(Preference(key="style", value="Short answers"))
    first = await engine.start(TaskRequest(prompt="Start conversation"))
    await engine.runner
    engine.memory.toggle(False)
    second = await engine.start(TaskRequest(prompt="Continue", chat_id=first.chat_id))
    await engine.runner
    context = engine.conversation_context(second)
    assert context["same_chat"][0]["request"] == "Start conversation"
    assert "preferences" not in context and "related_past_tasks" not in context


def test_identical_task_timestamps_keep_journal_order(tmp_path):
    settings = Settings(data_dir=tmp_path)
    engine = Engine(settings, FakeDesktop(), ScriptProvider())
    first = Job(prompt="Bluebird first", mode="autonomous", status="completed", created=100)
    second = Job(prompt="Bluebird second", mode="autonomous", status="completed", created=100)
    followup = Job(
        prompt="Bluebird follow-up", mode="autonomous", status="completed", created=100, chat_id=first.chat_id
    )
    for job in (first, second, followup):
        engine.jobs[job.id] = job
        engine.persist(job)
    restored = Engine(settings, FakeDesktop(), ScriptProvider())
    assert restored.current.id == followup.id
    assert [chat["id"] for chat in restored.chats()] == [first.chat_id, second.chat_id]
    assert [job.id for job in restored.chat_jobs(first.chat_id)] == [first.id, followup.id]
    assert relevant_tasks(restored.visible_jobs(), "Bluebird")[0]["request"] == followup.prompt


def test_memory_requires_user_evidence_and_supports_removal(tmp_path):
    store = Memory(tmp_path)
    preference = RememberPreference(key="style", value="Concise reports", evidence="Use concise reports")
    with pytest.raises(ValueError, match="user's own messages"):
        store.remember(preference, ["Research a website"])
    store.remember(preference, ["Please use concise reports for future tasks"])
    assert Memory(tmp_path).public()["preferences"][0]["value"] == "Concise reports"
    store.remove("style")
    assert Memory(tmp_path).public()["preferences"] == []


def test_existing_task_journal_migrates_each_record_to_a_chat(tmp_path):
    first_id = "a" * 32
    second_id = "b" * 32
    records = [
        {
            "id": key,
            "prompt": title,
            "mode": "review",
            "status": "completed",
            "steps": 1,
            "summary": "Done",
            "created": index,
        }
        for index, (key, title) in enumerate([(first_id, "First"), (second_id, "Second")], 1)
    ]
    (tmp_path / "tasks.jsonl").write_text("\n".join(json.dumps(record) for record in records) + "\n")
    engine = Engine(Settings(data_dir=tmp_path), FakeDesktop(), ScriptProvider())
    assert {chat["id"] for chat in engine.chats()} == {first_id, second_id}
    assert engine.chat_jobs(first_id)[0].prompt == "First"


def test_memory_and_chat_api_require_session_authentication(tmp_path):
    settings = Settings(data_dir=tmp_path, api_key="test-key")
    with TestClient(create_app(settings, FakeDesktop(), ScriptProvider())) as client:
        assert client.get("/api/memory").status_code == 401
        assert client.get("/api/chats/" + "a" * 32).status_code == 401
        client.headers["X-Zeno-Token"] = settings.access_token
        assert client.put("/api/memory", json={"key": "style", "value": "Brief"}).status_code == 200
        assert client.patch("/api/memory", json={"enabled": False}).json()["enabled"] is False
        assert client.delete("/api/memory/style").json()["preferences"] == []
