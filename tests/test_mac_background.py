from types import SimpleNamespace

import pytest
from helpers import FakeDesktop, ScriptProvider, finished

from zeno.config import Settings
from zeno.engine import Engine
from zeno.mac_background import BackgroundActionUnavailable, MacBackgroundDesktop, Window
from zeno.routing import explicit_physical_cursor
from zeno.schemas import Action, TaskRequest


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
