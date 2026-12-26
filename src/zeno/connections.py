from __future__ import annotations

import json
import os
import tempfile
import uuid
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from .config import MODEL, Settings

Provider = Literal["openrouter", "openai", "anthropic", "gemini", "custom"]
PROVIDERS = {
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1/", MODEL),
    "openai": ("OpenAI", "https://api.openai.com/v1/", ""),
    "anthropic": ("Anthropic", "https://api.anthropic.com/v1/", ""),
    "gemini": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/", ""),
    "custom": ("OpenAI-compatible", "", ""),
}
ENVIRONMENT = "environment"


class ConnectionFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)
    provider: Provider
    name: str = Field(default="", max_length=80)
    model: str = Field(min_length=1, max_length=200)
    base_url: str = Field(default="", max_length=512)

    @field_validator("model")
    @classmethod
    def validate_model(cls, model: str) -> str:
        if any(char.isspace() or not char.isprintable() for char in model):
            raise ValueError("Enter the model ID as shown by your provider.")
        return model

    def destination(self) -> str:
        if self.provider != "custom":
            return PROVIDERS[self.provider][1]
        url = self.base_url
        try:
            parts = urlsplit(url)
            if (
                parts.scheme == "https"
                and parts.hostname
                and not any(char.isspace() or not char.isprintable() or char == "\\" for char in url)
                and parts.username is None
                and parts.password is None
                and not parts.query
                and not parts.fragment
                and "?" not in url
                and "#" not in url
                and parts.port != 0
            ):
                validated = httpx.URL(url)
                if validated.host:
                    return str(validated).rstrip("/") + "/"
        except (ValueError, httpx.InvalidURL):
            pass
        raise ValueError("Enter a valid HTTPS API base URL without credentials, a query, or a fragment.")


class ConnectionInput(ConnectionFields):
    api_key: SecretStr = Field(default=SecretStr(""), max_length=4096)

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, key: SecretStr) -> SecretStr:
        value = key.get_secret_value().strip()
        if any(not 33 <= ord(char) <= 126 for char in value):
            raise ValueError("The API key contains an unsupported character.")
        return SecretStr(value)


class Connection(ConnectionInput):
    id: str
    api_key: SecretStr = Field(max_length=4096, repr=False)

    def public(self) -> dict:
        return {
            "id": self.id,
            "provider": self.provider,
            "name": self.name or PROVIDERS[self.provider][0],
            "model": self.model,
            "base_url": self.base_url if self.provider == "custom" else "",
            "key_configured": bool(self.api_key.get_secret_value()),
        }


class SavedConnections(BaseModel):
    active: str = ENVIRONMENT
    connections: list[Connection] = Field(default_factory=list)


def environment_connection(settings: Settings) -> Connection:
    return Connection(
        id=ENVIRONMENT,
        provider="openrouter",
        name="OpenRouter from environment",
        model=settings.model,
        api_key=SecretStr(settings.api_key),
    )


class ConnectionStore:
    def __init__(self, settings: Settings):
        self.path = settings.data_dir / "api-connections.json"
        self.environment = environment_connection(settings)
        self.load_failed = False
        try:
            self.saved = SavedConnections.model_validate_json(self.path.read_bytes())
            for connection in self.saved.connections:
                connection.destination()
        except FileNotFoundError:
            self.saved = SavedConnections()
        except (OSError, ValueError):
            self.saved = SavedConnections()
            self.load_failed = True

    def get(self, connection_id: str) -> Connection | None:
        if connection_id == ENVIRONMENT:
            return self.environment
        return next((item for item in self.saved.connections if item.id == connection_id), None)

    @property
    def current(self) -> Connection:
        return self.get(self.saved.active) or self.environment

    def public(self) -> dict:
        return {
            "active": self.current.id,
            "connections": [self.environment.public(), *[item.public() for item in self.saved.connections]],
            "providers": [
                {"id": provider, "name": name, "default_model": model}
                for provider, (name, _, model) in PROVIDERS.items()
            ],
            "load_failed": self.load_failed,
        }

    def commit(self, saved: SavedConnections) -> None:
        if self.load_failed:
            raise OSError("Could not read the saved API connections.")
        data = saved.model_dump()
        for record, connection in zip(data["connections"], saved.connections, strict=True):
            record["api_key"] = connection.api_key.get_secret_value()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".api-connections-", delete=False)
        path = Path(tmp.name)
        try:
            with tmp:
                tmp.write(json.dumps(data).encode())
                tmp.flush()
                os.fsync(tmp.fileno())
            path.replace(self.path)
        finally:
            path.unlink(missing_ok=True)
        self.saved = saved

    def prepare(self, body: ConnectionInput, existing: Connection | None = None) -> Connection:
        destination = body.destination()
        key = body.api_key
        if not key.get_secret_value():
            if existing and body.provider == existing.provider and destination == existing.destination():
                key = existing.api_key
            else:
                raise ValueError("Enter an API key for this provider and endpoint.")
        return Connection(
            id=existing.id if existing else uuid.uuid4().hex,
            provider=body.provider,
            name=body.name,
            model=body.model,
            base_url=destination if body.provider == "custom" else "",
            api_key=key,
        )
