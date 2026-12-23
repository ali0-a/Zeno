from __future__ import annotations

import re

_INFORMATIONAL = re.compile(
    r"^(?:please\s+)?(?:how (?:do|can|should|to)\b|what (?:is|are)\b|explain\b|tell me how\b)", re.I
)
_APP = re.compile(
    r"\b(?:open|launch|start|use|switch to|bring up|go to)\s+(?:my\s+|the\s+)?"
    r"(?:google chrome|chrome|microsoft edge|edge|safari|firefox|finder|file explorer|windows explorer|"
    r"apple notes|notes|textedit|notepad|wordpad|calculator|paint|snipping tool|"
    r"system settings|system preferences|activity monitor|spotify|mail|messages|photos|"
    r"microsoft excel|excel|microsoft word|word|powerpoint|pages|numbers|keynote|"
    r"visual studio code|vscode|cursor|windows terminal|terminal|powershell|command prompt|"
    r"task manager|control panel|windows settings|settings|microsoft teams|outlook|onedrive|"
    r"slack|discord|whatsapp)\b",
    re.I,
)
_PERSONAL = re.compile(
    r"\b(?:my|this|the current|the existing)\s+(?:mac(?:book)?|windows(?: (?:pc|computer|desktop|laptop))?|"
    r"computer|pc|laptop|desktop|screen|mouse|keyboard|"
    r"browser|chrome|safari|downloads(?: folder)?|documents(?: folder)?|local files|files|installed apps?)\b"
    r"|\b(?:on|in)\s+(?:the\s+)?(?:finder|file explorer|windows explorer|notepad|textedit|apple notes|"
    r"system settings|windows settings|calculator|terminal|powershell|command prompt)\b"
    r"|(?:/Users/|~/|[A-Za-z]:[\\/])",
    re.I,
)
_ACTION = re.compile(
    r"\b(?:open|launch|start|use|create|write|save|edit|find|search|read|move|click|scroll|type|organize|"
    r"rename|copy|check|show|change|set|switch|close|send|research|download|delete|install|make|control)\b",
    re.I,
)
_WEB = re.compile(
    r"https?://|\b(?:wikipedia|research online|search the web|search online|visit (?:a|the) website)\b", re.I
)


def explicit_personal_intent(prompt: str) -> bool:
    """Resolve unambiguous local app/device requests without relying on a model's tool choice."""
    prompt = prompt.strip()
    if _INFORMATIONAL.match(prompt):
        return False
    return bool(_APP.search(prompt) or (_PERSONAL.search(prompt) and _ACTION.search(prompt)))


def explicit_web_intent(prompt: str) -> bool:
    return bool(_WEB.search(prompt) and not explicit_personal_intent(prompt))
