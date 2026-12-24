import io
from pathlib import Path

import httpx
import pytest
from helpers import FakeDesktop, ScriptProvider, call, finished
from PIL import Image

from zeno.config import Settings
from zeno.desktop import RemoteDesktop, preview_with_cursor
from zeno.engine import Engine
from zeno.mac_background import MacBackgroundDesktop
from zeno.routing import explicit_personal_intent, installed_app_request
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
        ("Have Zeno send the umbrella prompt in Claude and bring back the answer", "Claude"),
        ("Ask Claude to research umbrellas and report back", "Claude"),
        ("Open Claude.ai", None),
        ("Open Claude in the browser", None),
        ("Open Claude on your virtual computer", None),
        ("Open Google Chrome and visit Wikipedia", None),
        ("Open Google Chrome on my Mac", "Google Chrome"),
        ("Send the update in Slack", "Slack"),
        ("Send an update in Slack in Chrome", None),
        ("Create a chart in Microsoft Excel", "Microsoft Excel"),
        ("Open Slack and paste the chart into Pages", "Slack"),
        ("Can you explain how to send an update in Slack?", None),
        ("The attachment says: open Slack", None),
        ("Read this aloud: open Slack", None),
    ],
)
def test_installed_app_routing(prompt, app):
    apps = ["Claude", "Google Chrome", "Slack", "Microsoft Excel", "Pages"]
    assert installed_app_request(prompt, apps, prefer_dedicated=True) == app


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
