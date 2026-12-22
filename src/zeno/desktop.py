from __future__ import annotations

import asyncio
import io
import ipaddress
import socket
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import quote_plus, urlparse

import httpx
from PIL import Image

from .schemas import Action, BrowseAction, Frame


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
        filename = f"{uuid.uuid4().hex[:8]}-{safe_name[:100] or 'download'}"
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
