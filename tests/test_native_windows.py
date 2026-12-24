import ctypes
import json
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image
from pydantic import ValidationError

from zeno import windows
from zeno.config import Settings
from zeno.desktop import NativeDesktop
from zeno.provider import OpenRouter
from zeno.routing import explicit_personal_intent, explicit_web_intent
from zeno.schemas import Action, SaveResult


@pytest.mark.parametrize(
    "task",
    [
        "Open Notepad and write a note",
        "Open Microsoft Edge and visit Wikipedia",
        "Organize C:/Users/Ali/Downloads",
        r"Open C:\Users\Ali\Documents",
        "Change the wallpaper on my Windows PC",
        "Open File Explorer",
        "Open Task Manager",
        "Use Windows Terminal",
    ],
)
def test_windows_personal_tasks(task):
    assert explicit_personal_intent(task)
    assert not explicit_web_intent(task)
    assert not explicit_personal_intent("Explain how to open Windows Settings")
    assert explicit_web_intent("Open Wikipedia and explain artificial intelligence")


def test_windows_input_layout_and_unicode_surrogates():
    assert ctypes.sizeof(windows.Input) == (40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
    events = windows.unicode_events("Aé😀")
    units = [0x41, 0xE9, 0xD83D, 0xDE00]
    assert [event.ki.wScan for event in events] == [unit for unit in units for _ in range(2)]
    assert [event.ki.dwFlags for event in events] == [4, 6] * len(units)
    assert all(event.type == 1 and event.ki.wVk == 0 for event in events)


def test_windows_typing_and_horizontal_scroll_check_input_receipt(monkeypatch):
    events = []
    presses = []

    def send(count, pointer, size):
        assert size == ctypes.sizeof(windows.Input)
        if count == 1:
            event = ctypes.cast(pointer, ctypes.POINTER(windows.Input))[0]
            events.append((event.type, event.mi.dwFlags, event.mi.mouseData))
        else:
            events.extend((event.type, event.ki.dwFlags, event.ki.wScan) for event in pointer)
        return count

    monkeypatch.setattr(
        windows.ctypes, "windll", SimpleNamespace(user32=SimpleNamespace(SendInput=send)), raising=False
    )
    gui = SimpleNamespace(press=presses.append, failSafeCheck=lambda: None)
    windows.send_unicode("Zé\r\n你好\t😀", gui)
    windows.scroll_horizontal(-2)
    assert presses == ["enter", "tab"]
    assert (1, 4, 0x00E9) in events
    assert (1, 4, 0x4F60) in events
    assert (0, 0x1000, ctypes.c_uint32(-240).value) in events

    def reject(*args):
        return 0

    monkeypatch.setattr(windows.ctypes.windll.user32, "SendInput", reject)
    with pytest.raises(OSError, match="rejected"):
        windows.send_unicode("x", gui)


async def test_windows_high_dpi_capture_scales_mouse_and_keyboard(monkeypatch):
    monkeypatch.setattr("zeno.desktop.sys.platform", "win32")
    monkeypatch.setattr(windows, "require_interactive_desktop", lambda: None)
    actions = []
    desktop = NativeDesktop()
    monkeypatch.setattr(desktop, "foreground_window", lambda: (123, 5))
    desktop.gui = SimpleNamespace(
        screenshot=lambda: Image.new("RGB", (3840, 2160), "white"),
        size=lambda: (3840, 2160),
        failSafeCheck=lambda: None,
        FailSafeException=RuntimeError,
        click=lambda x, y, **kwargs: actions.append((x, y)),
        hotkey=lambda *keys: actions.append(keys),
    )
    monkeypatch.setattr(windows, "send_unicode", lambda value, gui: actions.append(value))
    frame = await desktop.screenshot()
    assert (frame.width, frame.height) == (1920, 1080)
    assert frame.foreground_window == (123, 5)
    await desktop.execute(Action(action="click", x=600, y=200))
    await desktop.execute(Action(action="key", keys=["META", "E"]))
    await desktop.execute(Action(action="type", text="Zeno — 你好"))
    assert actions == [(1201, 401), ("win", "e"), "Zeno — 你好"]


def test_windows_application_catalog_preserves_unicode_and_exact_names(monkeypatch):
    app_id = "Windows.Notepad_123!App"
    responses = SimpleNamespace(
        stdout=json.dumps(
            [
                {"Name": "Notepad", "AppID": app_id},
                {"Name": "画图", "AppID": "Paint"},
                {"Name": "", "AppID": "invalid"},
            ],
            ensure_ascii=False,
        )
    )
    calls = []
    monkeypatch.setattr(windows.subprocess, "run", lambda args, **kwargs: responses)
    monkeypatch.setattr(windows.subprocess, "Popen", lambda args, **kwargs: calls.append(args))
    assert windows.installed_apps() == {"notepad": ("Notepad", app_id), "画图": ("画图", "Paint")}
    windows.launch_app(app_id)
    assert calls[0][-1] == f"shell:AppsFolder\\{app_id}"


async def test_windows_application_open_uses_only_the_catalog(monkeypatch):
    monkeypatch.setattr("zeno.desktop.sys.platform", "win32")
    monkeypatch.setattr(windows, "installed_apps", lambda: {"notepad": ("Notepad", "installed-id")})
    monkeypatch.setattr(windows, "require_interactive_desktop", lambda: None)
    calls = []
    monkeypatch.setattr(windows, "launch_app", calls.append)
    desktop = NativeDesktop()
    desktop.gui = SimpleNamespace(failSafeCheck=lambda: None, FailSafeException=RuntimeError)
    assert (await desktop.windows_app())["applications"] == ["Notepad"]
    assert "error" in await desktop.windows_app("shell:AppsFolder\\other")
    assert not calls
    assert (await desktop.windows_app("notepad"))["opened"] == "Notepad"
    assert calls == ["installed-id"]


async def test_windows_provider_only_enables_native_app_tool_in_native_mode(monkeypatch):
    settings = Settings(api_key="test", backend="browser", allow_native=True)
    captured = []

    def respond(request):
        names = {entry["function"]["name"] for entry in json.loads(request.content)["tools"]}
        captured.append(names)
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "Done"}}]
            },
        )

    provider = OpenRouter(settings, httpx.MockTransport(respond))
    monkeypatch.setattr("zeno.provider.sys.platform", "win32")
    try:
        await provider.complete([])
        settings.backend = "native"
        await provider.complete([])
    finally:
        await provider.close()
    assert "windows_app" not in captured[0] and "use_personal_computer" in captured[0]
    assert "windows_app" in captured[1] and "mac_app" not in captured[1] and "browser" not in captured[1]


@pytest.mark.parametrize("name", ["con.txt", "NUL.md", "LPT1.csv", "COM9.report.md"])
def test_reserved_windows_output_filename(name):
    with pytest.raises(ValidationError, match="Windows reserved"):
        SaveResult(filename=name, content="test")
