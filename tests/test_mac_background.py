from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from helpers import FakeDesktop, ScriptProvider, call, finished, until

from zeno.config import Settings
from zeno.desktop import NativeDesktop
from zeno.engine import Engine
from zeno.mac_background import BackgroundActionUnavailable, MacBackgroundDesktop, Window
from zeno.routing import explicit_physical_cursor, forbids_physical_cursor
from zeno.schemas import Action, MacBackgroundAppAction, TaskRequest


@pytest.mark.parametrize(
    "prompt",
    [
        "Do not use my physical mouse.",
        "Never move my real cursor.",
        "Open Calculator without using my physical cursor.",
        "I don't want Zeno to use my physical mouse.",
    ],
)
def test_negated_physical_cursor_request_does_not_switch(prompt):
    assert not explicit_physical_cursor(prompt)
    assert forbids_physical_cursor(prompt)


def test_explicit_physical_cursor_request():
    assert explicit_physical_cursor("Use my physical mouse for this task.")


@pytest.mark.parametrize(
    "platform,device,backend",
    [("darwin", "Mac", "mac_background"), ("win32", "Windows PC", "windows_background")],
)
async def test_background_default_and_explicit_physical_override(
    tmp_path, monkeypatch, platform, device, backend
):
    monkeypatch.setattr("zeno.engine.sys.platform", platform)
    settings = Settings(data_dir=tmp_path, backend="remote", allow_native=True, prefer_background=True)
    desktop = FakeDesktop()
    targets = []

    async def select(backend):
        targets.append(backend)
        settings.backend = backend
        return desktop

    engine = Engine(
        settings,
        desktop,
        ScriptProvider(finished("Background."), finished("Physical.")),
        desktop_selector=select,
    )
    await engine.start(TaskRequest(prompt=f"On my {device}, open Calculator. Do not use my physical mouse."))
    await engine.runner
    assert targets == [backend]
    await engine.start(TaskRequest(prompt=f"On my {device}, use my physical mouse."))
    await engine.runner
    assert targets == [backend, "remote", "native"]


def test_background_click_uses_window_local_coords_and_accessibility_only(monkeypatch):
    desktop = MacBackgroundDesktop()
    desktop.target = Window(5, 123, "Calculator", "Calculator", 100, 200, 400, 300)
    desktop.capture_size = (800, 600)
    presses = []
    monkeypatch.setattr(desktop, "_ax_window", lambda: ("application", "window"))

    def hit(application, window, x, y):
        assert (application, window, x, y) == ("application", "window", 200, 300)
        return "button"

    monkeypatch.setattr(desktop, "_hit", hit)
    monkeypatch.setattr(desktop, "_ancestors", lambda item, window: iter(["button"]))
    monkeypatch.setattr(desktop, "_editable", lambda element: False)
    monkeypatch.setattr(desktop, "_actions", lambda element: ["AXPress"])
    desktop.AX = SimpleNamespace(
        AXUIElementPerformAction=lambda element, action: presses.append((element, action)) or 0
    )
    desktop._perform(Action(action="click", x=200, y=200))
    assert desktop.cursor == (200, 200)
    assert presses == [("button", "AXPress")]
    assert not hasattr(desktop, "gui")
    with pytest.raises(BackgroundActionUnavailable):
        desktop._perform(Action(action="right_click", x=200, y=200))
    assert presses == [("button", "AXPress")]


def test_background_typing_uses_selected_accessible_control(monkeypatch):
    desktop = MacBackgroundDesktop()
    monkeypatch.setattr(desktop, "_ax_window", lambda: ("application", "window"))
    monkeypatch.setattr(desktop, "_focused", lambda app, window: "editable")
    calls = []
    monkeypatch.setattr(desktop, "_write", lambda element, text: calls.append((element, text)))
    desktop._perform(Action(action="type", text="Independent text — 你好"))
    assert calls == [("editable", "Independent text — 你好")]
    assert not hasattr(desktop, "gui")


async def test_background_open_waits_for_an_installed_app_window(monkeypatch, tmp_path):
    desktop = MacBackgroundDesktop()
    bundle = tmp_path / "Claude.app"
    monkeypatch.setattr(desktop, "installed_mac_apps", lambda: {"claude": bundle})
    monkeypatch.setattr(desktop, "_running_bundle_pid", Mock(side_effect=[None, None, 123, 123]))
    window = Window(5, 123, "Claude", "New chat", 0, 0, 800, 600)
    monkeypatch.setattr(desktop, "_window_list", AsyncMock(side_effect=[[], [window]]))
    launch = Mock()
    monkeypatch.setattr("zeno.mac_background.subprocess.run", launch)

    result = await desktop.background_app(MacBackgroundAppAction(action="open", app="Claude"))

    assert launch.call_args.args[0] == ["/usr/bin/open", "-g", "-a", str(bundle)]
    assert result["selected"] == window.public()
    assert desktop.target == window


async def test_blocked_mac_click_requests_foreground_once(tmp_path, monkeypatch):
    monkeypatch.setattr("zeno.engine.sys.platform", "darwin")
    monkeypatch.setattr(
        NativeDesktop, "installed_mac_apps", lambda: {"claude": Path("/Applications/Claude.app")}
    )
    settings = Settings(data_dir=tmp_path, backend="remote", allow_native=True, prefer_background=True)
    virtual, mac, foreground = FakeDesktop(), MacBackgroundDesktop(), NativeDesktop()
    targets = []

    async def select(backend):
        targets.append(backend)
        settings.backend = backend
        return {"mac_background": mac, "native": foreground, "remote": virtual}[backend]

    async def open_in_background(action):
        return mac._select(Window(5, 123, "Claude", "New chat", 0, 0, 640, 480))

    monkeypatch.setattr(mac, "background_app", open_in_background)
    monkeypatch.setattr(mac, "screenshot", virtual.screenshot)
    monkeypatch.setattr(mac, "execute", AsyncMock(side_effect=BackgroundActionUnavailable("Blocked")))
    monkeypatch.setattr(foreground, "mac_app", AsyncMock(return_value={"opened": "Claude", "pid": 123}))
    monkeypatch.setattr(
        foreground, "screenshot", AsyncMock(return_value=replace(virtual.frame, foreground_window=(123, 5)))
    )
    monkeypatch.setattr(foreground, "execute", AsyncMock())
    provider = ScriptProvider(
        call({"action": "click", "x": 50, "y": 60}),
        call({"action": "click", "x": 50, "y": 60}),
        call({"action": "type", "text": "A draft"}),
        finished(),
        finished(),
    )
    engine = Engine(settings, virtual, provider, desktop_selector=select)
    job = await engine.start(TaskRequest(prompt="Open Claude and draft some text", mode="autonomous"))
    await until(lambda: job.status == "awaiting_approval")
    assert targets == ["mac_background"] and foreground.execute.await_count == 0
    engine.decide(job, "approve")
    await engine.runner
    assert job.status == "completed" and targets == ["mac_background", "native"]
    assert foreground.execute.await_count == 2
    assert sum(event["kind"] == "approval" for event in job.events) == 1

    await engine.start(TaskRequest(prompt="Open a website", mode="autonomous"))
    await engine.runner
    assert targets == ["mac_background", "native", "remote"]
