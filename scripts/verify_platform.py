"""Offline platform smoke test using Zeno's own headless browser."""

import asyncio
import tempfile
from pathlib import Path

from zeno.desktop import BrowserDesktop
from zeno.schemas import Action


async def main():
    with tempfile.TemporaryDirectory(prefix="zeno-platform-") as directory:
        desktop = BrowserDesktop(Path(directory))
        try:
            await desktop.start()
            for selector in ("#note", "#save"):
                bounds = await desktop.page.locator(selector).bounding_box()
                if bounds is None:
                    raise RuntimeError("Practice control is missing.")
                await desktop.execute(
                    Action(
                        action="click",
                        x=int(bounds["x"] + bounds["width"] / 2),
                        y=int(bounds["y"] + bounds["height"] / 2),
                    )
                )
                if selector == "#note":
                    await desktop.execute(Action(action="type", text="Zeno platform test — 你好"))
            receipt = await desktop.page.locator("#receipt").get_attribute("data-saved")
            assert receipt == "Zeno platform test — 你好", f"Unexpected browser receipt: {receipt!r}"
            print("Isolated browser screenshot, click, Unicode text and receipt verified.")
        finally:
            await desktop.close()


if __name__ == "__main__":
    asyncio.run(main())
