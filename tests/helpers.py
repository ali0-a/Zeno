import asyncio
import io
import json

from PIL import Image

from zeno.desktop import Desktop
from zeno.schemas import Frame


class FakeDesktop(Desktop):
    name = "Test desktop"

    def __init__(self):
        super().__init__()
        output = io.BytesIO()
        Image.new("RGB", (640, 480), "white").save(output, "PNG")
        self.frame = Frame(output.getvalue(), 640, 480)
        self.actions = []
        self.closed = False

    async def _capture(self):
        return self.frame

    async def _execute(self, action):
        self.actions.append(action)

    async def close(self):
        self.closed = True


def call(action, name="computer"):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "call-1", "type": "function", "function": {"name": name, "arguments": json.dumps(action)}}
        ],
    }


def finished(text="Finished; check the screen."):
    return {"role": "assistant", "content": text}


class ScriptProvider:
    def __init__(self, *messages):
        self.messages = list(messages)
        self.requests = []

    async def complete(self, messages):
        self.requests.append(messages.copy())
        return self.messages.pop(0)

    async def close(self):
        pass


async def until(predicate):
    async def wait():
        while not predicate():
            await asyncio.sleep(0.001)

    await asyncio.wait_for(wait(), 2)
