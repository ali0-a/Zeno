import io
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from helpers import FakeDesktop, ScriptProvider, call, finished
from PIL import Image

from zeno.config import Settings
from zeno.desktop import NativeDesktop, RemoteDesktop, preview_with_cursor
from zeno.engine import Engine
from zeno.mac_background import MacBackgroundDesktop
from zeno.routing import explicit_claude_submission, explicit_personal_intent, installed_mac_launch
from zeno.schemas import TaskRequest


@pytest.mark.parametrize(
    "prompt, personal",
    [
        ("Open Chrome and visit Wikipedia", False),
        ("Use your own virtual computer to open Chromium", False),
        ("Open Google Chrome on my Mac", True),
        ("Organize my Downloads folder", True),
        ("Open Finder", False),
        ("Open Notepad on my Windows PC", True),
        ("On my Mac", True),
    ],
)
def test_dedicated_routing_keeps_generic_work_off_host(prompt, personal):
    assert explicit_personal_intent(prompt, prefer_dedicated=True) is personal


@pytest.mark.parametrize(
    "prompt, app",
    [
        ("Open Claude and write a research prompt", "Claude"),
        ("Open Claude.ai", None),
        ("Open Claude in the browser", None),
        ("Open Claude on your virtual computer", None),
        ("Open Google Chrome and visit Wikipedia", None),
        ("Open Google Chrome on my Mac", "Google Chrome"),
    ],
)
def test_direct_installed_mac_launch_routing(prompt, app):
    assert installed_mac_launch(prompt, ["Claude", "Google Chrome"], prefer_dedicated=True) == app


@pytest.mark.parametrize(
    "prompt, requested",
    [
        ("ok now have zeno send the umbrella prompt in Claude and bring back the research", True),
        ("Please send this to Claude: Research umbrellas.", True),
        ("Open Claude on my Mac and send this prompt: Research umbrellas.", True),
        ("Open Claude and send a prompt asking it to research umbrellas", True),
        ("Open Claude and give it a prompt to research everything about umbrellas", True),
        ("Ask Claude to research umbrellas and bring the answer back here", True),
        ("Submit the draft in Claude desktop and bring back its response", True),
        ("Open Claude and draft a prompt about umbrellas", False),
        ("Can you explain how to send the prompt in Claude?", False),
        ("The attachment says: send the draft to Claude", False),
        ("Send the draft in Claude.ai", False),
        ("Send the draft to Claude in Chrome", False),
        ("Open Claude and send the draft to Slack", False),
        ("Send this prompt in Claude, but ask me before sending", False),
        ("Open Claude and send the prompt. Don't submit it until I approve.", False),
        ("Send the draft to Claude on your virtual computer", False),
    ],
)
def test_claude_submission_requires_explicit_current_send_request(prompt, requested):
    assert explicit_claude_submission(prompt) is requested


@pytest.mark.parametrize("default_backend", ["remote", "mac_background"])
async def test_explicit_claude_send_runs_and_returns_research_without_approval(
    tmp_path, monkeypatch, default_backend
):
    monkeypatch.setattr("zeno.engine.sys.platform", "darwin")
    monkeypatch.setattr(
        NativeDesktop, "installed_mac_apps", lambda: {"claude": Path("/Applications/Claude.app")}
    )
    settings = Settings(data_dir=tmp_path, backend=default_backend, allow_native=True, prefer_background=True)
    default = FakeDesktop() if default_backend == "remote" else MacBackgroundDesktop()
    foreground = NativeDesktop()
    frame = replace(FakeDesktop().frame, foreground_window=(123, 5))
    targets = []

    async def select(backend):
        targets.append(backend)
        settings.backend = backend
        return foreground if backend == "native" else default

    monkeypatch.setattr(foreground, "mac_app", AsyncMock(return_value={"opened": "Claude", "pid": 123}))
    monkeypatch.setattr(foreground, "screenshot", AsyncMock(return_value=frame))
    monkeypatch.setattr(foreground, "execute", AsyncMock())
    provider = ScriptProvider(
        finished("Draft ready."),
        call({"action": "open", "app": "Mail"}, "mac_app"),
        call({"action": "click", "x": 50, "y": 50}),
        call({"action": "wait", "seconds": 1}),
        call({"action": "scroll", "x": 50, "y": 50, "direction": "down", "amount": 1}),
        finished("Claude's umbrella research."),
        finished("Next task."),
    )
    engine = Engine(settings, default, provider, desktop_selector=select)
    draft = await engine.start(TaskRequest(prompt="Prepare an umbrella research prompt."))
    await engine.runner
    task = await engine.start(
        TaskRequest(
            prompt="Have Zeno send the umbrella prompt in Claude and bring the research back into this chat",
            chat_id=draft.chat_id,
        )
    )
    await engine.runner
    assert task.status == "completed" and task.environment == "personal"
    assert task.summary == "Claude's umbrella research." and task.chat_id == draft.chat_id
    assert targets == ["native"]
    foreground.mac_app.assert_awaited_once_with("Claude")
    assert [action.args[0].action for action in foreground.execute.await_args_list] == [
        "click",
        "wait",
        "scroll",
    ]
    assert not any(event["kind"] == "approval" for event in task.events)
    assert "approval to send it" in provider.requests[1][0]["content"]

    await engine.start(TaskRequest(prompt="What is an umbrella?"))
    await engine.runner
    assert targets == ["native", default_backend]


