from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal[
        "screenshot", "click", "double_click", "right_click", "move", "drag", "type", "key", "scroll", "wait"
    ]
    x: int | None = Field(default=None, ge=0)
    y: int | None = Field(default=None, ge=0)
    end_x: int | None = Field(default=None, ge=0)
    end_y: int | None = Field(default=None, ge=0)
    text: str | None = Field(default=None, max_length=8000)
    keys: list[str] | None = Field(
        default=None,
        max_length=5,
        description=(
            "Uppercase keys: CTRL, ALT, SHIFT, META, ENTER, TAB, ESC, BACKSPACE, DELETE, HOME, END, "
            "PAGEUP, PAGEDOWN, UP, DOWN, LEFT, RIGHT, SPACE, A-Z, 0-9 or F1-F12. Example: [CTRL, L]."
        ),
    )
    direction: Literal["up", "down", "left", "right"] | None = None
    amount: int = Field(default=3, ge=1, le=10)
    seconds: float = Field(default=0.5, ge=0, le=2)

    @model_validator(mode="after")
    def required_arguments(self) -> Action:
        if self.action in {"click", "double_click", "right_click", "move", "drag", "scroll"}:
            if self.x is None or self.y is None:
                raise ValueError("This action needs screenshot x and y coordinates.")
        if self.action == "drag" and (self.end_x is None or self.end_y is None):
            raise ValueError("Dragging needs end_x and end_y.")
        if self.action == "type" and self.text is None:
            raise ValueError("Typing needs text.")
        allowed = {
            "CTRL",
            "ALT",
            "SHIFT",
            "META",
            "ENTER",
            "TAB",
            "ESC",
            "BACKSPACE",
            "DELETE",
            "HOME",
            "END",
            "PAGEUP",
            "PAGEDOWN",
            "UP",
            "DOWN",
            "LEFT",
            "RIGHT",
            "SPACE",
            *list("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"),
            *[f"F{i}" for i in range(1, 13)],
        }
        if self.action == "key":
            if not self.keys or any(key not in allowed for key in self.keys):
                raise ValueError("Unsupported key or empty shortcut.")
        if self.action == "scroll" and self.direction is None:
            raise ValueError("Scrolling needs a direction.")
        return self

    @property
    def mutates(self) -> bool:
        return self.action not in {"screenshot", "wait"}

    def check_bounds(self, width: int, height: int) -> None:
        for x, y in ((self.x, self.y), (self.end_x, self.end_y)):
            if x is not None and x >= width or y is not None and y >= height:
                raise ValueError("Coordinates fall outside the current screenshot.")

    def public(self) -> dict:
        result = self.model_dump(exclude_none=True)
        if "text" in result:
            result["text"] = f"[redacted: {len(self.text or '')} characters]"
        return result


@dataclass(frozen=True)
class Frame:
    png: bytes
    width: int
    height: int
    foreground_window: tuple[int, int] | None = None

    @property
    def url(self) -> str:
        return "data:image/png;base64," + base64.b64encode(self.png).decode()


class AttachmentUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=240)
    data: str = Field(min_length=1, max_length=11_184_812)


class TaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(default="", max_length=6000)
    mode: Literal["review", "autonomous"] = "autonomous"
    chat_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    attachments: list[AttachmentUpload] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def nonblank(self) -> TaskRequest:
        self.prompt = self.prompt.strip()
        if not self.prompt and not self.attachments:
            raise ValueError("Enter a task.")
        if not self.prompt:
            self.prompt = "Review the attached files."
        return self


class BrowseAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal[
        "navigate", "search", "open_tab", "switch_tab", "close_tab", "back", "read", "tabs", "download"
    ]
    url: str | None = Field(default=None, max_length=2048, description="Public HTTP or HTTPS URL")
    query: str | None = Field(
        default=None, max_length=500, description="Search query or text to locate on a page"
    )
    tab: int | None = Field(default=None, ge=1, description="Tab number from the tabs result")
    offset: int = Field(default=0, ge=0, le=1000000, description="Character offset for reading longer pages")
    link: int | None = Field(default=None, ge=1, description="Link number from the latest read result")

    @model_validator(mode="after")
    def required_arguments(self) -> BrowseAction:
        if self.action == "navigate" and not self.url:
            raise ValueError("Navigation needs a URL.")
        if self.action == "search" and not (self.query or "").strip():
            raise ValueError("Search needs a query.")
        if self.action in {"switch_tab", "close_tab"} and self.tab is None:
            raise ValueError("Select an existing tab number.")
        if self.action == "download" and self.link is None:
            raise ValueError("Download needs a visible link number from read.")
        return self

    @property
    def mutates(self) -> bool:
        return self.action not in {"read", "tabs"}


class PlanUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    next_steps: list[str] = Field(max_length=8)
    completed: list[str] = Field(max_length=12)
    notes: str = Field(default="", max_length=6000, description="Verified findings and source URLs")

    @model_validator(mode="after")
    def limit_text(self) -> PlanUpdate:
        if any(len(item) > 300 for item in self.next_steps + self.completed):
            raise ValueError("Plan items must be at most 300 characters.")
        return self


class SaveResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    filename: str = Field(
        min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*\.(md|txt|csv)$"
    )
    content: str = Field(min_length=1, max_length=60000)

    @model_validator(mode="after")
    def portable_filename(self) -> SaveResult:
        stem = self.filename.split(".", 1)[0].rstrip(" ").upper()
        reserved = {
            "CON",
            "PRN",
            "AUX",
            "NUL",
            *(f"COM{i}" for i in range(1, 10)),
            *(f"LPT{i}" for i in range(1, 10)),
        }
        if stem in reserved:
            raise ValueError("Choose a filename that is not a Windows reserved device name.")
        return self


class Preference(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    key: str = Field(min_length=1, max_length=50, pattern=r"^[a-z0-9_ -]+$")
    value: str = Field(min_length=1, max_length=500)


class RememberPreference(Preference):
    evidence: str = Field(min_length=3, max_length=1000, description="Exact quote from the user's own words")


class RecallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=500)


class DesktopAppAction(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["list", "open"]
    app: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def check_app(self) -> DesktopAppAction:
        if self.action == "open" and not self.app:
            raise ValueError("Choose the application name from list.")
        return self


MacAppAction = DesktopAppAction


class BackgroundAppAction(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["list", "open", "windows", "select"]
    app: str | None = Field(default=None, min_length=1, max_length=120)
    window_id: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_target(self) -> BackgroundAppAction:
        if self.action == "open" and not self.app:
            raise ValueError("Choose the exact installed application name.")
        if self.action == "select" and self.window_id is None:
            raise ValueError("Choose a window ID from the application window list.")
        return self


class MacBackgroundAppAction(BackgroundAppAction):
    action: Literal["list", "open", "windows", "select", "read_text"]


class PersonalComputerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(
        min_length=1, max_length=300, description="Why the current task needs the user's computer"
    )
    evidence: str = Field(
        min_length=1, max_length=1000, description="Exact words from the current user request"
    )
