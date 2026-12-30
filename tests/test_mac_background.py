from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from helpers import FakeDesktop, ScriptProvider, call, finished, until
from PIL import Image

from zeno.config import Settings
from zeno.desktop import NativeDesktop
from zeno.engine import Engine
from zeno.mac_background import BackgroundActionUnavailable, MacBackgroundDesktop, Window
from zeno.routing import explicit_physical_cursor, forbids_physical_cursor
from zeno.schemas import Action, MacBackgroundAppAction, TaskRequest
from zeno.windows_background import Window as WindowsWindow
from zeno.windows_background import WindowsBackgroundDesktop


@pytest.mark.parametrize(
    "prompt",
    [
        "Do not use my physical mouse.",
        "Never move my real cursor.",
        "Open Calculator without using my physical cursor.",
        "I don't want Zeno to use my physical mouse.",
        "Keep my mouse free.",
        "Use your own cursor.",
    ],
)
def test_negated_physical_cursor_request_does_not_switch(prompt):
    assert not explicit_physical_cursor(prompt)
    assert forbids_physical_cursor(prompt)


def test_explicit_physical_cursor_request():
    assert explicit_physical_cursor("Use my physical mouse for this task.")


async def test_background_screenshot_captures_only_the_selected_window(monkeypatch):
    desktop = MacBackgroundDesktop()
    desktop.target = Window(5, 123, "Calculator", "Calculator", 100, 200, 400, 300)
    monkeypatch.setattr(desktop, "_windows", lambda pid: [desktop.target])
    paths = []

    def capture(args, **kwargs):
        assert args[:-1] == ["/usr/sbin/screencapture", "-x", "-o", "-l", "5"]
        path = Path(args[-1])
        paths.append(path)
        Image.new("RGB", (800, 600)).save(path)

    monkeypatch.setattr("zeno.mac_background.subprocess.run", capture)

    frame = await desktop.screenshot()

    assert desktop.capture_size == (frame.width, frame.height) == (800, 600)
    assert frame.foreground_window == (123, 5)
    assert paths and not paths[0].exists()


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


async def test_exact_textedit_read_preserves_digits_and_line_breaks(monkeypatch):
    desktop = MacBackgroundDesktop()
    desktop.target = Window(5, 123, "TextEdit", "Ledger", 0, 0, 640, 480)
    monkeypatch.setattr(desktop, "_ax_window", lambda: ("application", "window"))
    monkeypatch.setattr(desktop, "_document_editor", lambda window: "editor")
    expected = "Item,Units,Price\nKiwis,23,4\n"
    monkeypatch.setattr(desktop, "_get", lambda element, attribute: expected)

    result = await desktop.background_app(MacBackgroundAppAction(action="read_text"))

    assert result == {"window": desktop.target.public(), "text": expected, "truncated": False}


async def test_selecting_textedit_returns_exact_text_with_the_window(monkeypatch):
    desktop = MacBackgroundDesktop()
    window = Window(5, 123, "TextEdit", "Ledger", 0, 0, 640, 480)
    desktop.app_pid = window.pid
    monkeypatch.setattr(desktop, "_window_list", AsyncMock(return_value=[window]))
    monkeypatch.setattr(
        desktop, "_read_document", lambda: {"window": desktop.target.public(), "text": "23,4,5"}
    )

    result = await desktop.background_app(MacBackgroundAppAction(action="select", window_id=window.id))

    assert result["selected"] == window.public()
    assert result["document"]["text"] == "23,4,5"


@pytest.mark.parametrize("old_value", ["", "Existing document"])
def test_unfocused_typing_only_fills_an_empty_textedit_document(monkeypatch, old_value):
    desktop = MacBackgroundDesktop()
    monkeypatch.setattr(desktop, "_ax_window", lambda: ("application", "window"))
    monkeypatch.setattr(
        desktop, "_focused", Mock(side_effect=BackgroundActionUnavailable("Click an editor first."))
    )
    monkeypatch.setattr(desktop, "_document_editor", lambda window: "editor")
    monkeypatch.setattr(desktop, "_get", lambda element, attribute: old_value)
    monkeypatch.setattr(desktop, "_settable", lambda element, attribute: True)
    monkeypatch.setattr(desktop, "_set", Mock(return_value=True))
    action = Action(action="type", text="Test output")

    if old_value:
        with pytest.raises(BackgroundActionUnavailable, match="Click an editor"):
            desktop._perform(action)
        desktop._set.assert_not_called()
    else:
        desktop._perform(action)
        desktop._set.assert_called_once_with("editor", "AXValue", "Test output")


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


