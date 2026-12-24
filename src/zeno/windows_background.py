"""Control a selected Windows window using UI Automation and window-only capture."""

from __future__ import annotations

import asyncio
import ctypes
import io
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

from . import windows
from .desktop import BackgroundActionUnavailable, DesktopError, NativeDesktop, decode_frame
from .schemas import Action, BackgroundAppAction, Frame


@dataclass(frozen=True)
class Window:
    id: int
    pid: int
    app: str
    title: str
    bounds: tuple[int, int, int, int]

    def public(self) -> dict:
        return {"id": self.id, "app": self.app, "title": self.title}


class WindowsBackgroundDesktop(NativeDesktop):
    name = "Your Windows PC · background control"
    background = True

    def __init__(self):
        super().__init__()
        self.reset_target()

    def reset_target(self):
        self.target: Window | None = None
        self.app_name: str | None = None
        self.focused: tuple[int, ...] | None = None
        self.select_all = False
        self.cursor = None
        self.capture_size = (1280, 800)

    async def start(self):
        if sys.platform != "win32":
            raise DesktopError("Windows background control requires a Windows PC.")
        windows.configure_dpi()
        self._require_desktop()
        try:
            import comtypes
            import win32api
            import win32gui
            import win32process
            import win32ui
            from comtypes.client import CreateObject, GetModule
            from pywintypes import error as win32_error
        except ImportError:
            raise DesktopError("Install Zeno's Windows native dependencies.") from None
        self.comtypes, self.CreateObject = comtypes, CreateObject
        self.uia = GetModule("UIAutomationCore.dll")
        self.api, self.gui, self.process, self.gdi = win32api, win32gui, win32process, win32ui
        self.window_errors = (OSError, win32_error)
        self.print_window = ctypes.windll.user32.PrintWindow
        self.print_window.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
        self.print_window.restype = ctypes.c_int
        self.is_hung = ctypes.windll.user32.IsHungAppWindow
        self.is_hung.argtypes = [ctypes.c_void_p]
        self.is_hung.restype = ctypes.c_int
        self.query_image = ctypes.windll.kernel32.QueryFullProcessImageNameW
        self.query_image.argtypes = [
            ctypes.c_void_p,
            windows.DWORD,
            ctypes.c_wchar_p,
            ctypes.POINTER(windows.DWORD),
        ]
        self.query_image.restype = ctypes.c_int

    @staticmethod
    def _require_desktop():
        try:
            windows.require_interactive_desktop()
        except OSError as error:
            raise DesktopError(str(error)) from None

    def _app_name(self, pid: int, title: str) -> str:
        try:
            handle = self.api.OpenProcess(0x1000, False, pid)  # Query limited process information.
            try:
                size = windows.DWORD(1024)
                path_buffer = ctypes.create_unicode_buffer(size.value)
                if not self.query_image(int(handle), 0, path_buffer, ctypes.byref(size)):
                    return title
                path = Path(path_buffer.value)
            finally:
                handle.Close()
            return path.stem if path.stem.casefold() != "applicationframehost" else title
        except self.window_errors:
            return title

    def _window(self, handle: int) -> Window | None:
        if not self.gui.IsWindowVisible(handle) or self.gui.IsIconic(handle):
            return None
        title = self.gui.GetWindowText(handle)
        if not title:
            return None
        _, pid = self.process.GetWindowThreadProcessId(handle)
        left, top, right, bottom = self.gui.GetWindowRect(handle)
        if right - left < 80 or bottom - top < 50:
            return None
        return Window(handle, pid, self._app_name(pid, title), title, (left, top, right, bottom))

    def _windows(self) -> list[Window]:
        self._require_desktop()
        result = []

        def collect(handle, _):
            try:
                window = self._window(handle)
                if window:
                    result.append(window)
            except self.window_errors:
                pass  # The application can close its window during enumeration.

        self.gui.EnumWindows(collect, None)
        return result

    @staticmethod
    def _matches(window: Window, app: str) -> bool:
        app = app.casefold()
        aliases = {
            "google chrome": {"chrome"},
            "microsoft edge": {"msedge"},
            "calculator": {"calculator", "calculatorapp"},
            "file explorer": {"explorer"},
            "windows settings": {"systemsettings"},
            "visual studio code": {"code"},
            "microsoft word": {"winword"},
            "microsoft excel": {"excel"},
        }
        return window.app.casefold() in {app, *aliases.get(app, set())} or window.title.casefold() == app

    def _select(self, window: Window) -> dict:
        self.reset_target()
        self.target = window
        self.app_name = window.app
        return {"selected": window.public(), "message": "Use local coordinates in this window's screenshot."}

    async def background_app(self, action: BackgroundAppAction) -> dict:
        async with self.lock:
            available = await asyncio.to_thread(self._windows)
            if action.action == "list":
                return {
                    "applications": await asyncio.to_thread(self._installed_names),
                    "windows": [window.public() for window in available[:40]],
                }
            if action.action == "select":
                target = next((window for window in available if window.id == action.window_id), None)
                if target is None or (self.app_name and not self._matches(target, self.app_name)):
                    return {
                        "error": "List the intended application's visible windows and select its window ID."
                    }
                return self._select(target)
            app = action.app or self.app_name
            matches = [window for window in available if not app or self._matches(window, app)]
            if action.action == "open" and not matches:
                try:
                    installed = await asyncio.to_thread(windows.installed_apps)
                except (OSError, ValueError, subprocess.SubprocessError):
                    return {"error": "Windows could not list installed Start menu apps."}
                entry = installed.get(app.casefold())
                if not entry:
                    return {"error": "Use the exact Start menu name or open the window yourself."}
                try:
                    await asyncio.to_thread(windows.launch_app_background, entry[1])
                except OSError as error:
                    return {"error": str(error)}
                for _ in range(12):
                    await asyncio.sleep(0.25)
                    available = await asyncio.to_thread(self._windows)
                    matches = [window for window in available if self._matches(window, app)]
                    if matches:
                        break
            if len(matches) == 1 and app:
                return self._select(matches[0])
            self.reset_target()
            self.app_name = app
            return {
                "windows": [window.public() for window in matches[:40]],
                "message": "Select a window by its ID. Restore it first if it is minimized.",
            }

    @staticmethod
    def _installed_names():
        try:
            return sorted(name for name, _ in windows.installed_apps().values())[:250]
        except (ValueError, OSError, subprocess.SubprocessError):
            return []

    def _window_frame(self, window: Window) -> Image.Image:
        left, top, right, bottom = window.bounds
        width, height = right - left, bottom - top
        if width * height > 20_000_000 or self.is_hung(window.id):
            raise DesktopError("The selected Windows application is busy or its window is too large.")
        device = self.gui.GetWindowDC(window.id)
        if not device:
            raise DesktopError("Windows could not open the selected window for capture.")
        memory = bitmap = None
        try:
            source = self.gdi.CreateDCFromHandle(device)
            memory = source.CreateCompatibleDC()
            bitmap = self.gdi.CreateBitmap()
            bitmap.CreateCompatibleBitmap(source, width, height)
            memory.SelectObject(bitmap)
            # PW_RENDERFULLCONTENT asks DWM-backed applications to render their full window.
            if not self.print_window(window.id, memory.GetSafeHdc(), 2):
                raise BackgroundActionUnavailable(
                    "The selected app does not support background window capture."
                )
            pixels = bitmap.GetBitmapBits(True)
            image = Image.frombytes("RGB", (width, height), pixels, "raw", "BGRX", 0, 1)
            if image.getbbox() is None:
                raise BackgroundActionUnavailable("The selected app returned a blank background capture.")
            return image
        finally:
            if memory is not None:
                memory.DeleteDC()
            if bitmap is not None:
                self.gui.DeleteObject(bitmap.GetHandle())
            self.gui.ReleaseDC(window.id, device)

    def _capture_selected(self) -> Frame:
        if self.target:
            self._require_desktop()
            try:
                window = self._window(self.target.id)
            except self.window_errors:
                window = None
            if window and window.pid == self.target.pid:
                try:
                    image = self._window_frame(window)
                except self.window_errors:
                    raise DesktopError("Windows could not capture the selected application window.") from None
                self.target = window
                image.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
            else:
                self.reset_target()
                image = self._placeholder("Restore the selected window or choose another one.")
        else:
            image = self._placeholder("Choose an open Windows application and its window.")
        self.capture_size = image.size
        output = io.BytesIO()
        image.save(output, "PNG")
        return decode_frame(output.getvalue())

    @staticmethod
    def _placeholder(message: str) -> Image.Image:
        image = Image.new("RGB", (1280, 800), "#f3f5fa")
        draw = ImageDraw.Draw(image)
        draw.text((48, 55), "Zeno — Windows background control", fill="#26334d")
        draw.text((48, 91), message, fill="#26334d")
        return image

    async def _capture(self) -> Frame:
        return await asyncio.to_thread(self._capture_selected)

    def _path_at(self, automation, root, x: int, y: int):
        walker = automation.ControlViewWalker
        best = []
        remaining = 400

        def visit(element, parents):
            nonlocal best, remaining
            remaining -= 1
            rect = element.CurrentBoundingRectangle
            has_bounds = rect.right > rect.left and rect.bottom > rect.top
            if has_bounds and not (rect.left <= x < rect.right and rect.top <= y < rect.bottom):
                return
            path = [element, *parents]
            if has_bounds and not element.CurrentIsOffscreen and len(path) > len(best):
                best = path
            if len(path) >= 24 or remaining <= 0:
                return
            child = walker.GetFirstChildElement(element)
            while child and remaining > 0:
                visit(child, path)
                child = walker.GetNextSiblingElement(child)

        visit(root, [])
        return best

    def _pattern(self, element, name):
        try:
            pattern = element.GetCurrentPattern(getattr(self.uia, f"UIA_{name}PatternId"))
            return (
                pattern.QueryInterface(getattr(self.uia, f"IUIAutomation{name}Pattern")) if pattern else None
            )
        except self.comtypes.COMError:
            return None

    def _editable(self, element):
        if element.CurrentControlType not in (
            self.uia.UIA_EditControlTypeId,
            self.uia.UIA_DocumentControlTypeId,
        ):
            return None
        if element.CurrentIsPassword or not element.CurrentIsEnabled:
            return None
        pattern = self._pattern(element, "Value")
        return pattern if pattern and not pattern.CurrentIsReadOnly else None

    def _selected_editor(self, automation, root):
        if self.focused is None:
            raise BackgroundActionUnavailable(
                "Click a supported editable field in the selected window first."
            )
        elements = root.FindAll(self.uia.TreeScope_Descendants, automation.CreateTrueCondition())
        for index in range(elements.Length):
            element = elements.GetElement(index)
            if tuple(element.GetRuntimeId()) == self.focused:
                value = self._editable(element)
                if value is not None and not element.CurrentIsOffscreen:
                    return value
                break
        raise BackgroundActionUnavailable(
            "The selected field is no longer editable. Inspect the window again."
        )

    def _perform(self, action: Action):
        if self.target is None:
            raise BackgroundActionUnavailable("Select a Windows application window first.")
        current = self._window(self.target.id)
        if current is None or current.pid != self.target.pid or current.bounds != self.target.bounds:
            raise BackgroundActionUnavailable("The selected window moved or closed. Inspect it again.")
        if action.action == "move":
            self.cursor = (action.x, action.y)
            return
        self.comtypes.CoInitializeEx(0)  # UI Automation client work runs in a separate MTA thread.
        automation = root = None
        try:
            automation = self.CreateObject(self.uia.CUIAutomation, interface=self.uia.IUIAutomation)
            root = automation.ElementFromHandle(current.id)
            if not root or root.CurrentProcessId != current.pid:
                raise BackgroundActionUnavailable("Could not match the selected window to UI Automation.")
            self._operate(automation, root, current, action)
        except self.comtypes.COMError:
            raise BackgroundActionUnavailable(
                "Windows rejected this app control. Inspect the window again."
            ) from None
        finally:
            del root, automation
            self.comtypes.CoUninitialize()

    def _operate(self, automation, root, window: Window, action: Action):
        if action.action == "type":
            value = self._selected_editor(automation, root)
            previous = "" if self.select_all else value.CurrentValue or ""
            value.SetValue(previous + (action.text or ""))
            self.select_all = False
            return
        if action.action == "key" and action.keys == ["CTRL", "A"]:
            self._selected_editor(automation, root)
            self.select_all = True
            return
        if action.action not in {"click", "scroll"}:
            raise BackgroundActionUnavailable("Use the window's accessible buttons and text fields.")
        width, height = self.capture_size
        left, top, right, bottom = window.bounds
        x = left + action.x * (right - left) // width
        y = top + action.y * (bottom - top) // height
        self.cursor = (action.x, action.y)
        path = self._path_at(automation, root, x, y)
        if action.action == "scroll":
            self._scroll(path, action)
            return
        for element in path:
            if self._editable(element):
                self.focused = tuple(element.GetRuntimeId())
                self.select_all = False
                return
            if not element.CurrentIsEnabled or element.CurrentIsPassword:
                continue
            for name, method in (("Invoke", "Invoke"), ("Toggle", "Toggle"), ("SelectionItem", "Select")):
                pattern = self._pattern(element, name)
                if pattern:
                    getattr(pattern, method)()
                    self.focused = None
                    self.select_all = False
                    return
        raise BackgroundActionUnavailable(
            "This position has no accessible clickable control in the selected window."
        )

    def _scroll(self, path, action):
        horizontal = action.direction in {"left", "right"}
        amount = (
            self.uia.ScrollAmount_SmallIncrement
            if action.direction in {"right", "down"}
            else self.uia.ScrollAmount_SmallDecrement
        )
        none = self.uia.ScrollAmount_NoAmount
        for element in path:
            pattern = self._pattern(element, "Scroll")
            if not pattern or not (
                pattern.CurrentHorizontallyScrollable if horizontal else pattern.CurrentVerticallyScrollable
            ):
                continue
            for _ in range(action.amount):
                pattern.Scroll(amount if horizontal else none, none if horizontal else amount)
            return
        raise BackgroundActionUnavailable("This window has no accessible scrollbar at that point.")

    async def _execute(self, action: Action):
        if action.action == "wait":
            await asyncio.sleep(action.seconds)
        elif action.action != "screenshot":
            self._require_desktop()
            try:
                await asyncio.to_thread(self._perform, action)
            except self.window_errors:
                raise BackgroundActionUnavailable(
                    "The selected Windows application is unavailable."
                ) from None
            await asyncio.sleep(0.35)

    async def close(self):
        self.reset_target()
