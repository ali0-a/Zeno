from __future__ import annotations

import asyncio
import io
import ipaddress
import socket
import subprocess
import sys
import time
import uuid
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import httpx
from PIL import Image, ImageChops, ImageDraw, ImageStat

from . import windows
from .schemas import Action, BrowseAction, Frame


class DesktopError(RuntimeError):
    pass


class BackgroundActionUnavailable(DesktopError):
    """The selected window cannot handle this action in the background."""


def mac_ax_window(ax, application, bounds, title):
    matches = []
    for window in ax.AXUIElementCopyAttributeValue(application, "AXWindows", None)[1] or []:
        position = ax.AXUIElementCopyAttributeValue(window, "AXPosition", None)[1]
        size = ax.AXUIElementCopyAttributeValue(window, "AXSize", None)[1]
        if position is None or size is None:
            continue
        point_ok, point = ax.AXValueGetValue(position, ax.kAXValueCGPointType, None)
        size_ok, dimensions = ax.AXValueGetValue(size, ax.kAXValueCGSizeType, None)
        if not (point_ok and size_ok):
            continue
        geometry = (point.x, point.y, dimensions.width, dimensions.height)
        distance = sum(abs(a - b) for a, b in zip(geometry, bounds))
        if distance <= 100:
            name = ax.AXUIElementCopyAttributeValue(window, "AXTitle", None)[1]
            matches.append(((bool(title and title != "Untitled" and name != title), distance), window))
    if not matches:
        raise BackgroundActionUnavailable(
            "This app does not expose the selected window through Accessibility."
        )
    matches.sort(key=lambda item: item[0])
    if len(matches) > 1 and matches[0][0] == matches[1][0]:
        raise BackgroundActionUnavailable(
            "Multiple accessible windows match this selection. Move or resize the intended window."
        )
    return matches[0][1]


def decode_frame(png: bytes) -> Frame:
    if len(png) > 12 * 1024 * 1024:
        raise DesktopError("Screenshot exceeds the 12 MB limit.")
    with Image.open(io.BytesIO(png)) as image:
        width, height = image.size
        if image.format != "PNG" or not (1 <= width <= 4096 and 1 <= height <= 4096):
            raise DesktopError("Unsupported screenshot format or dimensions.")
        image.load()
    return Frame(png, width, height)


class Desktop:
    name = "Computer"
    background = False

    def __init__(self):
        self.lock = asyncio.Lock()
        self.unavailable = False
        self.cursor: tuple[int, int] | None = None

    async def start(self) -> None:
        pass

    async def screenshot(self) -> Frame:
        async with self.lock:
            return await self._capture()

    async def execute(self, action: Action) -> None:
        async with self.lock:
            if self.unavailable:
                raise DesktopError("This desktop needs a restart after an uncertain action result.")
            frame = await self._capture()
            action.check_bounds(frame.width, frame.height)
            await self._execute(action)

    async def _capture(self) -> Frame:
        raise NotImplementedError

    async def _execute(self, action: Action) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        pass