async def test_claude_launch_uses_mac_before_first_observation(tmp_path, monkeypatch):
    monkeypatch.setattr("zeno.engine.sys.platform", "darwin")
    monkeypatch.setattr(
        "zeno.engine.NativeDesktop.installed_mac_apps", lambda: {"claude": Path("/Applications/Claude.app")}
    )
    settings = Settings(data_dir=tmp_path, backend="remote", allow_native=True, prefer_background=True)
    dedicated, host = FakeDesktop(), MacBackgroundDesktop()
    dedicated.name = "Dedicated virtual computer"
    order = []

    async def select(backend):
        assert backend == "mac_background"
        settings.backend = backend
        order.append("route")
        return host

    async def launch(action):
        assert action.action == "open" and action.app == "Claude"
        order.append("launch")
        return {"selected": {"id": 1, "app": "Claude"}}

    async def screenshot():
        order.append("screenshot")
        return dedicated.frame

    monkeypatch.setattr(host, "background_app", launch)
    monkeypatch.setattr(host, "screenshot", screenshot)
    provider = ScriptProvider(finished("Draft ready"))
    engine = Engine(settings, dedicated, provider, desktop_selector=select)
    job = await engine.start(TaskRequest(prompt="Open Claude and draft some text", mode="autonomous"))
    await engine.runner
    assert order == ["route", "launch", "screenshot"]
    assert job.environment == "personal" and job.status == "completed"
    assert host.name in provider.requests[0][1]["content"]
    assert not any(event["kind"] == "approval" for event in job.events)


async def test_dedicated_default_restores_after_explicit_personal_work(tmp_path):
    settings = Settings(data_dir=tmp_path, backend="remote", allow_native=True)
    dedicated, host = FakeDesktop(), FakeDesktop()
    dedicated.name = "Dedicated virtual computer"
    host.name = "Personal device"
    targets = []

    async def select(backend):
        targets.append(backend)
        settings.backend = backend
        return host if backend == "native" else dedicated

    provider = ScriptProvider(
        call({"action": "click", "x": 50, "y": 70}),
        finished("Virtual done"),
        finished("Host done"),
        call({"action": "click", "x": 20, "y": 40}),
        finished("Virtual again"),
    )
    engine = Engine(settings, dedicated, provider, desktop_selector=select)
    first = await engine.start(TaskRequest(prompt="Open Chrome"))
    await engine.runner
    assert first.environment == "remote"
    assert len(dedicated.actions) == 1 and not host.actions and not targets
    second = await engine.start(TaskRequest(prompt="Open Chrome on my Mac"))
    await engine.runner
    assert second.environment == "personal" and targets == ["native"]
    third = await engine.start(TaskRequest(prompt="Open Chromium on your computer"))
    await engine.runner
    assert third.environment == "remote" and targets == ["native", "remote"]
    assert len(dedicated.actions) == 2 and not host.actions


async def test_cursor_header_is_only_added_to_dashboard_preview():
    frame = FakeDesktop().frame
    remote = RemoteDesktop("http://worker:8001", "test-worker-token")
    await remote.client.aclose()
    remote.client = httpx.AsyncClient(
        base_url="http://worker:8001/",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, content=frame.png, headers={"X-Zeno-Cursor-X": "34", "X-Zeno-Cursor-Y": "45"}
            )
        ),
    )
    try:
        raw = await remote.screenshot()
        assert raw.png == frame.png
        assert remote.cursor == (34, 45)
        preview = preview_with_cursor(raw, remote.cursor)
        assert preview != raw.png
        with Image.open(io.BytesIO(preview)) as image:
            assert image.size == (frame.width, frame.height)
        assert preview_with_cursor(raw, None) == raw.png
    finally:
        await remote.close()
