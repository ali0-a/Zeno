"""Explicit live test, limited to a new owned browser and a synthetic local form."""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
from pathlib import Path

from zeno.config import Settings
from zeno.desktop import BrowserDesktop
from zeno.engine import Engine
from zeno.provider import OpenRouter
from zeno.schemas import TaskRequest


async def verify(env_file: Path):
    settings = Settings.load(env_file)
    settings.max_steps = 10
    settings.max_seconds = 180
    with tempfile.TemporaryDirectory(prefix="zeno-fixture-") as directory:
        settings.data_dir = Path(directory)
        desktop = BrowserDesktop(settings.data_dir)
        provider = OpenRouter(settings)
        await desktop.start()
        engine = Engine(settings, desktop, provider)
        try:
            job = await engine.start(
                TaskRequest(
                    prompt='In the practice form, type exactly "Hello from Zeno" into Your note and click '
                    "Save note. Inspect the saved receipt and report the result.",
                    mode="autonomous",
                )
            )
            seen = 0
            while engine.runner and not engine.runner.done():
                for event in job.events[seen:]:
                    print(event["kind"] + ": " + event["message"], flush=True)
                seen = len(job.events)
                await asyncio.sleep(0.5)
            await engine.runner
            receipt = await desktop.page.locator("#receipt").get_attribute("data-saved")
            verified = receipt == "Hello from Zeno"
            print(
                json.dumps(
                    {
                        "verified": verified,
                        "status": job.status,
                        "turns": job.steps,
                        "model": settings.model,
                        "summary": job.summary,
                    }
                )
            )
            if not verified:
                raise SystemExit(1)
        finally:
            await engine.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=Path(".env.local"))
    parser.add_argument("--live", action="store_true", help="Allow a bounded model test using API credits.")
    args = parser.parse_args()
    if not args.live:
        parser.error("Pass --live to allow API requests; automated pytest tests do not require a key.")
    asyncio.run(verify(args.env_file))


if __name__ == "__main__":
    main()