class BrowserDesktop(Desktop):
    """Owned browser preview; a dedicated VM remains the full desktop deployment."""

    name = "Browser preview"

    def __init__(self, data_dir: Path, fixture_url: str = ""):
        super().__init__()
        self.data_dir = data_dir
        self.fixture_url = fixture_url
        self.address: str | None = None
        self._hosts: dict[str, tuple[float, bool]] = {}
        self._links: list[dict] = []
        self._links_page = None
        self._links_url = ""

    async def public_url(self, url: str) -> bool:
        try:
            parsed = urlparse(url)
            host = parsed.hostname
            if parsed.scheme not in {"http", "https"} or not host or parsed.username or parsed.password:
                return False
            if self.fixture_url and parsed.netloc == urlparse(self.fixture_url).netloc:
                return True
            cached = self._hosts.get(host)
            if cached and cached[0] > time.monotonic():
                return cached[1]
            addresses = await asyncio.wait_for(
                asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM), 5
            )
            allowed = bool(addresses) and all(
                ipaddress.ip_address(item[4][0]).is_global for item in addresses
            )
            self._hosts[host] = (time.monotonic() + 30, allowed)
            return allowed
        except (ValueError, OSError, TimeoutError):
            return False

    @property
    def pages(self):
        return [page for page in self.context.pages if not page.is_closed()]

    def _select_popup(self, page):
        self.page = page
        self.address = None
        self.cursor = None

    async def info(self) -> dict:
        tabs = []
        for index, page in enumerate(self.pages, 1):
            try:
                title = await asyncio.wait_for(page.title(), 1)
            except Exception:
                title = "Loading"
            tabs.append(
                {"id": index, "title": title[:120], "url": page.url[:2048], "active": page == self.page}
            )
        return {"tabs": tabs, "url": self.page.url[:2048]}

    async def reset(self) -> None:
        async with self.lock:
            page = await self.context.new_page()
            for other in self.pages:
                if other != page:
                    await other.close()
            self.page = page
            self.address = None
            fixture = Path(__file__).parent / "static" / "fixture.html"
            await page.set_content(fixture.read_text(), wait_until="domcontentloaded")

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self.playwright = await async_playwright().start()
        try:
            self.browser = await self.playwright.chromium.launch(headless=True, chromium_sandbox=True)
            self.context = await self.browser.new_context(
                viewport={"width": 1280, "height": 800},
                accept_downloads=True,
                service_workers="block",
            )

            async def route_request(route):
                if not await self.public_url(route.request.url):
                    await route.abort()
                else:
                    await route.continue_()

            async def route_socket(route):
                parsed = urlparse(route.url)
                scheme = "https" if parsed.scheme == "wss" else "http"
                if await self.public_url(parsed._replace(scheme=scheme).geturl()):
                    route.connect_to_server()
                else:
                    await route.close(code=1008, reason="Private destination blocked")

            await self.context.route("**/*", route_request)
            await self.context.route_web_socket("**/*", route_socket)
            self.context.on("page", self._select_popup)
            self.page = await self.context.new_page()
            if self.fixture_url:
                await self.page.goto(self.fixture_url, wait_until="domcontentloaded", timeout=15000)
            else:
                fixture = Path(__file__).parent / "static" / "fixture.html"
                await self.page.set_content(fixture.read_text(), wait_until="domcontentloaded")
        except BaseException:
            await self.close()
            raise

    async def _capture(self) -> Frame:
        if self.page.is_closed():
            self.page = self.pages[-1] if self.pages else await self.context.new_page()
        return decode_frame(await self.page.screenshot(type="png", timeout=10000))

    async def navigate(self, url: str) -> str:
        if not await self.public_url(url):
            raise ValueError("Use a reachable public HTTP or HTTPS website.")
        response = await self.page.goto(url, wait_until="domcontentloaded", timeout=20000)
        status = f" (HTTP {response.status})" if response else ""
        return f"Opened {self.page.url}{status}. Read the page or inspect the screen."

    async def browse(self, action: BrowseAction, artifact_dir: Path | None = None) -> dict:
        from playwright.async_api import Error as PlaywrightError

        async with self.lock:
            try:
                return await self._browse(action, artifact_dir)
            except (ValueError, PlaywrightError, TimeoutError, OSError) as error:
                # Inspect the actual page and choose an alternative. Never replay a failed click.
                return {"error": str(error).splitlines()[0][:400], **await self.info()}

    async def _browse(self, action: BrowseAction, artifact_dir: Path | None) -> dict:
        operation = action.action
        self.address = None
        if operation == "tabs":
            return await self.info()
        if operation in {"switch_tab", "close_tab"}:
            pages = self.pages
            if not action.tab or action.tab > len(pages):
                raise ValueError("That tab is no longer open. List tabs again.")
            page = pages[action.tab - 1]
            if operation == "close_tab":
                if len(pages) == 1:
                    raise ValueError("Keep at least one tab open.")
                await page.close()
                if self.page == page:
                    self.page = self.pages[-1]
            else:
                self.page = page
                await page.bring_to_front()
            return await self.info()
        if operation == "open_tab":
            if len(self.pages) >= 8:
                raise ValueError("Close an unused tab before opening another (maximum eight).")
            self.page = await self.context.new_page()
            if action.url:
                await self.navigate(action.url)
            return await self.info()
        if operation in {"navigate", "search"}:
            target = (
                action.url
                if operation == "navigate"
                else ("https://www.google.com/search?q=" + quote_plus(action.query or ""))
            )
            message = await self.navigate(target or "")
            return {"message": message, **await self.info()}
        if operation == "back":
            await self.page.go_back(wait_until="domcontentloaded", timeout=20000)
            return await self.info()
        if operation == "read":
            return await self.read_page(action)
        if operation == "download":
            return await self.download_link(action, artifact_dir)
        raise ValueError("Unsupported browser operation.")

    async def read_page(self, action: BrowseAction) -> dict:
        text = await self.page.locator("body").inner_text(timeout=10000)
        offset = action.offset
        if action.query:
            found = text.casefold().find(action.query.casefold(), offset)
            if found < 0:
                return {"error": "Search text not found on this page.", **await self.info()}
            offset = max(0, found - 400)
        links = await self.page.locator("a[href]:visible").evaluate_all(
            "els => els.slice(0, 100).map(a => ({text: (a.innerText || a.title || '').trim().slice(0,150),"
            " url: a.href})).filter(a => a.url.length <= 2048)"
        )
        self._links = [item for item in links if item["url"].startswith(("https://", "http://"))]
        self._links_page, self._links_url = self.page, self.page.url
        return {
            "page_text": text[offset : offset + 12000],
            "offset": offset,
            "next_offset": offset + 12000 if len(text) > offset + 12000 else None,
            "links": [dict(id=index, **item) for index, item in enumerate(self._links, 1)],
            **await self.info(),
        }

    async def download_link(self, action: BrowseAction, artifact_dir: Path | None) -> dict:
        if artifact_dir is None:
            raise ValueError("Downloads require an active agent task.")
        if self.page != self._links_page or self.page.url != self._links_url:
            raise ValueError("The page changed. Read it again before selecting a download link.")
        if not action.link or action.link > len(self._links):
            raise ValueError("Choose a link number from the latest read result.")
        link = self._links[action.link - 1]
        if not await self.public_url(link["url"]):
            raise ValueError("This download URL is unavailable.")
        # Resolve the link again against the live DOM; do not trust stale element handles.
        handles = await self.page.locator("a[href]:visible").all()
        match = None
        for handle in handles[:100]:
            if await handle.evaluate("a => a.href") == link["url"]:
                match = handle
                break
        if match is None:
            raise ValueError("Download link changed. Read the page again.")
        async with self.page.expect_download(timeout=20000) as pending:
            await match.click(timeout=10000)
        download = await pending.value
        source = await asyncio.wait_for(download.path(), 60)
        if source.stat().st_size > 25 * 1024 * 1024:
            await download.delete()
            raise ValueError("Download exceeds the 25 MB limit.")
        safe_name = "".join(c for c in Path(download.suggested_filename).name if c.isalnum() or c in " ._-")
        safe_name = safe_name[:100].rstrip(" .")
        filename = f"{uuid.uuid4().hex[:8]}-{safe_name or 'download'}"
        artifact_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        await download.save_as(artifact_dir / filename)
        await download.delete()
        return {"artifact": filename, "size": (artifact_dir / filename).stat().st_size, **await self.info()}

    async def _execute(self, action: Action) -> None:
        keys = action.keys or []
        if action.action == "key" and keys == ["CTRL", "L"]:
            self.address = ""
            return
        if self.address is not None:
            if action.action == "type":
                self.address += action.text or ""
                return
            if action.action == "key" and keys == ["ENTER"]:
                target, self.address = self.address, None
                await self.navigate(target)
                return
            if action.action == "key" and keys == ["ESC"]:
                self.address = None
                return
        if action.action == "click":
            await self.page.mouse.click(action.x, action.y)
        elif action.action == "double_click":
            await self.page.mouse.dblclick(action.x, action.y)
        elif action.action == "right_click":
            await self.page.mouse.click(action.x, action.y, button="right")
        elif action.action == "move":
            await self.page.mouse.move(action.x, action.y)
        elif action.action == "drag":
            await self.page.mouse.move(action.x, action.y)
            await self.page.mouse.down()
            try:
                await self.page.mouse.move(action.end_x, action.end_y, steps=12)
            finally:
                await self.page.mouse.up()
        elif action.action == "type":
            await self.page.keyboard.insert_text(action.text or "")
        elif action.action == "key":
            mapping = {
                "CTRL": "Control",
                "ALT": "Alt",
                "SHIFT": "Shift",
                "META": "Meta",
                "ENTER": "Enter",
                "ESC": "Escape",
                "SPACE": "Space",
                "TAB": "Tab",
                "BACKSPACE": "Backspace",
                "DELETE": "Delete",
                "PAGEUP": "PageUp",
                "PAGEDOWN": "PageDown",
                "HOME": "Home",
                "END": "End",
                "UP": "ArrowUp",
                "DOWN": "ArrowDown",
                "LEFT": "ArrowLeft",
                "RIGHT": "ArrowRight",
            }
            await self.page.keyboard.press(
                "+".join(mapping.get(k, k.lower() if len(k) == 1 else k) for k in keys)
            )
        elif action.action == "scroll":
            await self.page.mouse.move(action.x, action.y)
            step = action.amount * 120
            dx = step if action.direction == "right" else -step if action.direction == "left" else 0
            dy = step if action.direction == "down" else -step if action.direction == "up" else 0
            await self.page.mouse.wheel(dx, dy)
        if action.action == "wait":
            await asyncio.sleep(action.seconds)
        elif action.mutates:
            await asyncio.sleep(0.2)
        if action.action == "drag":
            self.cursor = (action.end_x, action.end_y)
        elif action.action in {"click", "double_click", "right_click", "move", "scroll"}:
            self.cursor = (action.x, action.y)

    async def close(self) -> None:
        if hasattr(self, "browser"):
            await self.browser.close()
        if hasattr(self, "playwright"):
            await self.playwright.stop()


