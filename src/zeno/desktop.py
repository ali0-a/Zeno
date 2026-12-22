from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path
from urllib.parse import urlparse

import httpx
from PIL import Image

from .schemas import Action, Frame


class DesktopError(RuntimeError):
    pass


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

    def __init__(self):
        self.lock = asyncio.Lock()
        self.unavailable = False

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

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self.playwright = await async_playwright().start()
        try:
            self.browser = await self.playwright.chromium.launch(headless=True, chromium_sandbox=True)
            self.context = await self.browser.new_context(
                viewport={"width": 1280, "height": 800},
                accept_downloads=False,
                service_workers="block",
            )

            async def route_request(route):
                scheme = urlparse(route.request.url).scheme
                if scheme not in {"http", "https"}:
                    await route.abort()
                else:
                    await route.continue_()

            await self.context.route("**/*", route_request)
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
        return decode_frame(await self.page.screenshot(type="png", timeout=10000))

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
                if urlparse(target).scheme not in {"http", "https"}:
                    raise ValueError("Browser preview only navigates to HTTP or HTTPS URLs.")
                # Navigation failure can have partial effects: stop rather than automatically retry.
                await self.page.goto(target, wait_until="domcontentloaded", timeout=20000)
                return
            if action.action == "key" and keys == ["ESC"]:
                self.address = None
                return
        if action.action == "click":
            await self.page.mouse.click(action.x, action.y)
        elif action.action == "double_click":
            await self.page.mouse.dblclick(action.x, action.y)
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

    async def close(self) -> None:
        if hasattr(self, "browser"):
            await self.browser.close()
        if hasattr(self, "playwright"):
            await self.playwright.stop()


class NativeDesktop(Desktop):
    name = "Desktop"

    async def start(self) -> None:
        if sys.platform not in {"win32", "linux"}:
            raise DesktopError("Native control is only enabled on Windows or the isolated Linux desktop.")
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        import pyautogui

        self.gui = pyautogui
        self.gui.FAILSAFE = True
        self.gui.PAUSE = 0.12
        self.name = "Windows desktop" if sys.platform == "win32" else "Cloud desktop"
        await self.screenshot()

    async def _capture(self) -> Frame:
        def capture():
            image = self.gui.screenshot()
            if image.size != tuple(self.gui.size()):
                raise DesktopError(
                    "Display scaling does not match screenshot coordinates. Use one primary display."
                )
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            return decode_frame(buffer.getvalue())

        return await asyncio.to_thread(capture)

    async def _execute(self, action: Action) -> None:
        def perform():
            gui = self.gui
            if action.action == "click":
                gui.click(action.x, action.y)
            elif action.action == "double_click":
                gui.doubleClick(action.x, action.y, interval=0.12)
            elif action.action == "move":
                gui.moveTo(action.x, action.y, duration=0.15)
            elif action.action == "drag":
                gui.moveTo(action.x, action.y)
                try:
                    gui.dragTo(action.end_x, action.end_y, duration=0.5)
                finally:
                    gui.mouseUp()
            elif action.action == "type":
                text = action.text or ""
                if not text.isascii():
                    raise ValueError(
                        "Native typing currently supports ASCII; enter other characters manually."
                    )
                gui.write(text, interval=0.0001)
            elif action.action == "key":
                mapping = {"CTRL": "ctrl", "META": "win", "ESC": "esc", "SPACE": "space"}
                gui.hotkey(*(mapping.get(key, key.lower()) for key in action.keys or []))
            elif action.action == "scroll":
                gui.moveTo(action.x, action.y)
                direction = action.direction
                if direction in {"left", "right"}:
                    gui.hscroll(action.amount if direction == "right" else -action.amount)
                else:
                    gui.scroll(action.amount if direction == "up" else -action.amount)

        if action.action == "wait":
            await asyncio.sleep(action.seconds)
        else:
            # Do not cancel this thread while it is delivering input; wait for acknowledgement.
            await asyncio.to_thread(perform)


class RemoteDesktop(Desktop):
    name = "Cloud desktop"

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
            return decode_frame(response.content)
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
