import io
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from helpers import FakeDesktop, ScriptProvider, call, finished, until
from PIL import Image

from zeno.app import create_app
from zeno.config import Settings
from zeno.desktop import DesktopError, NativeDesktop, decode_frame
from zeno.engine import Engine
from zeno.schemas import Action, Frame, TaskRequest


class StubMac(NativeDesktop):
    async def start(self):
        self.name = "Your Mac"

    @staticmethod
    def mac_permissions(request=False):
        return {"accessibility": True, "screen_recording": True}

    async def _capture(self):
        return FakeDesktop().frame

    async def _execute(self, action):
        pass


def test_switch_to_mac_requires_opt_in_and_can_return_to_browser(tmp_path, monkeypatch):
    monkeypatch.setattr("zeno.app.NativeDesktop", StubMac)
    settings = Settings(data_dir=tmp_path, allow_native=True)
    with TestClient(create_app(settings, FakeDesktop(), ScriptProvider())) as client:
        assert client.post("/api/desktop", json={"backend": "native"}).status_code == 401
        client.headers["X-Zeno-Token"] = settings.access_token
        assert client.post("/api/desktop", json={"backend": "native"}).json()["backend"] == "native"
        assert client.get("/api/state").json()["computer"] == "Your Mac"
        assert settings.backend == "native"
        assert client.post("/api/desktop", json={"backend": "browser"}).json()["backend"] == "browser"
        assert settings.backend == "browser"


def test_disabled_or_denied_mac_controller_keeps_browser(tmp_path, monkeypatch):
    class DeniedMac(StubMac):
        @staticmethod
        def mac_permissions(request=False):
            return {"accessibility": False, "screen_recording": True}

    monkeypatch.setattr("zeno.app.NativeDesktop", DeniedMac)
    monkeypatch.setattr("zeno.app.sys.platform", "darwin")
    settings = Settings(data_dir=tmp_path, allow_native=False)
    with TestClient(create_app(settings, FakeDesktop(), ScriptProvider())) as client:
        client.headers["X-Zeno-Token"] = settings.access_token
        assert client.post("/api/desktop", json={"backend": "native"}).status_code == 403
        settings.allow_native = True
        assert client.post("/api/desktop", json={"backend": "native"}).status_code == 409
        assert client.get("/api/state").json()["backend"] == "browser"


@pytest.mark.skipif(sys.platform != "darwin", reason="Mac coordinate convention")
async def test_retina_capture_and_input_share_logical_coordinates():
    actions = []
    desktop = NativeDesktop()
    desktop.gui = SimpleNamespace(
        screenshot=lambda: Image.new("RGB", (1600, 1000), "white"),
        size=lambda: (800, 500),
        failSafeCheck=lambda: None,
        FailSafeException=RuntimeError,
        click=lambda x, y, **kw: actions.append((x, y, kw)),
        hotkey=lambda *keys: actions.append(keys),
    )
    frame = await desktop.screenshot()
    assert (frame.width, frame.height) == (800, 500)
    await desktop.execute(Action(action="right_click", x=400, y=250))
    await desktop.execute(Action(action="key", keys=["META", "S"]))
    assert actions == [(400, 250, {"button": "right"}), ("command", "s")]
    with pytest.raises(ValueError, match="outside"):
        await desktop.execute(Action(action="click", x=800, y=20))


@pytest.mark.skipif(sys.platform != "darwin", reason="Mac application launch")
async def test_mac_app_launch_only_resolves_installed_application_names(monkeypatch):
    desktop = NativeDesktop()
    calls = []
    desktop.gui = SimpleNamespace(failSafeCheck=lambda: None, FailSafeException=RuntimeError)
    monkeypatch.setattr(
        desktop, "installed_mac_apps", lambda: {"calculator": Path("/System/Applications/Calculator.app")}
    )
    monkeypatch.setattr("zeno.desktop.subprocess.run", lambda args, **kwargs: calls.append(args))
    pids = iter([None, 123])
    monkeypatch.setattr(desktop, "_running_bundle_pid", lambda path: next(pids))
    foreground = iter([None, (321, 7), (123, 5)])
    monkeypatch.setattr(desktop, "foreground_window", lambda: next(foreground))
    assert (await desktop.mac_app())["applications"] == ["Calculator"]
    assert "error" in await desktop.mac_app("--args")
    assert not calls
    assert await desktop.mac_app("Calculator") == {"opened": "Calculator", "pid": 123}
    assert calls == [["/usr/bin/open", "-a", "/System/Applications/Calculator.app"]]
    assert next(foreground, None) is None


def test_desktop_change_detection_rejects_unrelated_screen():
    def frame(color):
        output = io.BytesIO()
        Image.new("RGB", (80, 60), color).save(output, format="PNG")
        return decode_frame(output.getvalue())

    assert NativeDesktop.same_screen(frame("white"), frame("white"))
    assert not NativeDesktop.same_screen(frame("white"), frame("black"))


