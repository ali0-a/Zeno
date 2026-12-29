"""Control one macOS application window through Accessibility, without global input."""

from __future__ import annotations

import asyncio
import io
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw

from .desktop import BackgroundActionUnavailable, DesktopError, NativeDesktop, decode_frame, mac_ax_window
from .schemas import Action, Frame, MacBackgroundAppAction


@dataclass(frozen=True)
class Window:
    id: int
    pid: int
    app: str
    title: str
    x: float
    y: float
    width: float
    height: float

    def public(self):
        return {"id": self.id, "app": self.app, "title": self.title}


class MacBackgroundDesktop(NativeDesktop):
    name = "Your Mac · background control"
    background = True

    def __init__(self):
        super().__init__()
        self.target: Window | None = None
        self.app_pid: int | None = None
        self.focused = None
        self.capture_size = (1280, 800)
        self.select_all = False
        self.accessibility_pid: int | None = None

    async def start(self) -> None:
        if sys.platform != "darwin":
            raise DesktopError("Background application control is available on macOS.")
        if not all(self.mac_permissions().values()):
            raise DesktopError("Enable Zeno's Mac control and Screen Recording permissions.")
        try:
            import AppKit
            import ApplicationServices as AX
            import Quartz
        except ImportError:
            raise DesktopError("Install the Mac background-control dependencies and restart Zeno.") from None
        self.AX, self.Quartz, self.AppKit = AX, Quartz, AppKit

    def _window(self, raw) -> Window | None:
        bounds = raw.get("kCGWindowBounds", {})
        width, height = bounds.get("Width", 0), bounds.get("Height", 0)
        if raw.get("kCGWindowLayer") != 0 or width < 100 or height < 70:
            return None
        return Window(
            int(raw["kCGWindowNumber"]),
            int(raw["kCGWindowOwnerPID"]),
            str(raw.get("kCGWindowOwnerName") or ""),
            str(raw.get("kCGWindowName") or "Untitled"),
            float(bounds["X"]),
            float(bounds["Y"]),
            float(width),
            float(height),
        )

    def _windows(self, pid: int):
        raw_windows = self.Quartz.CGWindowListCopyWindowInfo(
            self.Quartz.kCGWindowListOptionAll, self.Quartz.kCGNullWindowID
        )
        windows = []
        for raw in raw_windows or []:
            if raw.get("kCGWindowOwnerPID") == pid:
                window = self._window(raw)
                if window:
                    windows.append(window)
        return windows

    async def _window_list(self, pid: int):
        return await asyncio.to_thread(self._windows, pid)

    def _running_apps(self):
        result = {}
        for app in self.AppKit.NSWorkspace.sharedWorkspace().runningApplications():
            name = app.localizedName()
            if name and app.activationPolicy() == 0:
                result[str(name).casefold()] = (str(name), int(app.processIdentifier()))
        return result

    async def _open_window(self, path: Path) -> list[Window]:
        pid = self._running_bundle_pid(path)
        if pid is not None:
            windows = await self._window_list(pid)
            if windows:
                return windows

        try:
            await asyncio.to_thread(
                subprocess.run,
                ["/usr/bin/open", "-g", "-a", str(path)],
                check=True,
                timeout=12,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (subprocess.SubprocessError, OSError):
            raise DesktopError("macOS could not open that application in the background.") from None

        # Launch Services can return before the process or its first window exists.
        for _ in range(40):
            pid = self._running_bundle_pid(path)
            if pid is not None:
                windows = await self._window_list(pid)
                if windows:
                    return windows
            await asyncio.sleep(0.25)
        raise DesktopError("macOS did not expose an application window after launch.")

    def _select(self, window: Window):
        self.target = window
        self.app_pid = window.pid
        self.focused = None
        self.cursor = None
        self.select_all = False
        return {
            "selected": window.public(),
            "message": "Use the window screenshot and its local coordinates.",
        }

    def reset_target(self):
        self.target = None
        self.app_pid = None
        self.focused = None
        self.cursor = None
        self.select_all = False
        self.accessibility_pid = None

    async def _select_for_action(self, window: Window) -> dict:
        result = self._select(window)
        if window.app != "TextEdit":
            return result
        try:
            document = await asyncio.to_thread(self._read_document)
        except BackgroundActionUnavailable:
            return result
        result["document"] = document
        result["message"] = (
            "Use the exact Accessibility text in document.text as data. "
            "If the document is empty and the user requested text here, use computer type directly. "
            "TextEdit can accept background typing without a click or visible caret."
        )
        return result

    async def background_app(self, action: MacBackgroundAppAction) -> dict:
        async with self.lock:
            if action.action == "read_text":
                try:
                    return await asyncio.to_thread(self._read_document)
                except BackgroundActionUnavailable as error:
                    return {"error": str(error)}
            if action.action == "list":
                installed = self.installed_mac_apps()
                running = self._running_apps()
                return {
                    "applications": sorted(path.stem for path in installed.values())[:250],
                    "running": sorted(name for name, _ in running.values()),
                }
            if action.action == "select":
                if self.app_pid is None:
                    return {"error": "Choose an application first."}
                for window in await self._window_list(self.app_pid):
                    if window.id == action.window_id:
                        return await self._select_for_action(window)
                return {"error": "That window is no longer available. List windows again."}
            windows = None
            if action.app:
                name = action.app.strip().casefold()
                path = self.installed_mac_apps().get(name)
                if action.action == "open" and path:
                    try:
                        windows = await self._open_window(path)
                    except DesktopError as error:
                        return {"error": str(error)}
                    pid = windows[0].pid
                else:
                    match = self._running_apps().get(name)
                    pid = match[1] if match else self._running_bundle_pid(path) if path else None
                    if pid is None:
                        return {"error": "App not running. Choose the exact installed app name and open it."}
                if self.app_pid != pid:
                    self.reset_target()
                self.app_pid = pid
            if self.app_pid is None:
                return {"error": "Choose an installed or running application first."}
            if windows is None:
                windows = await self._window_list(self.app_pid)
            if len(windows) == 1:
                return await self._select_for_action(windows[0])
            return {
                "windows": [item.public() for item in windows[:40]],
                "message": "Select the intended window by ID.",
            }

    def _placeholder(self, text: str) -> Frame:
        self.capture_size = (1280, 800)
        image = Image.new("RGB", self.capture_size, "#f3f5fa")
        draw = ImageDraw.Draw(image)
        draw.text((48, 55), "Zeno — Mac background control", fill="#26334d")
        draw.text((48, 91), text, fill="#26334d")
        output = io.BytesIO()
        image.save(output, "PNG")
        return decode_frame(output.getvalue())

    def _capture_selected(self) -> Frame:
        if self.target is None:
            return self._placeholder(
                "Choose an installed app and its window. Your physical cursor stays free."
            )
        for window in self._windows(self.target.pid):
            if window.id != self.target.id:
                continue
            self.target = window
            try:
                with tempfile.TemporaryDirectory(prefix="zeno-window-") as directory:
                    path = Path(directory) / "window.png"
                    subprocess.run(
                        ["/usr/sbin/screencapture", "-x", "-o", "-l", str(window.id), str(path)],
                        check=True,
                        timeout=5,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    with Image.open(path) as picture:
                        picture = picture.convert("RGB")
                        picture.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                        output = io.BytesIO()
                        picture.save(output, "PNG", compress_level=1)
            except (OSError, subprocess.SubprocessError):
                raise BackgroundActionUnavailable(
                    "The selected application window cannot be captured in the background."
                ) from None
            self.capture_size = picture.size
            return Frame(output.getvalue(), *self.capture_size, foreground_window=(window.pid, window.id))
        self.reset_target()
        return self._placeholder(
            "The selected window has closed or is no longer available. List windows to continue."
        )

    async def _capture(self) -> Frame:
        return await asyncio.to_thread(self._capture_selected)

    # Accessibility attributes operate on the named application, never the system-wide pointer.
    def _get(self, element, attribute):
        status, value = self.AX.AXUIElementCopyAttributeValue(element, attribute, None)
        return value if status == 0 else None

    def _settable(self, element, attribute):
        status, allowed = self.AX.AXUIElementIsAttributeSettable(element, attribute, None)
        return status == 0 and allowed

    def _set(self, element, attribute, value):
        return self.AX.AXUIElementSetAttributeValue(element, attribute, value) == 0

    def _actions(self, element):
        status, actions = self.AX.AXUIElementCopyActionNames(element, None)
        return list(actions or []) if status == 0 else []

    def _geometry(self, element):
        point = self._get(element, "AXPosition")
        size = self._get(element, "AXSize")
        if point is None or size is None:
            return None
        valid_point, position = self.AX.AXValueGetValue(point, self.AX.kAXValueCGPointType, None)
        valid_size, dimensions = self.AX.AXValueGetValue(size, self.AX.kAXValueCGSizeType, None)
        if not (valid_point and valid_size):
            return None
        return float(position.x), float(position.y), float(dimensions.width), float(dimensions.height)

    def _ax_window(self):
        if self.target is None:
            raise BackgroundActionUnavailable("Select an application window before operating it.")
        application = self.AX.AXUIElementCreateApplication(self.target.pid)
        self.AX.AXUIElementSetMessagingTimeout(application, 1.5)
        if self.accessibility_pid != self.target.pid:
            # Electron exposes its web controls to assistive clients through this attribute.
            self._set(application, "AXManualAccessibility", True)
            self.accessibility_pid = self.target.pid
        bounds = (self.target.x, self.target.y, self.target.width, self.target.height)
        return application, mac_ax_window(self.AX, application, bounds, self.target.title)

    def _belongs(self, element, window):
        if not element:
            return False
        status, pid = self.AX.AXUIElementGetPid(element, None)
        if status != 0 or self.target is None or int(pid) != self.target.pid:
            return False
        owner = self._get(element, "AXWindow")
        return element == window or owner == window

    def _ancestors(self, element, window):
        for _ in range(25):
            if element is None or element == window or not self._belongs(element, window):
                break
            yield element
            parent = self._get(element, "AXParent")
            if parent == element:
                break
            element = parent

    def _point(self, action):
        if self.target is None:
            raise BackgroundActionUnavailable("Select an application window first.")
        width, height = self.capture_size
        return (
            self.target.x + action.x * self.target.width / width,
            self.target.y + action.y * self.target.height / height,
        )

    def _hit(self, application, window, x, y):
        status, item = self.AX.AXUIElementCopyElementAtPosition(application, x, y, None)
        if status == 0 and self._belongs(item, window):
            return item
        # An overlapping foreground app may defeat hit testing. Search just the selected
        # window's accessibility descendants, never the other application's controls.
        stack = [(window, 0)]
        best = None
        score = (-1, -float("inf"))
        examined = 0
        while stack and examined < 400:
            element, depth = stack.pop()
            examined += 1
            bounds = self._geometry(element)
            if bounds:
                left, top, width, height = bounds
                if not (left <= x < left + width and top <= y < top + height):
                    continue
                rank = (depth, -(width * height))
                if element != window and rank > score:
                    score = rank
                    best = element
            if depth < 25:
                children = self._get(element, "AXChildren") or []
                stack.extend((child, depth + 1) for child in reversed(children[:100]))
        if best is None or not self._belongs(best, window):
            raise BackgroundActionUnavailable(
                "This position has no accessible control in the selected app window."
            )
        return best

    def _editable(self, element):
        role = self._get(element, "AXRole")
        return role in {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"} and (
            self._get(element, "AXSubrole") != "AXSecureTextField"
            and (self._settable(element, "AXSelectedText") or self._settable(element, "AXValue"))
        )

    def _focused(self, application, window):
        candidate = self.focused or self._get(application, "AXFocusedUIElement")
        if not self._belongs(candidate, window) or not self._editable(candidate):
            raise BackgroundActionUnavailable("Click an editable text field in the selected window first.")
        return candidate

    def _document_editor(self, window):
        if self.target is None:
            raise BackgroundActionUnavailable("Select a TextEdit document first.")
        app = self.AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(self.target.pid)
        if not app or app.bundleIdentifier() != "com.apple.TextEdit":
            raise BackgroundActionUnavailable("Exact document access is available in TextEdit.")
        nodes = [window]
        editor = None
        for _ in range(400):
            if not nodes:
                if editor is not None:
                    return editor
                break
            element = nodes.pop()
            if (
                self._get(element, "AXRole") == "AXTextArea"
                and self._get(element, "AXSubrole") != "AXSecureTextField"
                and self._belongs(element, window)
            ):
                if editor is not None:
                    break
                editor = element
            nodes.extend(self._get(element, "AXChildren") or [])
        raise BackgroundActionUnavailable("TextEdit does not expose a single document editor in this window.")

    def _read_document(self):
        _, window = self._ax_window()
        editor = self._document_editor(window)
        value = self._get(editor, "AXValue")
        if not isinstance(value, str):
            raise BackgroundActionUnavailable("TextEdit could not provide the document as plain text.")
        return {"window": self.target.public(), "text": value[:12000], "truncated": len(value) > 12000}

    def _type(self, application, window, text):
        try:
            editor = self._focused(application, window)
        except BackgroundActionUnavailable as focus_error:
            if self.focused is not None:
                raise
            try:
                editor = self._document_editor(window)
            except BackgroundActionUnavailable:
                raise focus_error from None
            if (
                self._get(editor, "AXValue") == ""
                and self._settable(editor, "AXValue")
                and self._set(editor, "AXValue", text)
            ):
                self.focused = editor
                return
            raise focus_error
        self._write(editor, text)

    def _write(self, element, text):
        if self.select_all:
            old = self._get(element, "AXValue")
            if isinstance(old, str) and self._settable(element, "AXSelectedTextRange"):
                size = len(old.encode("utf-16-le")) // 2
                selected = self.AX.AXValueCreate(self.AX.kAXValueCFRangeType, (0, size))
                self._set(element, "AXSelectedTextRange", selected)
            if self._settable(element, "AXValue") and self._set(element, "AXValue", text):
                self.select_all = False
                return
        if self._settable(element, "AXSelectedText") and self._set(element, "AXSelectedText", text):
            self.select_all = False
            return
        old = self._get(element, "AXValue")
        # Avoid replacing a rich or nonempty document via AXValue.
        if (
            (old is None or old == "")
            and self._settable(element, "AXValue")
            and self._set(element, "AXValue", text)
        ):
            self.select_all = False
            return
        raise BackgroundActionUnavailable(
            "This text control cannot accept background text through Accessibility."
        )

    def _perform(self, action: Action):
        if action.action == "move":
            self.cursor = (action.x, action.y)
            return
        application, window = self._ax_window()
        if action.action in {"click", "double_click", "right_click", "scroll"}:
            x, y = self._point(action)
            self.cursor = (action.x, action.y)
            item = self._hit(application, window, x, y)
            candidates = list(self._ancestors(item, window))
            if action.action == "scroll":
                scrollbar_attr = (
                    "AXHorizontalScrollBar"
                    if action.direction in {"left", "right"}
                    else "AXVerticalScrollBar"
                )
                for element in candidates:
                    scrollbar = self._get(element, scrollbar_attr)
                    if scrollbar and self._settable(scrollbar, "AXValue"):
                        old = self._get(scrollbar, "AXValue")
                        if isinstance(old, (int, float)):
                            delta = (
                                action.amount * 0.055 * (1 if action.direction in {"down", "right"} else -1)
                            )
                            if self._set(scrollbar, "AXValue", max(0, min(1, old + delta))):
                                return
                raise BackgroundActionUnavailable(
                    "The selected view does not expose an accessible scrollbar."
                )
            if action.action == "right_click":
                raise BackgroundActionUnavailable(
                    "Background context menus are unavailable here. Use an accessible button or menu."
                )
            if action.action == "double_click":
                raise BackgroundActionUnavailable(
                    "Background double-click is unavailable here. Use the accessible control's normal press."
                )
            for element in candidates:
                if self._editable(element):
                    self.focused = element
                    self.select_all = False
                    return
                if "AXPress" in self._actions(element):
                    if self.AX.AXUIElementPerformAction(element, "AXPress") == 0:
                        self.focused = None
                        return
                    raise BackgroundActionUnavailable(
                        "The selected control rejected its accessibility press."
                    )
            raise BackgroundActionUnavailable("No accessible clickable control is available at that point.")
        if action.action == "type":
            self._type(application, window, action.text or "")
            return
        if action.action == "key":
            keys = action.keys or []
            if keys in (["META", "A"], ["CTRL", "A"]):
                self._focused(application, window)
                self.select_all = True
                return
            if keys == ["ENTER"]:
                element = self._focused(application, window)
                if (
                    "AXConfirm" in self._actions(element)
                    and self.AX.AXUIElementPerformAction(element, "AXConfirm") == 0
                ):
                    return
            raise BackgroundActionUnavailable(
                "That shortcut is not supported in background mode. Use accessible controls instead."
            )
        raise BackgroundActionUnavailable(
            "This input requires physical mouse control; background mode will not send it."
        )

    async def _execute(self, action: Action) -> None:
        if action.action == "screenshot":
            return
        if action.action == "wait":
            await asyncio.sleep(action.seconds)
            return
        await asyncio.to_thread(self._perform, action)
        if action.mutates:
            # Accessibility requests can return before the target window redraws.
            await asyncio.sleep(0.35)

    async def close(self) -> None:
        self.reset_target()
