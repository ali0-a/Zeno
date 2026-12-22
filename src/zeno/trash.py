from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

RETENTION_SECONDS = 14 * 24 * 60 * 60


class ChatTrash:
    def __init__(self, directory: Path):
        self.path = directory / "deleted-chats.json"
        self.entries: dict[str, float] = {}
        if self.path.is_file():
            self.entries = json.loads(self.path.read_text(encoding="utf-8"))

    def save(self) -> None:
        fd, temporary = tempfile.mkstemp(prefix=".deleted-chats-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(self.entries, output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def mark(self, chat_id: str) -> float:
        deleted_at = time.time()
        self.entries[chat_id] = deleted_at
        self.save()
        return deleted_at

    def restore(self, chat_id: str) -> None:
        del self.entries[chat_id]
        self.save()

    def expired(self, now: float | None = None) -> set[str]:
        cutoff = (time.time() if now is None else now) - RETENTION_SECONDS
        return {chat_id for chat_id, deleted_at in self.entries.items() if deleted_at <= cutoff}