@pytest.mark.parametrize(
    "platform, backend, app, default_backend",
    [
        ("darwin", "mac_background", "Slack", "remote"),
        ("win32", "windows_background", "Notepad", "remote"),
        ("darwin", "mac_background", "Slack", "mac_background"),
    ],
)
@pytest.mark.parametrize("mouse_policy", ["allowed", "prompt", "reply"])
async def test_blocked_background_action_respects_task_autonomy(
    tmp_path, monkeypatch, platform, backend, app, default_backend, mouse_policy
):
    monkeypatch.setattr("zeno.engine.sys.platform", platform)
    monkeypatch.setattr(
        NativeDesktop, "installed_mac_apps", lambda: {app.casefold(): Path(f"/Applications/{app}.app")}
    )
    monkeypatch.setattr("zeno.engine.windows.installed_apps", lambda: {app.casefold(): (app, "start-id")})
    settings = Settings(data_dir=tmp_path, backend=default_backend, allow_native=True, prefer_background=True)
    virtual, foreground = FakeDesktop(), NativeDesktop()
    if platform == "darwin":
        background = MacBackgroundDesktop()
        window = Window(5, 123, app, "Draft", 0, 0, 640, 480)
    else:
        background = WindowsBackgroundDesktop()
        window = WindowsWindow(5, 123, app, "Draft", (0, 0, 640, 480))
    start_desktop = virtual if default_backend == "remote" else background
    targets = []

    async def select(selected_backend):
        targets.append(selected_backend)
        settings.backend = selected_backend
        return {"native": foreground, "remote": virtual, backend: background}[selected_backend]

    async def open_in_background(action):
        assert action.app == app
        return background._select(window)

    monkeypatch.setattr(background, "background_app", open_in_background)
    monkeypatch.setattr(background, "screenshot", virtual.screenshot)
    monkeypatch.setattr(background, "execute", AsyncMock(side_effect=BackgroundActionUnavailable("Blocked")))
    monkeypatch.setattr(foreground, "focus_window", AsyncMock())
    monkeypatch.setattr(
        foreground, "screenshot", AsyncMock(return_value=replace(virtual.frame, foreground_window=(123, 5)))
    )
    monkeypatch.setattr(foreground, "execute", AsyncMock())
    actions = []
    if mouse_policy == "reply":
        actions.append(call({"kind": "question", "question": "May I use foreground input?"}, "ask_user"))
    actions.append(call({"action": "click", "x": 50, "y": 60}))
    if mouse_policy == "allowed":
        actions.extend(
            [
                call({"action": "click", "x": 50, "y": 60}),
                call({"action": "type", "text": "A draft"}),
            ]
        )
    provider = ScriptProvider(*actions, finished("Task result"), finished("Next task"))
    engine = Engine(settings, start_desktop, provider, desktop_selector=select)
    prompt = f"Open {app} and draft some text"
    if mouse_policy == "prompt":
        prompt += ". Do not use my physical mouse."
    job = await engine.start(TaskRequest(prompt=prompt))
    if mouse_policy == "reply":
        await until(lambda: job.status == "awaiting_approval")
        engine.decide(job, "Don’t use my mouse.")
    await engine.runner

    assert job.status == "completed" and job.summary == "Task result"
    assert sum(event["kind"] == "approval" for event in job.events) == (mouse_policy == "reply")
    expected = [backend] if default_backend == "remote" else []
    if mouse_policy != "allowed":
        assert targets == expected
        foreground.focus_window.assert_not_awaited()
        foreground.execute.assert_not_awaited()
    else:
        expected.append("native")
        assert targets == expected
        foreground.focus_window.assert_awaited_once_with(123, 5)
        assert foreground.execute.await_count == 2

    await engine.start(TaskRequest(prompt="What is an umbrella?"))
    await engine.runner
    if settings.backend == default_backend and expected and expected[-1] != default_backend:
        expected.append(default_backend)
    assert targets == expected
    assert settings.backend == default_backend


async def test_mouse_restriction_reply_blocks_click_on_already_native_desktop(tmp_path, monkeypatch):
    desktop = NativeDesktop()
    monkeypatch.setattr(desktop, "screenshot", FakeDesktop().screenshot)
    monkeypatch.setattr(desktop, "execute", AsyncMock())
    provider = ScriptProvider(
        call({"action": "screenshot"}),
        call({"kind": "question", "question": "How should I continue?"}, "ask_user"),
        call({"action": "click", "x": 50, "y": 60}),
        finished("Done"),
    )
    engine = Engine(Settings(data_dir=tmp_path, backend="native"), desktop, provider)
    job = await engine.start(TaskRequest(prompt="Inspect this screen and wait for my instruction."))
    await until(lambda: job.status == "awaiting_approval")
    engine.decide(job, "Don't use my mouse.")
    await engine.runner

    assert job.status == "completed"
    assert all(not invocation.args[0].mutates for invocation in desktop.execute.await_args_list)
    assert any(event["kind"] == "denied" for event in job.events)
