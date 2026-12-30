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
    r"\b(?:my|this|the current|the existing)\s+(?:(?:own|actual|personal|existing)\s+)?"
    r"(?:mac(?:book)?|windows(?: (?:pc|computer|desktop|laptop))?|"
    r"computer|pc|laptop|desktop|machine|screen|mouse|keyboard|"
    r"browser|chrome|safari|downloads(?: folder)?|documents(?: folder)?|local files|files|installed apps?)\b"
    r"|\b(?:on|in)\s+(?:the\s+)?(?:finder|file explorer|windows explorer|notepad|textedit|apple notes|"
    r"system settings|windows settings|calculator|terminal|powershell|command prompt)\b"
    r"|(?:/Users/|~/|\b[A-Za-z]:[\\/])",
    re.I,
)
_ACTION = re.compile(
    r"\b(?:open|launch|start|use|create|write|save|edit|find|search|read|move|click|scroll|type|organize|"
    r"rename|copy|check|show|look|inspect|review|view|list|change|set|switch|close|send|research|"
    r"submit|give|ask|post|reply|draft|update|share|upload|export|summarize|"
    r"download|delete|install|make|control)\b",
    re.I,
)
_WEB = re.compile(
    r"https?://|\b(?:wikipedia|research online|search the web|search online|visit (?:a|the) website)\b", re.I
)
_WEB_URL = re.compile(r"""https?://[^\s<>"'`]+""", re.I)
_HOST_REFERENCE = re.compile(
    r"\b(?:my|this|the current|the existing|the host)\s+(?:(?:own|actual|personal|existing)\s+)?"
    r"(?:mac(?:book)?|windows(?: (?:pc|computer|desktop|laptop))?|"
    r"computer|pc|laptop|desktop|machine|screen|mouse|keyboard|"
    r"browser|chrome|safari|downloads(?: folder)?|documents(?: folder)?|local files|files|installed apps?)\b"
    r"|\b(?:on|using|from)\s+(?:my\s+|the\s+)?(?:macos|windows|personal computer|host computer)\b"
    r"|(?:/Users/|\b[A-Za-z]:[\\/])",
    re.I,
)
_EXPLICIT_DEDICATED = re.compile(
    r"\b(?:your|zeno(?:'s)?|the dedicated|the virtual)\s+(?:(?:own|virtual|dedicated)\s+)*"
    r"(?:computer|desktop|virtual machine|vm)\b",
    re.I,
)
_TASK_PREFIX = re.compile(
    r"^(?:(?:ok(?:ay)?|now|please)[,\s]+)*"
    r"(?:(?:can|could|would) (?:you|u) (?:please\s+)?)?"
    r"(?:(?:have|ask) zeno (?:to\s+)?)?",
    re.I,
)
_BROWSER_APP = re.compile(r"(?:google chrome|chrome|chromium|microsoft edge|edge|safari|firefox)", re.I)
_IN_BROWSER = re.compile(
    r"\b(?:in|using|via)\s+(?:(?:my|the|your|an?)\s+)?"
    r"(?:browser|(?:google\s+)?chrome|chromium|safari|firefox|(?:microsoft\s+)?edge)\b|\bon the web\b",
    re.I,
)
_APP_AT_START = re.compile(r"^(?:open|launch|start|use|ask|give|switch to)\s+(?:the\s+)?", re.I)
_APP_DESTINATION = re.compile(r"\b(?:in|into|to|using|via|with)\s+(?:the\s+)?", re.I)


def explicit_personal_intent(prompt: str, prefer_dedicated: bool = False) -> bool:
    """Resolve unambiguous local app/device requests without relying on a model's tool choice."""
    prompt = prompt.strip()
    if _INFORMATIONAL.match(prompt):
        return False
    if explicit_physical_cursor(prompt):
        return True
    # A URL can contain path fragments that look like local directories or drives.
    prompt = _WEB_URL.sub(" ", prompt)
    if _HOST_REFERENCE.fullmatch(re.sub(r"^(?:on|using|from)\s+", "", prompt, flags=re.I).rstrip(".!?")):
        return True
    if prefer_dedicated:
        if _EXPLICIT_DEDICATED.search(prompt):
            return False
        return bool(_HOST_REFERENCE.search(prompt) and _ACTION.search(prompt))
    return bool(_APP.search(prompt) or (_PERSONAL.search(prompt) and _ACTION.search(prompt)))


def app_instruction(prompt: str) -> str | None:
    request = _TASK_PREFIX.sub("", prompt.strip(), count=1)
    if _INFORMATIONAL.match(request) or _EXPLICIT_DEDICATED.search(request):
        return None
    # Quoted content and prompt text after an instruction are not app destinations.
    request = re.sub(r'"[^"\n]*"|“[^”\n]*”|`[^`\n]*`', "", request)
    request = re.split(r":(?:\s|$)", request, maxsplit=1)[0]
    request = re.sub(r"^on (?:my|this) (?:mac(?:book)?|windows(?: pc)?),?\s+", "", request, flags=re.I)
    return request if _ACTION.match(request) and not _IN_BROWSER.search(request) else None


def installed_app_request(prompt: str, apps: Iterable[str], prefer_dedicated: bool) -> str | None:
    """Return an installed application named as part of a direct task."""
    request = app_instruction(prompt)
    if not request:
        return None
    personal = explicit_personal_intent(prompt, prefer_dedicated=True)
    names = sorted(apps, key=len, reverse=True)
    first = _APP_AT_START.match(request)
    matches = [first] if first else []
    matches.extend(_APP_DESTINATION.finditer(request))
    for location in matches:
        for app in names:
            if prefer_dedicated and _BROWSER_APP.fullmatch(app) and not personal:
                continue
            if re.match(rf"{re.escape(app)}(?=$|[\s,:!?]|\.(?:\s|$))", request[location.end() :], re.I):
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
            r"\b(?:do not|don['’]t|never|without|avoid|not)\b[^.!?]{0,60}"
            r"\b(?:(?:physical|real|actual|my)\s+(?:mouse|cursor)|take over (?:my|the) screen)\b"
            r"|\b(?:keep|stay|only|entirely)\b[^.!?]{0,32}\bin the background\b"
            r"|\b(?:keep|leave)\s+my\s+(?:mouse|cursor)\s+free\b"
            r"|\b(?:use|with)\s+(?:(?:your|zeno[’']s)\s+)?(?:own|independent)\s+cursor\b"
            r"|\bbackground only\b",
            prompt,
            re.I,
        )
    )
