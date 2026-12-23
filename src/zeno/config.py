from __future__ import annotations

import os
import re
import secrets
import sys
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

MODEL = "anthropic/claude-haiku-5.5"


@dataclass(repr=False)
class Settings:
    api_key: str = field(default="", repr=False)
    model: str = MODEL
    backend: str = "browser"
    allow_native: bool = False
    prefer_dedicated: bool = False
    prefer_background: bool = False
    data_dir: Path = Path("data")
    worker_url: str = "http://127.0.0.1:8001"
    worker_token: str = field(default="", repr=False)
    access_token: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    dashboard_host: str = ""
    max_steps: int = 80
    max_seconds: float = 900

    def __post_init__(self):
        self.dashboard_host = self.dashboard_host.strip().lower()
        if self.dashboard_host and (
            len(self.dashboard_host) > 253
            or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in self.dashboard_host.split(".")
            )
        ):
            raise ValueError("ZENO_DASHBOARD_HOST must be a single hostname without a URL or port.")

    @classmethod
    def load(cls, env_file: Path | None = None) -> Settings:
        values = dict(dotenv_values(env_file or ".env.local"))
        values.update(os.environ)
        key = values.get("OPENROUTER_API_KEY") or ""
        # Compatibility with the initial setup instructions, only for an OpenRouter key.
        legacy = values.get("OPENAI_API_KEY") or ""
        if not key and legacy.startswith("sk-or-"):
            key = legacy
        token = values.get("ZENO_WORKER_TOKEN") or ""
        token_file = values.get("ZENO_WORKER_TOKEN_FILE")
        if token_file:
            token = Path(token_file).read_text().strip()
        control_variable = {"darwin": "ZENO_MAC_CONTROL", "win32": "ZENO_WINDOWS_CONTROL"}.get(sys.platform)
        return cls(
            api_key=key,
            model=values.get("ZENO_MODEL") or MODEL,
            backend=values.get("ZENO_BACKEND") or "browser",
            prefer_dedicated=values.get("ZENO_DEFAULT_COMPUTER") == "dedicated",
            prefer_background=bool(
                control_variable and values.get(control_variable, "background") == "background"
            ),
            data_dir=Path(values.get("ZENO_DATA_DIR") or "data"),
            worker_url=values.get("ZENO_WORKER_URL") or "http://127.0.0.1:8001",
            worker_token=token,
            access_token=values.get("ZENO_ACCESS_TOKEN") or secrets.token_urlsafe(32),
            dashboard_host=values.get("ZENO_DASHBOARD_HOST") or "",
            max_steps=max(1, min(200, int(values.get("ZENO_MAX_STEPS") or 80))),
            max_seconds=max(30, min(3600, float(values.get("ZENO_MAX_SECONDS") or 900))),
        )