class NativeDesktop(Desktop):
    name = "Desktop"

    @staticmethod
    def mac_permissions(request: bool = False) -> dict[str, bool]:
        try:
            import Quartz
        except ImportError:
            raise DesktopError("Install Zeno's native Mac dependencies first.") from None
        screen = bool(Quartz.CGPreflightScreenCaptureAccess())
        accessibility = bool(Quartz.CGPreflightPostEventAccess())
        if request:
            if not screen:
                Quartz.CGRequestScreenCaptureAccess()
            if not accessibility:
                Quartz.CGRequestPostEventAccess()
            screen = bool(Quartz.CGPreflightScreenCaptureAccess())
            accessibility = bool(Quartz.CGPreflightPostEventAccess())
        return {"screen_recording": screen, "accessibility": accessibility}

    async def start(self) -> None:
        if sys.platform not in {"darwin", "win32", "linux"}:
            raise DesktopError("Native control requires macOS, Windows or a Linux desktop.")
        if sys.platform == "darwin":
            permissions = self.mac_permissions()
            if not all(permissions.values()):
                missing = [
                    label
                    for key, label in (
                        ("screen_recording", "Screen & System Audio Recording"),
                        ("accessibility", "Accessibility"),
                    )
                    if not permissions[key]
                ]
                raise DesktopError("macOS permission required: " + ", ".join(missing) + ".")
        if sys.platform == "win32":
            windows.configure_dpi()
        try:
            import pyautogui
        except ImportError:
            raise DesktopError("Install Zeno's native desktop dependencies first.") from None

        self.gui = pyautogui
        self.gui.FAILSAFE = True
        self.gui.PAUSE = 0.12
        self.name = {"darwin": "Your Mac", "win32": "Your Windows PC", "linux": "Linux desktop"}[sys.platform]
        await self.screenshot()

    async def _capture(self) -> Frame:
        def capture():
            if sys.platform == "win32":
                try:
                    windows.require_interactive_desktop()
                except OSError as error:
                    raise DesktopError(str(error)) from None
            image = self.gui.screenshot()
            width, height = self.gui.size()
            if sys.platform in {"darwin", "win32"} and image.size != (width, height):
                scale_x, scale_y = image.width / width, image.height / height
                if abs(scale_x - scale_y) > 0.03 or min(scale_x, scale_y) < 0.95:
                    raise DesktopError("Use one primary display with matching screenshot coordinates.")
                image = image.resize((width, height), Image.Resampling.LANCZOS)
            if image.size != (width, height):
                raise DesktopError(
                    "Display scaling does not match screenshot coordinates. Use one primary display."
                )
            if sys.platform == "win32":
                # Present a readable screenshot to the model, keeping coordinates in sync with
                # the primary Windows display even at high resolutions.
                image.thumbnail((1920, 1920), Image.Resampling.LANCZOS)
                self._windows_screen = (width, height, image.width, image.height)
            if hasattr(self.gui, "position"):
                cursor_x, cursor_y = self.gui.position()
                self.cursor = (
                    int(cursor_x * image.width / width),
                    int(cursor_y * image.height / height),
                )
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            frame = decode_frame(buffer.getvalue())
            return replace(frame, foreground_window=self.foreground_window())

        return await asyncio.to_thread(capture)

    @staticmethod
    def foreground_window() -> tuple[int, int] | None:
        if sys.platform == "darwin":
            import AppKit
            import Quartz

            app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
            if app is None:
                return None
            pid = int(app.processIdentifier())
            visible = Quartz.CGWindowListCopyWindowInfo(
                Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
                Quartz.kCGNullWindowID,
            )
            for window in visible or []:
                if window.get("kCGWindowLayer") == 0 and window.get("kCGWindowOwnerPID") == pid:
                    return pid, int(window["kCGWindowNumber"])
        elif sys.platform == "win32":
            import win32gui
            import win32process
            from pywintypes import error as win32_error

            handle = win32gui.GetForegroundWindow()
            if handle:
                try:
                    _, pid = win32process.GetWindowThreadProcessId(handle)
                    return int(pid), int(handle)
                except win32_error:
                    return None
        return None

    async def focus_window(self, pid: int, window_id: int) -> None:
        """Bring a verified background target forward without sending mouse or keyboard input."""

        def activate():
            if sys.platform == "darwin":
                import AppKit
                import ApplicationServices as AX
                import Quartz

                visible = Quartz.CGWindowListCopyWindowInfo(
                    Quartz.kCGWindowListOptionIncludingWindow, window_id
                )
                selected = next(
                    (
                        window
                        for window in visible or []
                        if window.get("kCGWindowNumber") == window_id
                        and window.get("kCGWindowOwnerPID") == pid
                    ),
                    None,
                )
                if selected is None:
                    raise DesktopError("The selected app window has closed.")
                running_app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
                url = running_app.bundleURL() if running_app else None
                if not url or not url.path():
                    raise DesktopError("macOS could not identify the selected application bundle.")
                application = AX.AXUIElementCreateApplication(pid)
                AX.AXUIElementSetMessagingTimeout(application, 1.5)
                bounds = selected["kCGWindowBounds"]
                window = mac_ax_window(
                    AX,
                    application,
                    tuple(bounds[key] for key in ("X", "Y", "Width", "Height")),
                    selected.get("kCGWindowName"),
                )
                AX.AXUIElementSetAttributeValue(window, "AXMinimized", False)
                subprocess.run(
                    ["/usr/bin/open", "-a", str(url.path())],
                    check=True,
                    timeout=12,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                AX.AXUIElementSetAttributeValue(application, "AXFrontmost", True)
                AX.AXUIElementPerformAction(window, "AXRaise")
            elif sys.platform == "win32":
                import win32gui
                import win32process
                from pywintypes import error as win32_error

                windows.require_interactive_desktop()
                try:
                    if (
                        not win32gui.IsWindow(window_id)
                        or win32process.GetWindowThreadProcessId(window_id)[1] != pid
                    ):
                        raise DesktopError("The selected app window has closed.")
                    if win32gui.GetForegroundWindow() != window_id:
                        win32gui.SetForegroundWindow(window_id)
                except win32_error:
                    raise DesktopError("Windows could not bring the selected app forward.") from None

        try:
            await asyncio.to_thread(activate)
        except (OSError, subprocess.SubprocessError):
            raise DesktopError("The operating system could not bring the selected app forward.") from None
        deadline = asyncio.get_running_loop().time() + 8
        while asyncio.get_running_loop().time() < deadline:
            current = await asyncio.to_thread(self.foreground_window)
            if current == (pid, window_id):
                return
            await asyncio.sleep(0.15)
        raise DesktopError("The selected window did not come to the foreground.")

    def input_position(self, x: int, y: int) -> tuple[int, int]:
        if sys.platform != "win32" or not hasattr(self, "_windows_screen"):
            return x, y
        width, height, image_width, image_height = self._windows_screen
        return (
            min(width - 1, int((x + 0.5) * width / image_width)),
            min(height - 1, int((y + 0.5) * height / image_height)),
        )

    @staticmethod
    def same_screen(before: Frame, after: Frame, action: Action | None = None) -> bool:
        if (before.width, before.height) != (after.width, after.height):
            return False
        if before.foreground_window != after.foreground_window:
            return False
        left = Image.open(io.BytesIO(before.png)).convert("RGB")
        right = Image.open(io.BytesIO(after.png)).convert("RGB")
        if before.foreground_window and action and action.action == "click":
            # An animation elsewhere in the same window must not invalidate a stable button.
            x, y = action.x, action.y
            region = (max(0, x - 32), max(0, y - 32), min(before.width, x + 33), min(before.height, y + 33))
            left, right = left.crop(region), right.crop(region)
        return (
            max(ImageStat.Stat(ImageChops.difference(left.resize((96, 96)), right.resize((96, 96)))).mean)
            < 3.0
        )

    def _type_mac(self, text: str) -> None:
        import Quartz

        for part in text.splitlines(keepends=True) or [text]:
            ending = part.endswith(("\n", "\r"))
            body = part.rstrip("\r\n") if ending else part
            for i in range(0, len(body), 20):
                self.gui.failSafeCheck()
                chunk = body[i : i + 20]
                length = len(chunk.encode("utf-16-le")) // 2
                for down in (True, False):
                    event = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
                    Quartz.CGEventKeyboardSetUnicodeString(event, length, chunk)
                    Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
                time.sleep(0.02)
            if ending:
                self.gui.press("enter")

    @staticmethod
    def installed_mac_apps() -> dict[str, Path]:
        locations = (
            Path("/Applications"),
            Path("/System/Applications"),
            Path("/System/Applications/Utilities"),
            Path.home() / "Applications",
        )
        apps = {}
        for directory in locations:
            if directory.is_dir():
                for path in sorted(directory.glob("*.app")):
                    apps.setdefault(path.stem.casefold(), path)
        return apps

    @staticmethod
    def _running_bundle_pid(path: Path) -> int | None:
        import AppKit

        bundle_path = path.resolve()
        for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
            url = app.bundleURL()
            if url and url.path() and Path(str(url.path())).resolve() == bundle_path:
                return int(app.processIdentifier())
        return None

    async def mac_app(self, app: str | None = None) -> dict:
        if sys.platform != "darwin":
            raise DesktopError("Direct app launch is available on the Mac desktop.")
        async with self.lock:
            apps = self.installed_mac_apps()
            if app is None:
                return {"applications": sorted(path.stem for path in apps.values())[:200]}
            match = apps.get(app.strip().casefold())
            if match is None:
                return {"error": "App not found. List the installed applications and choose the exact name."}

            def launch():
                self.gui.failSafeCheck()
                subprocess.run(
                    ["/usr/bin/open", "-a", str(match)],
                    check=True,
                    timeout=12,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )

            try:
                await asyncio.to_thread(launch)
            except (subprocess.SubprocessError, OSError):
                return {"error": "macOS could not open that application."}
            except self.gui.FailSafeException:
                raise DesktopError("Emergency stop: mouse moved to a screen corner.") from None
            pid = None
            for _ in range(16):
                if pid is None:
                    pid = await asyncio.to_thread(self._running_bundle_pid, match)
                foreground = await asyncio.to_thread(self.foreground_window)
                if pid is not None and foreground is not None and foreground[0] == pid:
                    return {"opened": match.stem, "pid": pid}
                await asyncio.sleep(0.25)
            if pid is not None:
                return {"error": "The app opened, but macOS did not bring its window to the foreground."}
            return {"error": "macOS did not report an active process for that application after launch."}

    async def windows_app(self, app: str | None = None) -> dict:
        if sys.platform != "win32":
            raise DesktopError("Direct Windows app launch requires a Windows desktop.")
        async with self.lock:
            try:
                applications = await asyncio.to_thread(windows.installed_apps)
                if app is None:
                    return {"applications": sorted(name for name, _ in applications.values())[:300]}
                match = applications.get(app.strip().casefold())
                if not match:
                    return {"error": "App not found in Start. List applications and use their exact names."}
                self.gui.failSafeCheck()
                await asyncio.to_thread(windows.require_interactive_desktop)
                await asyncio.to_thread(windows.launch_app, match[1])
            except (subprocess.SubprocessError, OSError, ValueError):
                return {"error": "Windows could not query or open that Start menu application."}
            except self.gui.FailSafeException:
                raise DesktopError("Emergency stop: mouse moved to a screen corner.") from None
            await asyncio.sleep(1.0)
            return {"opened": match[0]}

    async def _execute(self, action: Action) -> None:
        def perform():
            gui = self.gui
            gui.failSafeCheck()
            if sys.platform == "win32":
                try:
                    windows.require_interactive_desktop()
                except OSError as error:
                    raise DesktopError(str(error)) from None
            x, y = (
                self.input_position(action.x, action.y)
                if action.x is not None and action.y is not None
                else (None, None)
            )
            if action.action == "click":
                gui.click(x, y)
            elif action.action == "double_click":
                gui.doubleClick(x, y, interval=0.12)
            elif action.action == "right_click":
                gui.click(x, y, button="right")
            elif action.action == "move":
                gui.moveTo(x, y, duration=0.15)
            elif action.action == "drag":
                gui.moveTo(x, y)
                end_x, end_y = self.input_position(action.end_x, action.end_y)
                try:
                    gui.dragTo(end_x, end_y, duration=0.5)
                finally:
                    gui.mouseUp()
            elif action.action == "type":
                text = action.text or ""
                if sys.platform == "darwin":
                    self._type_mac(text)
                elif sys.platform == "win32":
                    try:
                        windows.send_unicode(text, gui)
                    except OSError as error:
                        raise DesktopError(str(error)) from None
                elif not text.isascii():
                    raise ValueError(
                        "Native typing currently supports ASCII; enter other characters manually."
                    )
                else:
                    gui.write(text, interval=0.0001)
            elif action.action == "key":
                mapping = {
                    "CTRL": "ctrl",
                    "META": "command" if sys.platform == "darwin" else "win",
                    "ESC": "esc",
                    "SPACE": "space",
                }
                gui.hotkey(*(mapping.get(key, key.lower()) for key in action.keys or []))
            elif action.action == "scroll":
                gui.moveTo(x, y)
                direction = action.direction
                if direction in {"left", "right"}:
                    clicks = action.amount if direction == "right" else -action.amount
                    if sys.platform == "win32":
                        try:
                            windows.scroll_horizontal(clicks)
                        except OSError as error:
                            raise DesktopError(str(error)) from None
                    else:
                        gui.hscroll(clicks)
                else:
                    gui.scroll(action.amount if direction == "up" else -action.amount)

        if action.action == "screenshot":
            return
        if action.action == "wait":
            await asyncio.sleep(action.seconds)
        else:
            # Do not cancel this thread while it is delivering input; wait for acknowledgement.
            try:
                await asyncio.to_thread(perform)
            except self.gui.FailSafeException:
                raise DesktopError("Emergency stop: mouse moved to a screen corner.") from None


class RemoteDesktop(Desktop):
    name = "Dedicated virtual computer"

    def __init__(self, url: str, token: str):
        super().__init__()
        if not token:
            raise DesktopError("Remote desktop requires a separate ZENO_WORKER_TOKEN or token file.")
        self.client = httpx.AsyncClient(
            base_url=url.rstrip("/") + "/",
            headers={"Authorization": f"Bearer {token}"},
            timeout=20,
            follow_redirects=False,
        )

    async def start(self) -> None:
        await self.screenshot()

    async def _capture(self) -> Frame:
        try:
            response = await self.client.get("screen")
            response.raise_for_status()
            frame = decode_frame(response.content)
            self.cursor = None
            try:
                x, y = int(response.headers["x-zeno-cursor-x"]), int(response.headers["x-zeno-cursor-y"])
                if 0 <= x < frame.width and 0 <= y < frame.height:
                    self.cursor = (x, y)
            except (KeyError, ValueError):
                pass
            return frame
        except (httpx.HTTPError, OSError, ValueError):
            raise DesktopError("Desktop screenshot unavailable. Check the worker connection.") from None

    async def _execute(self, action: Action) -> None:
        try:
            # No automatic retries: a lost receipt does not prove the input failed.
            response = await self.client.post("action", json=action.model_dump())
            response.raise_for_status()
        except httpx.HTTPError:
            self.unavailable = True
            raise DesktopError(
                "Desktop action result is uncertain. Inspect and restart the worker before reuse."
            ) from None

    async def close(self) -> None:
        await self.client.aclose()


def preview_with_cursor(frame: Frame, cursor: tuple[int, int] | None) -> bytes:
    if cursor is None or not (0 <= cursor[0] < frame.width and 0 <= cursor[1] < frame.height):
        return frame.png
    x, y = cursor
    with Image.open(io.BytesIO(frame.png)) as source:
        image = source.convert("RGB")
    draw = ImageDraw.Draw(image)
    points = [
        (x, y),
        (x, y + 23),
        (x + 6, y + 17),
        (x + 12, y + 29),
        (x + 17, y + 26),
        (x + 11, y + 15),
        (x + 23, y + 15),
    ]
    draw.polygon(points, fill="#6d46cc", outline="white", width=2)
    output = io.BytesIO()
    image.save(output, "PNG")
    return output.getvalue()