async def test_mac_handoff_waits_for_the_selected_window(monkeypatch):
    raises = []
    selected = object()
    bundle = SimpleNamespace(path=lambda: "/System/Applications/TextEdit.app")
    running_app = SimpleNamespace(bundleURL=lambda: bundle)
    monkeypatch.setattr("zeno.desktop.sys.platform", "darwin")
    monkeypatch.setitem(
        sys.modules,
        "AppKit",
        SimpleNamespace(
            NSRunningApplication=SimpleNamespace(
                runningApplicationWithProcessIdentifier_=lambda pid: running_app
            )
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "Quartz",
        SimpleNamespace(
            kCGWindowListOptionIncludingWindow=8,
            CGWindowListCopyWindowInfo=lambda option, window_id: [
                {
                    "kCGWindowNumber": window_id,
                    "kCGWindowOwnerPID": 123,
                    "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 600, "Height": 400},
                }
            ],
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "ApplicationServices",
        SimpleNamespace(
            AXUIElementCreateApplication=lambda pid: object(),
            AXUIElementSetMessagingTimeout=lambda app, timeout: None,
            AXUIElementSetAttributeValue=lambda *args: None,
            AXUIElementPerformAction=lambda window, action: raises.append((window, action)),
        ),
    )
    monkeypatch.setattr("zeno.desktop.mac_ax_window", lambda *args: selected)
    monkeypatch.setattr("zeno.desktop.subprocess.run", lambda *args, **kwargs: None)
    desktop = NativeDesktop()
    foreground = iter([(123, 6), (123, 5)])
    monkeypatch.setattr(desktop, "foreground_window", lambda: next(foreground))

    await desktop.focus_window(123, 5)

    assert raises == [(selected, "AXRaise")]
    assert next(foreground, None) is None


def test_mac_click_accepts_animation_away_from_the_target():
    def frame(color, target, window=(123, 5)):
        image = Image.new("RGB", (240, 160), color)
        image.paste(target, (0, 0, 80, 80))
        output = io.BytesIO()
        image.save(output, format="PNG")
        return Frame(output.getvalue(), 240, 160, foreground_window=window)

    click = Action(action="click", x=40, y=40)
    before = frame("black", "white")
    assert NativeDesktop.same_screen(before, frame("red", "white"), click)
    assert not NativeDesktop.same_screen(before, frame("red", "blue"), click)
    assert not NativeDesktop.same_screen(before, frame("black", "white", (123, 6)), click)


@pytest.mark.parametrize("restorable", [True, False])
async def test_dashboard_reply_returns_to_exact_foreground_window(tmp_path, monkeypatch, restorable):
    monkeypatch.setattr("zeno.engine.sys.platform", "darwin")
    desktop = NativeDesktop()
    target = (123, 5)
    wrong_window = (123, 6)
    foreground = target
    fixture = FakeDesktop().frame

    async def capture():
        return replace(fixture, foreground_window=foreground)

    async def restore(pid, window_id):
        nonlocal foreground
        assert (pid, window_id) == target
        if not restorable:
            raise DesktopError("The selected window has closed.")
        foreground = target

    monkeypatch.setattr(desktop, "installed_mac_apps", lambda: {"textedit": Path("/TextEdit.app")})
    monkeypatch.setattr(desktop, "mac_app", AsyncMock(return_value={"opened": "TextEdit", "pid": target[0]}))
    monkeypatch.setattr(desktop, "screenshot", capture)
    monkeypatch.setattr(desktop, "foreground_window", lambda: foreground)
    monkeypatch.setattr(desktop, "focus_window", AsyncMock(side_effect=restore))
    monkeypatch.setattr(desktop, "execute", AsyncMock())
    provider = ScriptProvider(
        call({"kind": "question", "question": "What should I type?"}, "ask_user"),
        call({"action": "type", "text": "Fixture"}),
        finished("Done"),
    )
    engine = Engine(Settings(data_dir=tmp_path, backend="native", allow_native=True), desktop, provider)
    job = await engine.start(TaskRequest(prompt="Open TextEdit on my Mac."))
    await until(lambda: job.status == "awaiting_approval")
    foreground = wrong_window
    engine.decide(job, "Fixture")
    await engine.runner

    desktop.focus_window.assert_awaited_once_with(*target)
    if restorable:
        assert job.status == "completed"
        desktop.execute.assert_awaited_once_with(Action(action="type", text="Fixture"))
        assert any("Returned to the original app window" in event["message"] for event in job.events)
    else:
        assert job.status == "failed"
        assert "No further input was sent" in job.summary
        desktop.execute.assert_not_awaited()
