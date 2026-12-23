from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .schemas import Preference, RememberPreference


def words(text: str) -> set[str]:
    common = {
        "the",
        "and",
        "that",
        "this",
        "with",
        "from",
        "what",
        "when",
        "where",
        "which",
        "have",
        "your",
        "you",
        "please",
        "would",
        "could",
        "should",
        "want",
        "tell",
        "task",
        "chat",
        "zeno",
    }
    return set(re.findall(r"[\w-]{3,}", text.casefold())) - common


def relevant_tasks(jobs, query: str, exclude_chat: str = "", limit: int = 5) -> list[dict]:
    terms = words(query)
    candidates = [job for job in jobs if job.chat_id != exclude_chat and job.status == "completed"]
    ranked = sorted(
        reversed(candidates),
        key=lambda j: (len(terms & words(j.prompt + " " + j.summary)), j.created),
        reverse=True,
    )
    broad_history = bool(
        re.search(r"\b(past|previous|recent|earlier|history|yesterday|last task|last chat)\b", query, re.I)
    )
    selected = [job for job in ranked if terms & words(job.prompt + " " + job.summary)]
    if broad_history and not selected:
        selected = ranked
    return [
        {
            "chat_id": j.chat_id,
            "request": j.prompt[:1200],
            "result": j.summary[:2200],
            "date": datetime.fromtimestamp(j.created, timezone.utc).date().isoformat(),
        }
        for j in selected[:limit]
    ]


class Memory:
    """Small user-editable preference store. Prior chats are retrieved from the task journal."""

    def __init__(self, data_dir: Path):
        self.path = data_dir / "memory.json"
        self.enabled = True
        self.preferences: dict[str, dict] = {}
        if self.path.is_file():
            existing = json.loads(self.path.read_text(encoding="utf-8"))
            self.enabled = bool(existing.get("enabled", True))
            self.preferences = existing.get("preferences", {})

    def public(self) -> dict:
        return {"enabled": self.enabled, "preferences": list(self.preferences.values())}

    def persist(self) -> None:
        fd, temporary = tempfile.mkstemp(prefix=".memory-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(
                    {"enabled": self.enabled, "preferences": self.preferences}, output, ensure_ascii=False
                )
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def put(self, preference: Preference) -> dict:
        key = preference.key.strip().lower().replace(" ", "_")
        if re.search(r"\b(password|secret|api[ _-]?key|access[ _-]?token|credit[ _-]?card)\b", key, re.I):
            raise ValueError("Keep credentials and financial secrets out of preference memory.")
        if re.search(
            r"\bsk-[\w-]{12,}|\b(?:password|api[ _-]?key|access[ _-]?token)\s*[:=]", preference.value, re.I
        ):
            raise ValueError("Keep credentials out of preference memory.")
        if key not in self.preferences and len(self.preferences) >= 50:
            raise ValueError("Memory is full. Remove an outdated preference first.")
        item = {"key": key, "value": preference.value, "updated_at": datetime.now(timezone.utc).isoformat()}
        self.preferences[key] = item
        self.persist()
        return item

    def remember(self, preference: RememberPreference, user_texts: list[str]) -> dict:
        if not self.enabled:
            raise ValueError("Memory is turned off.")
        evidence = " ".join(preference.evidence.casefold().split())
        if not any(evidence in " ".join(text.casefold().split()) for text in user_texts):
            raise ValueError("Preference evidence must come directly from the user's own messages.")
        return self.put(preference)

    def remove(self, key: str) -> None:
        if key not in self.preferences:
            raise KeyError(key)
        del self.preferences[key]
        self.persist()

    def toggle(self, enabled: bool) -> None:
        self.enabled = enabled
        self.persist()
