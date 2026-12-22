import httpx
import pytest
from helpers import FakeDesktop
from pydantic import ValidationError

from zeno.desktop import DesktopError, RemoteDesktop
from zeno.schemas import Action


@pytest.mark.parametrize(
    "body",
    [
        {"action": "shell", "text": "echo unsupported"},
        {"action": "click", "x": -1, "y": 0},
        {"action": "click", "x": "12", "y": 0},
        {"action": "key", "keys": ["UNKNOWN"]},
        {"action": "type"},
        {"action": "wait", "seconds": 20},
    ],
)
def test_unbounded_or_unsupported_actions_rejected(body):
    with pytest.raises(ValidationError):
        Action.model_validate(body)


async def test_uncertain_remote_action_not_retried_or_reused():
    png = FakeDesktop().frame.png
    calls = []

    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, content=png)
        calls.append(request)
        raise httpx.ReadTimeout("Lost receipt")

    desktop = RemoteDesktop("http://worker:8001", "test-worker-token")
    await desktop.client.aclose()
    desktop.client = httpx.AsyncClient(base_url="http://worker:8001/", transport=httpx.MockTransport(respond))
    try:
        with pytest.raises(DesktopError, match="uncertain"):
            await desktop.execute(Action(action="click", x=10, y=10))
        with pytest.raises(DesktopError, match="restart"):
            await desktop.execute(Action(action="click", x=10, y=10))
        assert len(calls) == 1
    finally:
        await desktop.close()
