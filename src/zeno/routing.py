from __future__ import annotations

import re
from collections.abc import Iterable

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
    r"\b(?:my|this|the current|the existing)\s+(?:(?:own|actual|personal)\s+)?"
    r"(?:mac(?:book)?|windows(?: (?:pc|computer|desktop|laptop))?|"
    r"computer|pc|laptop|desktop|machine|screen|mouse|keyboard|"
    r"browser|chrome|safari|downloads(?: folder)?|documents(?: folder)?|local files|files|installed apps?)\b"
    r"|\b(?:on|in)\s+(?:the\s+)?(?:finder|file explorer|windows explorer|notepad|textedit|apple notes|"
    r"system settings|windows settings|calculator|terminal|powershell|command prompt)\b"
    r"|(?:/Users/|~/|[A-Za-z]:[\\/])",
    re.I,
)
_ACTION = re.compile(
    r"\b(?:open|launch|start|use|create|write|save|edit|find|search|read|move|click|scroll|type|organize|"
    r"rename|copy|check|show|look|inspect|review|view|list|change|set|switch|close|send|research|"
    r"download|delete|install|make|control)\b",
    re.I,
)
_WEB = re.compile(
    r"https?://|\b(?:wikipedia|research online|search the web|search online|visit (?:a|the) website)\b", re.I
)
_HOST_REFERENCE = re.compile(
    r"\b(?:my|this|the current|the existing|the host)\s+(?:(?:own|actual|personal)\s+)?"
    r"(?:mac(?:book)?|windows(?: (?:pc|computer|desktop|laptop))?|"
    r"computer|pc|laptop|desktop|machine|screen|mouse|keyboard|"
    r"browser|chrome|safari|downloads(?: folder)?|documents(?: folder)?|local files|files|installed apps?)\b"
    r"|\b(?:on|using|from)\s+(?:my\s+|the\s+)?(?:macos|windows|personal computer|host computer)\b"
    r"|(?:/Users/|[A-Za-z]:[\\/])",
    re.I,
)
_EXPLICIT_DEDICATED = re.compile(
    r"\b(?:your|zeno(?:'s)?|the dedicated|the virtual)\s+(?:(?:own|virtual|dedicated)\s+)*"
    r"(?:computer|desktop|virtual machine|vm)\b",
    re.I,
)
_LAUNCH = re.compile(
    r"^(?:on (?:my|this) mac(?:book)?[, ]+)?(?:please\s+)?"
    r"(?:(?:can|could|would) (?:you|u) (?:please\s+)?)?"
    r"(?:open|launch|start)\s+(?:the\s+)?",
    re.I,
)


def explicit_personal_intent(prompt: str, prefer_dedicated: bool = False) -> bool:
    """Resolve unambiguous local app/device requests without relying on a model's tool choice."""
    prompt = prompt.strip()
    if _INFORMATIONAL.match(prompt):
        return False
    if explicit_physical_cursor(prompt):
        return True
    if _HOST_REFERENCE.fullmatch(re.sub(r"^(?:on|using|from)\s+", "", prompt, flags=re.I).rstrip(".!?")):
        return True
    if prefer_dedicated:
        if _EXPLICIT_DEDICATED.search(prompt):
            return False
        return bool(_HOST_REFERENCE.search(prompt) and _ACTION.search(prompt))
    return bool(_APP.search(prompt) or (_PERSONAL.search(prompt) and _ACTION.search(prompt)))


def installed_mac_launch(prompt: str, apps: Iterable[str], prefer_dedicated: bool) -> str | None:
    """Resolve a direct launch command to an exact installed app name."""
    launch = _LAUNCH.match(prompt.strip())
    if not launch or _EXPLICIT_DEDICATED.search(prompt):
        return None
    target = launch.string[launch.end() :]
    for app in sorted(apps, key=len, reverse=True):
        match = re.match(rf"{re.escape(app)}(?=$|\s|[,!?]|\.(?:\s|$))", target, re.I)
        if not match:
            continue
        remainder = target[match.end() :]
        if re.match(r"\s+(?:in (?:the |my )?browser|on the web|online)\b", remainder, re.I):
            return None
        if prefer_dedicated and _APP.search(f"open {app}") and not _HOST_REFERENCE.search(prompt):
            return None
        return app
    return None


def explicit_web_intent(prompt: str, prefer_dedicated: bool = False) -> bool:
    return bool(_WEB.search(prompt) and not explicit_personal_intent(prompt, prefer_dedicated))


def explicit_physical_cursor(prompt: str) -> bool:
    if forbids_physical_cursor(prompt):
        return False
    return bool(
        re.search(
            r"\b(?:use|move|take over)\s+(?:my|the)\s+(?:physical|real|actual)\s+(?:mouse|cursor)\b",
            prompt,
            re.I,
        )
    )


def forbids_physical_cursor(prompt: str) -> bool:
    return bool(
        re.search(
            r"\b(?:do not|don't|never|without|avoid|not)\b[^.!?]{0,60}"
            r"\b(?:(?:physical|real|actual|my)\s+(?:mouse|cursor)|take over (?:my|the) screen)\b"
            r"|\b(?:keep|stay|only|entirely)\b[^.!?]{0,32}\bin the background\b",
            prompt,
            re.I,
        )
    )
