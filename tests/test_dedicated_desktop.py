import io

import httpx
import pytest
from helpers import FakeDesktop, ScriptProvider, call, finished
from PIL import Image

from zeno.config import Settings
from zeno.desktop import RemoteDesktop, preview_with_cursor
from zeno.engine import Engine
from zeno.routing import explicit_personal_intent
from zeno.schemas import TaskRequest


@pytest.mark.parametrize(
    "prompt, personal",
    [
        ("Open Chrome and visit Wikipedia", False),
        ("Use your own virtual computer to open Chromium", False),
        ("Open Google Chrome on my Mac", True),
        ("Organize my Downloads folder", True),
        ("Open Finder", False),
        ("Open Notepad on my Windows PC", True),
    ],
)
def test_dedicated_routing_keeps_generic_work_off_host(prompt, personal):
    assert explicit_personal_intent(prompt, prefer_dedicated=True) is personal


async def test_dedicated_default_restores_after_explicit_personal_work(tmp_path):
    settings = Settings(data_dir=tmp_path, backend="remote", allow_native=True)
    dedicated, host = FakeDesktop(), FakeDesktop()
    dedicated.name = "Dedicated virtual computer"
    host.name = "Personal device"
    targets = []

    async def select(backend):
        targets.append(backend)
        settings.backend = backend
        return host if backend == "native" else dedicated

    provider = ScriptProvider(
        call({"action": "click", "x": 50, "y": 70}),
        finished("Virtual done"),
        finished("Host done"),
        call({"action": "click", "x": 20, "y": 40}),
        finished("Virtual again"),
    )
    engine = Engine(settings, dedicated, provider, desktop_selector=select)
    first = await engine.start(TaskRequest(prompt="Open Chrome"))
    await engine.runner
    assert first.environment == "remote"
    assert len(dedicated.actions) == 1 and not host.actions and not targets
    second = await engine.start(TaskRequest(prompt="Open Chrome on my Mac"))
    await engine.runner
    assert second.environment == "personal" and targets == ["native"]
    third = await engine.start(TaskRequest(prompt="Open Chromium on your computer"))
    await engine.runner
    assert third.environment == "remote" and targets == ["native", "remote"]
    assert len(dedicated.actions) == 2 and not host.actions


async def test_cursor_header_is_only_added_to_dashboard_preview():
    frame = FakeDesktop().frame
    remote = RemoteDesktop("http://worker:8001", "test-worker-token")
    await remote.client.aclose()
    remote.client = httpx.AsyncClient(
        base_url="http://worker:8001/",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, content=frame.png, headers={"X-Zeno-Cursor-X": "34", "X-Zeno-Cursor-Y": "45"}
            )
        ),
    )
    try:
        raw = await remote.screenshot()
        assert raw.png == frame.png
        assert remote.cursor == (34, 45)
        preview = preview_with_cursor(raw, remote.cursor)
        assert preview != raw.png
        with Image.open(io.BytesIO(preview)) as image:
            assert image.size == (frame.width, frame.height)
        assert preview_with_cursor(raw, None) == raw.png
    finally:
        await remote.close()
