"""Windows desktop integration using the standard Windows APIs."""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
from pathlib import Path

# Fixed-size Win32 types keep this ABI correct on both 32- and 64-bit CPython.
DWORD = ctypes.c_uint32
WORD = ctypes.c_uint16
LONG = ctypes.c_int32
ULONG_PTR = ctypes.c_size_t


class MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", LONG),
        ("dy", LONG),
        ("mouseData", DWORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("wVk", WORD),
        ("wScan", WORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HardwareInput(ctypes.Structure):
    _fields_ = [("uMsg", DWORD), ("wParamL", WORD), ("wParamH", WORD)]


class InputUnion(ctypes.Union):
    _fields_ = [("mi", MouseInput), ("ki", KeyboardInput), ("hi", HardwareInput)]


class Input(ctypes.Structure):
    _anonymous_ = ("data",)
    _fields_ = [("type", DWORD), ("data", InputUnion)]


def configure_dpi() -> None:
    user32 = ctypes.windll.user32
    try:
        # Per-monitor awareness V2. If another manifest/API already selected DPI awareness,
        # Windows refuses the change; NativeDesktop independently verifies coordinate alignment.
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return
    except (AttributeError, OSError):
        pass
    user32.SetProcessDPIAware()


def require_interactive_desktop() -> None:
    user32 = ctypes.windll.user32
    open_desktop = user32.OpenInputDesktop
    open_desktop.argtypes = [DWORD, ctypes.c_int, DWORD]
    open_desktop.restype = ctypes.c_void_p
    close_desktop = user32.CloseDesktop
    close_desktop.argtypes = [ctypes.c_void_p]
    close_desktop.restype = ctypes.c_int
    get_info = user32.GetUserObjectInformationW
    get_info.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, DWORD, ctypes.POINTER(DWORD)]
    get_info.restype = ctypes.c_int
    error = "Windows desktop is unavailable or locked. Sign in and dismiss any secure UAC prompt."
    handle = open_desktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if not handle:
        raise OSError(error)
    try:
        name = ctypes.create_unicode_buffer(256)
        needed = DWORD()
        if not get_info(handle, 2, name, ctypes.sizeof(name), ctypes.byref(needed)):
            raise OSError(error)
        if name.value.casefold() != "default":
            raise OSError(error)
    finally:
        close_desktop(handle)


def unicode_events(text: str) -> list[Input]:
    encoded = text.encode("utf-16-le")
    events = []
    for offset in range(0, len(encoded), 2):
        unit = int.from_bytes(encoded[offset : offset + 2], "little")
        for flags in (0x0004, 0x0004 | 0x0002):  # KEYEVENTF_UNICODE, optionally KEYUP
            event = Input(type=1)
            event.ki = KeyboardInput(wVk=0, wScan=unit, dwFlags=flags)
            events.append(event)
    return events


def send_unicode(text: str, gui) -> None:
    send_input = ctypes.windll.user32.SendInput
    send_input.argtypes = [ctypes.c_uint, ctypes.POINTER(Input), ctypes.c_int]
    send_input.restype = ctypes.c_uint
    for text_bar in re.split(r"(\r\n|\r|\n|\t)", text):
        if text_bar in {"\r\n", "\r", "\n", "\t"}:
            gui.failSafeCheck()
            gui.press("tab" if text_bar == "\t" else "enter")
            continue
        for offset in range(0, len(text_bar), 32):
            gui.failSafeCheck()
            events = unicode_events(text_bar[offset : offset + 32])
            array = (Input * len(events))(*events)
            sent = send_input(len(events), array, ctypes.sizeof(Input))
            if sent != len(events):
                raise OSError(
                    "Windows rejected keyboard input. Check that the active app is unlocked and "
                    "running at the same privilege level as Zeno."
                )


def scroll_horizontal(clicks: int) -> None:
    # PyAutoGUI aliases horizontal scroll to vertical scroll on Windows.
    event = Input(type=0)
    event.mi = MouseInput(mouseData=ctypes.c_uint32(clicks * 120).value, dwFlags=0x01000)
    send_input = ctypes.windll.user32.SendInput
    send_input.argtypes = [ctypes.c_uint, ctypes.POINTER(Input), ctypes.c_int]
    send_input.restype = ctypes.c_uint
    if send_input(1, ctypes.byref(event), ctypes.sizeof(Input)) != 1:
        raise OSError("Windows rejected horizontal scrolling.")


def installed_apps() -> dict[str, tuple[str, str]]:
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0"
    command = (
        "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
        "@(Get-StartApps | Select-Object Name,AppID) | ConvertTo-Json -Compress"
    )
    response = subprocess.run(
        [str(powershell / "powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True,
        encoding="utf-8-sig",
        check=True,
        timeout=20,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    entries = json.loads(response.stdout or "[]")
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        raise ValueError("Invalid Start menu catalog.")
    applications = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name, app_id = entry.get("Name"), entry.get("AppID")
        if isinstance(name, str) and name.strip() and isinstance(app_id, str) and app_id.strip():
            applications.setdefault(name.casefold(), (name, app_id))
    return applications


def launch_app(app_id: str) -> None:
    # App IDs are resolved from the installed Start menu catalog, never from model-supplied arguments.
    explorer = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "explorer.exe"
    subprocess.Popen(
        [str(explorer), "shell:AppsFolder\\" + app_id],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def launch_app_background(app_id: str) -> None:
    shell_execute = ctypes.windll.shell32.ShellExecuteW
    shell_execute.argtypes = [ctypes.c_void_p, *[ctypes.c_wchar_p] * 4, ctypes.c_int]
    shell_execute.restype = ctypes.c_void_p
    # Applications can still activate themselves after launch.
    result = shell_execute(None, "open", "shell:AppsFolder\\" + app_id, None, None, 4)
    if not result or result <= 32:
        raise OSError("Windows could not open that Start menu app.")
