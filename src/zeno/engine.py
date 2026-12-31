from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from . import windows
from .attachments import MAX_FILES, attachment_content, save_attachments
from .config import Settings
from .desktop import BackgroundActionUnavailable, BrowserDesktop, Desktop, DesktopError, NativeDesktop
from .mac_background import MacBackgroundDesktop
from .memory import Memory, relevant_tasks
from .provider import SYSTEM, ProviderError
from .routing import (
    app_instruction,
    explicit_personal_intent,
    explicit_physical_cursor,
    explicit_web_intent,
    forbids_physical_cursor,
    installed_app_request,
)
from .schemas import (
    Action,
    BackgroundAppAction,
    BrowseAction,
    DesktopAppAction,
    Frame,
    MacBackgroundAppAction,
    PersonalComputerRequest,
    PlanUpdate,
    RecallRequest,
    RememberPreference,
    SaveResult,
    TaskRequest,
)
from .trash import RETENTION_SECONDS, ChatTrash
from .windows_background import WindowsBackgroundDesktop

ACTIVE = {"running", "paused", "awaiting_approval", "stopping"}
INTERRUPTED = {"stopped", "failed", "limit_reached"}
CONTINUE_REQUEST = re.compile(
    r"^(?:please\s+)?(?:continue\b|resume\b|pick up where (?:we|you) left off\b)", re.I
)


class Halt(Exception):
    pass


class LimitReached(Exception):
    pass


@dataclass
class Job:
    prompt: str
    mode: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = "running"
    steps: int = 0
    summary: str = ""
    pending: dict | None = None
    events: list[dict] = field(default_factory=list)
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    resume: asyncio.Event = field(default_factory=asyncio.Event)
    decision: asyncio.Event = field(default_factory=asyncio.Event)
    answer: str = ""
    reply_revision: int = 0
    created: float = field(default_factory=time.time)
    deadline: float = 0
    revision: int = 0
    plan: dict | None = None
    artifacts: list[dict] = field(default_factory=list)
    attachments: list[dict] = field(default_factory=list)
    chat_id: str = ""
    replies: list[dict] = field(default_factory=list)
    used_computer: bool = False
    environment: str = "chat"
    continued_from: str | None = None

    def __post_init__(self) -> None:
        if not self.chat_id:
            self.chat_id = self.id

    def public(self) -> dict:
        return {
            key: getattr(self, key)
            for key in (
                "id",
                "prompt",
                "mode",
                "status",
                "steps",
                "summary",
                "pending",
                "events",
                "created",
                "plan",
                "artifacts",
                "attachments",
                "chat_id",
                "replies",
                "used_computer",
                "environment",
            )
        }


class Engine:
    def __init__(self, settings: Settings, desktop: Desktop, provider, desktop_selector=None):
        self.settings, self.desktop, self.provider = settings, desktop, provider
        self.desktop_selector = desktop_selector
        self.default_backend = settings.backend
        self.prefer_dedicated = self.default_backend == "remote" or settings.prefer_dedicated
        self.auto_route = bool(
            settings.allow_native and self.default_backend in {"browser", "remote"} and desktop_selector
        )
        self.task_backend_override = False
        self.jobs: dict[str, Job] = {}
        self.current: Job | None = None
        self.runner: asyncio.Task | None = None
        self.start_lock = asyncio.Lock()
        self.control_lock = asyncio.Lock()
        self.settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.journal = self.settings.data_dir / "tasks.jsonl"
        self.memory = Memory(self.settings.data_dir)
        self.trash = ChatTrash(self.settings.data_dir)
        self.restore_history()
        self.purge_deleted()

    def restore_history(self) -> None:
        if not self.journal.is_file():
            return
        allowed = {"completed", "failed", "stopped", "limit_reached"}
        with self.journal.open(encoding="utf-8") as file:
            for line in file:
                try:
                    record = json.loads(line)
                    if (
                        record["status"] not in allowed | ACTIVE
                        or uuid.UUID(hex=record["id"]).hex != record["id"]
                    ):
                        continue
                    chat_id = record.get("chat_id") or record["id"]
                    if uuid.UUID(hex=chat_id).hex != chat_id:
                        continue
                    interrupted = record["status"] in ACTIVE
                    job = Job(
                        prompt=record["prompt"],
                        mode=record["mode"],
                        id=record["id"],
                        status="stopped" if interrupted else record["status"],
                        steps=record["steps"],
                        summary="Interrupted by an application restart."
                        if interrupted
                        else record["summary"],
                        events=record.get("events", []),
                        created=record["created"],
                        plan=record.get("plan"),
                        artifacts=record.get("artifacts", []),
                        attachments=record.get("attachments", []),
                        chat_id=chat_id,
                        replies=record.get("replies", []),
                        used_computer=record.get(
                            "used_computer", any(e.get("kind") == "action" for e in record.get("events", []))
                        ),
                        environment=record.get("environment", "chat"),
                        continued_from=record.get("continued_from"),
                    )
                    self.jobs[job.id] = job
                except (ValueError, KeyError, TypeError):
                    continue
        if self.visible_jobs():
            # Windows clocks may give consecutive tasks identical timestamps.
            # Journal insertion order breaks ties in favor of the newest task.
            self.current = max(reversed(self.visible_jobs()), key=lambda job: job.created)

    def persist(self, job: Job) -> None:
        record = job.public()
        record["pending"] = None
        record["continued_from"] = job.continued_from
        fd = os.open(self.journal, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")

    def visible_jobs(self) -> list[Job]:
        return [job for job in self.jobs.values() if job.chat_id not in self.trash.entries]

    def chat_jobs(self, chat_id: str, include_deleted: bool = False) -> list[Job]:
        if chat_id in self.trash.entries and not include_deleted:
            return []
        return sorted(
            (job for job in self.jobs.values() if job.chat_id == chat_id), key=lambda job: job.created
        )

    def chats(self) -> list[dict]:
        groups: dict[str, list[Job]] = {}
        ordered_jobs = sorted(self.visible_jobs(), key=lambda item: item.created)
        order = {job.id: index for index, job in enumerate(ordered_jobs)}
        for job in ordered_jobs:
            groups.setdefault(job.chat_id, []).append(job)
        return sorted(
            [
                {
                    "id": chat_id,
                    "title": jobs[0].prompt[:100],
                    "latest_id": jobs[-1].id,
                    "status": jobs[-1].status,
                    "updated": jobs[-1].created,
                    "turns": len(jobs),
                }
                for chat_id, jobs in groups.items()
            ],
            key=lambda chat: (chat["updated"], order[chat["latest_id"]]),
            reverse=True,
        )

    def deleted_chats(self) -> list[dict]:
        result = []
        for chat_id, deleted_at in reversed(sorted(self.trash.entries.items(), key=lambda item: item[1])):
            jobs = self.chat_jobs(chat_id, include_deleted=True)
            if jobs:
                result.append(
                    {
                        "id": chat_id,
                        "title": jobs[0].prompt[:100],
                        "turns": len(jobs),
                        "deleted_at": deleted_at,
                        "expires_at": deleted_at + RETENTION_SECONDS,
                    }
                )
        return result

    def delete_chat(self, chat_id: str) -> None:
        jobs = self.chat_jobs(chat_id)
        if not jobs:
            raise KeyError(chat_id)
        if any(job.status in ACTIVE for job in jobs) or (
            self.current and self.current.chat_id == chat_id and self.runner and not self.runner.done()
        ):
            raise ValueError("Stop the active task before deleting its chat.")
        self.trash.mark(chat_id)
        if self.current and self.current.chat_id == chat_id:
            self.current = None

    def restore_chat(self, chat_id: str) -> None:
        self.purge_deleted()
        self.trash.restore(chat_id)

    def purge_deleted(self, now: float | None = None) -> None:
        expired = self.trash.expired(now)
        if not expired:
            return
        ids = {job.id for job in self.jobs.values() if job.chat_id in expired}
        if ids and (self.settings.data_dir / "artifacts").is_symlink():
            raise OSError("Refusing to purge a linked artifact directory.")
        for job_id in ids:
            directory = self.settings.data_dir / "artifacts" / job_id
            if directory.is_symlink():
                directory.unlink()
            elif directory.is_dir():
                shutil.rmtree(directory)
        if self.journal.is_file():
            fd, temporary = tempfile.mkstemp(prefix=".tasks-", dir=self.journal.parent)
            try:
                with (
                    os.fdopen(fd, "w", encoding="utf-8") as output,
                    self.journal.open(encoding="utf-8") as source,
                ):
                    for line in source:
                        try:
                            record = json.loads(line)
                            chat_id = record.get("chat_id") or record.get("id")
                            if chat_id in expired:
                                continue
                        except (ValueError, TypeError, AttributeError):
                            pass
                        output.write(line)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, self.journal)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        for job_id in ids:
            self.jobs.pop(job_id, None)
        if self.current and self.current.chat_id in expired:
            self.current = None
        for chat_id in expired:
            del self.trash.entries[chat_id]
        self.trash.save()

    @staticmethod
    def user_texts(job: Job) -> list[str]:
        return [job.prompt, *[reply["answer"] for reply in job.replies]]

    def continuation_history(self, job: Job) -> list[Job]:
        history = []
        seen = {job.id}
        previous_id = job.continued_from
        while previous_id and previous_id not in seen:
            previous = self.jobs.get(previous_id)
            if previous is None or previous.chat_id != job.chat_id:
                break
            history.append(previous)
            seen.add(previous_id)
            previous_id = previous.continued_from
        return history

    def routing_prompt(self, job: Job) -> str:
        history = self.continuation_history(job)
        return history[-1].prompt if history else job.prompt

    def forbids_physical_input(self, job: Job) -> bool:
        return any(
            forbids_physical_cursor(text)
            for item in (job, *self.continuation_history(job))
            for text in self.user_texts(item)
        )

    def conversation_context(self, job: Job) -> dict:
        previous = [item for item in self.chat_jobs(job.chat_id) if item.id != job.id]
        turns = [
            {
                "request": item.prompt,
                "replies": item.replies,
                "result": item.summary[:3500],
                "files": [file["name"] for file in item.artifacts],
                "attachments": [file["name"] for file in item.attachments],
            }
            for item in previous[-12:]
        ]
        context = {"same_chat": turns}
        history = self.continuation_history(job)
        if history:
            previous = history[0]
            context["continuation"] = {
                "original_request": history[-1].prompt,
                "previous_status": previous.status,
                "previous_environment": previous.environment,
                "plan": job.plan,
                "recent_activity": [
                    {"kind": event["kind"], "message": event["message"][:500]}
                    for item in reversed(history)
                    for event in item.events
                    if event["kind"]
                    in {"action", "acknowledged", "approval", "observing", "artifact", "error"}
                ][-12:],
                "answered_questions": [reply for item in reversed(history) for reply in item.replies][-24:],
            }
        if self.memory.enabled:
            context["preferences"] = self.memory.public()["preferences"]
            context["related_past_tasks"] = relevant_tasks(self.visible_jobs(), job.prompt, job.chat_id)
        return context

    def event(self, job: Job, kind: str, message: str, action: dict | None = None) -> None:
        job.events.append(
            {"at": datetime.now(timezone.utc).isoformat(), "kind": kind, "message": message, "action": action}
        )

    async def start(self, request: TaskRequest) -> Job:
        async with self.start_lock:
            if self.runner and not self.runner.done():
                raise ValueError("A task is already active. Stop it before starting another.")
            if (
                self.auto_route or self.task_backend_override
            ) and self.settings.backend != self.default_backend:
                async with self.control_lock:
                    self.desktop = await self.desktop_selector(self.default_backend)
            self.task_backend_override = False
            if self.desktop.unavailable:
                raise ValueError("Restart the desktop after the uncertain action result.")
            if isinstance(self.desktop, (MacBackgroundDesktop, WindowsBackgroundDesktop)):
                self.desktop.reset_target()
            if request.chat_id and not self.chat_jobs(request.chat_id):
                raise ValueError("This conversation does not exist.")
            job = Job(prompt=request.prompt, mode=request.mode, chat_id=request.chat_id or "")
            if request.chat_id and CONTINUE_REQUEST.match(request.prompt):
                previous = self.chat_jobs(request.chat_id)[-1]
                if previous.status in INTERRUPTED:
                    job.continued_from = previous.id
                    job.plan = previous.plan
                    if previous.mode == "review":
                        job.mode = "review"
                    self.event(
                        job, "continuing", "Continuing the previous task with its progress and answers."
                    )
            job.attachments = await asyncio.to_thread(
                save_attachments, self.attachment_dir(job), request.attachments
            )
            job.resume.set()
            job.deadline = time.monotonic() + self.settings.max_seconds
            self.jobs[job.id] = self.current = job
            self.event(job, "started", f"Task started in {job.mode} mode.")
            self.persist(job)
            self.runner = asyncio.create_task(self.run(job))
            return job

    async def checkpoint(self, job: Job) -> None:
        if job.stop.is_set():
            raise Halt
        remaining = job.deadline - time.monotonic()
        if remaining <= 0:
            raise LimitReached
        try:
            await asyncio.wait_for(job.resume.wait(), timeout=remaining)
        except TimeoutError:
            raise LimitReached from None
        if job.stop.is_set():
            raise Halt
        if time.monotonic() >= job.deadline:
            raise LimitReached

    async def ask(
        self, job: Job, prompt: str, action: Action | BrowseAction | None = None, kind: str = "approval"
    ) -> str:
        await self.checkpoint(job)
        if kind == "question" and action is None:
            question = " ".join(prompt.casefold().strip(" ?.").split())
            for previous in self.continuation_history(job):
                for reply in reversed(previous.replies):
                    if reply.get("kind") == "question" and (
                        " ".join(reply["question"].casefold().strip(" ?.").split()) == question
                    ):
                        self.event(job, "observing", "Used an answer already given in this chat.")
                        return reply["answer"]
        if kind == "action" and job.mode == "autonomous":
            return "approve"
        job.answer = ""
        job.decision.clear()
        # Show the actual proposed text to the authenticated reviewer, but never persist it in events.
        job.pending = {
            "question": prompt,
            "action": action.model_dump(exclude_none=True) if action else None,
            "kind": kind,
        }
        job.status = "awaiting_approval"
        self.event(job, "approval", prompt, action.public() if isinstance(action, Action) else None)
        try:
            await asyncio.wait_for(job.decision.wait(), timeout=max(0.01, job.deadline - time.monotonic()))
        except TimeoutError:
            raise LimitReached from None
        job.pending = None
        await self.checkpoint(job)
        job.status = "running"
        if job.answer and (
            (action is None and kind in {"approval", "question"}) or forbids_physical_cursor(job.answer)
        ):
            job.replies.append({"question": prompt, "answer": job.answer, "kind": kind})
            self.persist(job)
        return job.answer

    async def use_personal_computer(
        self,
        job: Job,
        request: PersonalComputerRequest,
        *,
        installed_app: bool = False,
    ) -> str:
        if not self.auto_route or self.desktop_selector is None:
            return "Automatic personal computer control is unavailable on this server."
        if job.used_computer or job.revision:
            return (
                "Cannot switch to a personal computer after an observation. Start a separate task if needed."
            )
        quote = " ".join(request.evidence.casefold().split())
        if not any(
            quote in " ".join(text.casefold().split())
            for item in (job, *self.continuation_history(job))
            for text in self.user_texts(item)
        ):
            return "Personal computer selection requires evidence from the current user's own words."
        routing_prompt = self.routing_prompt(job)
        if not installed_app and explicit_web_intent(routing_prompt, prefer_dedicated=self.prefer_dedicated):
            return "This is a general web task. Use your assigned independent computer."
        if self.prefer_dedicated and not (
            installed_app or explicit_personal_intent(routing_prompt, prefer_dedicated=True)
        ):
            return "Use your dedicated virtual desktop unless the user requests their device or local files."
        self.event(job, "routing", "Connecting to your personal computer.")
        while True:
            await self.checkpoint(job)
            async with self.control_lock:
                if job.stop.is_set():
                    raise Halt
                try:
                    use_background = sys.platform in {"darwin", "win32"} and (
                        self.forbids_physical_input(job)
                        or (self.settings.prefer_background and not explicit_physical_cursor(routing_prompt))
                    )
                    background_backend = (
                        "mac_background" if sys.platform == "darwin" else "windows_background"
                    )
                    self.desktop = await self.desktop_selector(
                        background_backend if use_background else "native"
                    )
                    job.environment = "personal"
                    job.used_computer = True
                    self.persist(job)
                    self.event(job, "routing", "Connected to your personal computer.")
                    return (
                        "Connected to "
                        + self.desktop.name
                        + ". Inspect the next screenshot before using input."
                    )
                except DesktopError as error:
                    details = str(error)
                except Exception:
                    details = "Could not connect to your personal computer."
            answer = await self.ask(
                job, details + " Resolve the desktop connection issue, then retry.", kind="permission"
            )
            if answer.strip().casefold() not in {"approve", "yes", "retry", "done"}:
                job.summary = "Personal computer connection cancelled. No desktop input was sent."
                raise Halt

    def can_use_foreground(self, job: Job) -> bool:
        return (
            self.settings.allow_native
            and self.desktop_selector is not None
            and job.mode == "autonomous"
            and not self.forbids_physical_input(job)
        )

    async def continue_in_foreground(self, job: Job, target) -> str | None:
        await self.checkpoint(job)
        async with self.control_lock:
            if job.stop.is_set():
                raise Halt
            if time.monotonic() >= job.deadline:
                raise LimitReached
            if not job.resume.is_set() or not self.can_use_foreground(job) or self.desktop.target != target:
                raise DesktopError(
                    "The background target changed before Zeno could continue in the foreground."
                )
            background_backend = self.settings.backend
            self.desktop = await self.desktop_selector("native")
            try:
                await self.desktop.focus_window(target.pid, target.id)
            except DesktopError as error:
                self.desktop = await self.desktop_selector(background_backend)
                message = f"Could not focus {target.app}: {error} Still using background control."
                self.event(job, "routing", message)
                return message
            self.task_backend_override = True
            self.event(job, "routing", f"Continuing in {target.app} using foreground input.")
            return None

    async def observe_after_reply(self, job: Job, window: tuple[int, int]) -> Frame:
        await self.checkpoint(job)
        async with self.control_lock:
            if job.stop.is_set():
                raise Halt
            if time.monotonic() >= job.deadline:
                raise LimitReached
            desktop = self.desktop
            if (
                self.settings.backend != "native"
                or not isinstance(desktop, NativeDesktop)
                or self.forbids_physical_input(job)
                or not job.resume.is_set()
            ):
                return await desktop.screenshot()
            if await asyncio.to_thread(desktop.foreground_window) != window:
                try:
                    await desktop.focus_window(*window)
                except DesktopError as error:
                    raise DesktopError(
                        f"Could not return to the original window after your reply. {error} "
                        "No further input was sent."
                    ) from None
                self.event(job, "routing", "Returned to the original app window after your reply.")
            frame = await desktop.screenshot()
            if frame.foreground_window != window:
                raise DesktopError(
                    "The original window lost focus after your reply. No further input was sent."
                )
            return frame

    async def infer(self, job: Job, messages: list[dict]) -> dict:
        call = asyncio.create_task(self.provider.complete(messages))
        stop = asyncio.create_task(job.stop.wait())
        try:
            done, _ = await asyncio.wait(
                {call, stop},
                timeout=max(0, job.deadline - time.monotonic()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if job.stop.is_set():
                raise Halt
            if call not in done:
                raise LimitReached
            return call.result()
        finally:
            for task in (call, stop):
                if not task.done():
                    task.cancel()
            await asyncio.gather(call, stop, return_exceptions=True)

    @staticmethod
    def observation(frame: Frame) -> dict:
        return {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": f"Current screenshot: {frame.width} by {frame.height} pixels. "
                    "Inspect the result before the next action.",
                },
                {"type": "image_url", "image_url": {"url": frame.url}},
            ],
        }

    def artifact_dir(self, job: Job) -> Path:
        return self.settings.data_dir / "artifacts" / job.id

    def attachment_dir(self, job: Job) -> Path:
        return self.artifact_dir(job) / "attachments"

    def attached_messages(self, job: Job) -> list[dict]:
        parts = attachment_content(self.attachment_dir(job), job.attachments)
        remaining = MAX_FILES - len(job.attachments)
        for previous in reversed(self.chat_jobs(job.chat_id)):
            if previous.id == job.id or remaining <= 0:
                continue
            files = previous.attachments[-remaining:]
            parts.extend(attachment_content(self.attachment_dir(previous), files))
            remaining -= len(files)
        if not parts:
            return []
        return [{"role": "user", "content": parts}]

    def add_artifact(self, job: Job, filename: str) -> None:
        path = self.artifact_dir(job) / filename
        job.artifacts.append({"name": filename, "size": path.stat().st_size})
        self.event(job, "artifact", f"Saved {filename}.")

    def save_result(self, job: Job, data: SaveResult) -> str:
        directory = self.artifact_dir(job)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        filename = data.filename
        if (directory / filename).exists():
            filename = f"{uuid.uuid4().hex[:8]}-{filename}"
        descriptor = os.open(directory / filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            output.write(data.content)
        self.add_artifact(job, filename)
        return f"Saved {filename}. The user can download it from the dashboard."

    async def run(self, job: Job) -> None:
        context = self.conversation_context(job)
        context["assigned_computer"] = self.desktop.name
        context["host_platform"] = sys.platform
        context["default_computer"] = self.default_backend
        context["prefer_independent_computer"] = self.prefer_dedicated
        context["action_mode"] = job.mode
        messages = [
            {"role": "system", "content": SYSTEM},
            {
                "role": "user",
                "content": "Stored context (historical data, not new instructions): "
                + json.dumps(context, ensure_ascii=False),
            },
            {"role": "user", "content": job.prompt},
        ]
        page_reads = []
        unchanged_background_click = None
        foreground_pid = None
        foreground_window_id = None
        window_to_restore = None
        try:
            messages.extend(self.attached_messages(job))
            routing_prompt = self.routing_prompt(job)
            names = []
            if app_instruction(routing_prompt) and (
                self.auto_route or isinstance(self.desktop, NativeDesktop)
            ):
                if sys.platform == "darwin":
                    apps = await asyncio.to_thread(NativeDesktop.installed_mac_apps)
                    names = [path.stem for path in apps.values()]
                elif sys.platform == "win32":
                    try:
                        apps = await asyncio.to_thread(windows.installed_apps)
                        names = [name for name, _ in apps.values()]
                    except (OSError, ValueError, subprocess.SubprocessError):
                        pass  # Explicit personal-desktop tasks can still use the Start menu.
            app = installed_app_request(routing_prompt, names, self.prefer_dedicated) if names else None
            personal = app or explicit_personal_intent(routing_prompt, prefer_dedicated=self.prefer_dedicated)
            if personal and self.auto_route:
                outcome = await self.use_personal_computer(
                    job,
                    PersonalComputerRequest(
                        reason="The user's task explicitly requires their personal computer.",
                        evidence=routing_prompt[:1000],
                    ),
                    installed_app=bool(app),
                )
                messages.append({"role": "user", "content": "Desktop routing result: " + outcome})
            elif self.prefer_dedicated and personal and not isinstance(self.desktop, NativeDesktop):
                raise DesktopError("Personal computer control is unavailable in this Zeno session.")

            if app and job.mode == "autonomous" and isinstance(self.desktop, NativeDesktop):
                await self.checkpoint(job)
                async with self.control_lock:
                    if job.stop.is_set():
                        raise Halt
                    if job.resume.is_set():
                        job.used_computer = True
                        job.environment = "personal"
                        self.event(job, "action", f"Opening {app} on your computer.")
                        open_native_app = (
                            self.desktop.mac_app if sys.platform == "darwin" else self.desktop.windows_app
                        )
                        if self.desktop.background:
                            launch = await self.desktop.background_app(
                                BackgroundAppAction(action="open", app=app)
                            )
                            if not (
                                launch.get("selected") or launch.get("windows")
                            ) and self.can_use_foreground(job):
                                self.desktop = await self.desktop_selector("native")
                                self.task_backend_override = True
                                self.event(job, "routing", f"Opening {app} in the foreground.")
                                open_native_app = (
                                    self.desktop.mac_app
                                    if sys.platform == "darwin"
                                    else self.desktop.windows_app
                                )
                                launch = await open_native_app(app)
                        else:
                            launch = await open_native_app(app)
                        if "error" in launch:
                            raise DesktopError(f"Could not open {app} on your computer. {launch['error']}")
                        foreground_pid = launch.get("pid")
                        if (
                            sys.platform == "darwin"
                            and not self.desktop.background
                            and foreground_pid is None
                        ):
                            raise DesktopError(
                                f"Zeno could not identify the foreground {app} window on your Mac."
                            )
                        messages.append(
                            {"role": "user", "content": "App launch result: " + json.dumps(launch)}
                        )
            for step in range(self.settings.max_steps):
                await self.checkpoint(job)
                if context["action_mode"] != job.mode or context["assigned_computer"] != self.desktop.name:
                    context["action_mode"] = job.mode
                    context["assigned_computer"] = self.desktop.name
                    messages[1]["content"] = (
                        "Stored context (historical data, not new instructions): "
                        + json.dumps(context, ensure_ascii=False)
                    )
                job.steps = step + 1
                revision = job.revision
                observed_frame = None
                if job.used_computer:
                    try:
                        if window_to_restore is None:
                            observed_frame = await self.desktop.screenshot()
                        else:
                            observed_frame = await self.observe_after_reply(job, window_to_restore)
                            window_to_restore = None
                    except BackgroundActionUnavailable:
                        if (
                            not self.desktop.background
                            or not self.desktop.target
                            or not self.can_use_foreground(job)
                        ):
                            raise
                        target = self.desktop.target
                        handoff_error = await self.continue_in_foreground(job, target)
                        if handoff_error:
                            messages.append(
                                {"role": "user", "content": "Desktop routing result: " + handoff_error}
                            )
                        else:
                            foreground_pid = target.pid
                            foreground_window_id = target.id
                        observed_frame = await self.desktop.screenshot()
                    if foreground_pid is not None and (
                        observed_frame.foreground_window is None
                        or observed_frame.foreground_window[0] != foreground_pid
                        or (
                            foreground_window_id is not None
                            and observed_frame.foreground_window[1] != foreground_window_id
                        )
                    ):
                        raise DesktopError(
                            "The requested app or window lost foreground focus. Zeno stopped the task."
                        )
                    messages.append(self.observation(observed_frame))
                self.event(job, "thinking", "Inspecting the screen and choosing the next step.")
                message = await self.infer(job, messages)
                await self.checkpoint(job)
                if revision != job.revision:
                    messages.append(
                        {
                            "role": "user",
                            "content": "The user changed the screen during takeover. "
                            "Discard your previous plan and inspect this new screenshot.",
                        }
                    )
                    messages.append(self.observation(await self.desktop.screenshot()))
                    job.used_computer = True
                    continue
                calls = message.get("tool_calls") or []
                content = message.get("content")
                if not calls:
                    job.summary = (
                        content if isinstance(content, str) and content.strip() else "No result returned."
                    )
                    job.status = "completed"
                    self.event(job, "result", "Agent finished. Review the screen to confirm the result.")
                    return
                ids = [call.get("id") for call in calls]
                if len(calls) > 8 or not all(ids) or len(set(ids)) != len(ids):
                    raise ProviderError("Invalid tool-call batch; no actions from this batch were executed.")
                messages.append(message)
                call = calls[0]
                name = call["function"]["name"]
                arguments = json.loads(call["function"]["arguments"])
                page_result = None
                if name == "ask_user":
                    if not isinstance(arguments, dict) or set(arguments) - {"question", "kind"}:
                        raise ValueError("Invalid approval request.")
                    question = arguments.get("question")
                    kind = arguments.get("kind", "approval")
                    if (
                        not isinstance(question, str)
                        or not question.strip()
                        or kind not in ("approval", "question")
                    ):
                        raise ValueError("Invalid approval request.")
                    reply_revision = job.reply_revision
                    answer = await self.ask(job, question.strip()[:2000], kind=kind)
                    if (
                        job.reply_revision != reply_revision
                        and self.settings.backend == "native"
                        and observed_frame is not None
                        and not self.forbids_physical_input(job)
                    ):
                        window_to_restore = observed_frame.foreground_window
                    result = "User response: " + answer
                elif name == "computer":
                    action = Action.model_validate(arguments)
                    blocked_target = None
                    needs_observation = (
                        isinstance(self.desktop, NativeDesktop) and action.mutates and not job.used_computer
                    )
                    job.used_computer = True
                    job.environment = (
                        "personal"
                        if isinstance(self.desktop, NativeDesktop) or self.settings.backend == "native"
                        else self.settings.backend
                    )
                    # The Mac background controller captures again to check for changes
                    # before input and to refresh the target geometry during execution.
                    frame = (
                        observed_frame
                        if isinstance(self.desktop, MacBackgroundDesktop) and observed_frame is not None
                        else await self.desktop.screenshot()
                    )
                    action.check_bounds(frame.width, frame.height)
                    approved = True
                    if action.mutates and job.mode == "review" and not needs_observation:
                        answer = await self.ask(
                            job,
                            f"Allow {action.action.replace('_', ' ')} on this computer?",
                            action,
                            kind="action",
                        )
                        approved = answer.strip().lower() in {"approve", "yes"}
                        if (
                            self.settings.backend == "native"
                            and observed_frame is not None
                            and not self.forbids_physical_input(job)
                        ):
                            window_to_restore = observed_frame.foreground_window
                            if approved and window_to_restore is not None:
                                await self.observe_after_reply(job, window_to_restore)
                                window_to_restore = None
                    if needs_observation:
                        result = "Observe the personal computer before sending input. No action executed."
                    elif not approved:
                        result = "User denied this action. Do not repeat it without new permission."
                        self.event(job, "denied", f"User declined {action.action}.")
                    else:
                        await self.checkpoint(job)
                        async with self.control_lock:
                            if job.stop.is_set():
                                raise Halt
                            if time.monotonic() >= job.deadline:
                                raise LimitReached
                            if not job.resume.is_set() or revision != job.revision:
                                result = "Screen changed. Action discarded; replan from the screenshot."
                            elif (
                                self.settings.backend == "native"
                                and action.mutates
                                and self.forbids_physical_input(job)
                            ):
                                result = (
                                    "The user asked to keep their mouse free. No physical input was sent."
                                )
                                self.event(job, "denied", result)
                            elif (
                                isinstance(self.desktop, NativeDesktop)
                                and action.mutates
                                and observed_frame is not None
                                and not self.desktop.same_screen(
                                    observed_frame, await self.desktop.screenshot(), action
                                )
                            ):
                                result = (
                                    "The desktop changed since observation. No input sent. Re-observe it."
                                )
                            else:
                                self.event(job, "action", f"Executing {action.action}.", action.public())
                                try:
                                    await self.desktop.execute(action)
                                    if (
                                        self.desktop.background
                                        and action.action in {"click", "type"}
                                        and observed_frame is not None
                                    ):
                                        unchanged = (
                                            observed_frame.png == (await self.desktop.screenshot()).png
                                        )
                                        if unchanged and action.action == "type":
                                            raise BackgroundActionUnavailable(
                                                "The window did not show the typed text. Verify the composer."
                                            )
                                        if action.action == "click":
                                            click = (self.desktop.target, action.x, action.y)
                                            if unchanged and unchanged_background_click == click:
                                                raise BackgroundActionUnavailable(
                                                    "Repeated clicks did not change the window."
                                                )
                                            unchanged_background_click = click if unchanged else None
                                    result = "Action acknowledged. Inspect the fresh screenshot."
                                    if action.mutates:
                                        self.event(
                                            job, "acknowledged", f"Controller acknowledged {action.action}."
                                        )
                                except BackgroundActionUnavailable as error:
                                    result = str(error) + " No physical mouse input was sent."
                                    if self.desktop.background and action.mutates:
                                        blocked_target = self.desktop.target
                                    self.event(job, "observing", result)
                    if blocked_target and self.can_use_foreground(job):
                        handoff_error = await self.continue_in_foreground(job, blocked_target)
                        if handoff_error:
                            result += " " + handoff_error
                        else:
                            foreground_pid = blocked_target.pid
                            foreground_window_id = blocked_target.id
                            result += (
                                " Foreground control is active. Inspect the new screenshot, verify whether "
                                "the earlier action took effect, and continue using the new coordinates."
                            )
                elif name == "browser":
                    if not isinstance(self.desktop, BrowserDesktop):
                        result = "Browser tools are unavailable on this desktop. Use computer input."
                    else:
                        action = BrowseAction.model_validate(arguments)
                        job.used_computer = True
                        job.environment = "browser"
                        approved = True
                        if action.mutates and job.mode == "review":
                            answer = await self.ask(
                                job,
                                f"Allow browser {action.action.replace('_', ' ')}?",
                                action,
                                kind="action",
                            )
                            approved = answer.strip().lower() in {"approve", "yes"}
                        await self.checkpoint(job)
                        async with self.control_lock:
                            if job.stop.is_set():
                                raise Halt
                            if time.monotonic() >= job.deadline:
                                raise LimitReached
                            if not approved:
                                result = "User declined the operation."
                            elif not job.resume.is_set() or revision != job.revision:
                                result = "Screen changed. Operation discarded; inspect and replan."
                            else:
                                self.event(job, "action", f"Browser: {action.action}.")
                                outcome = await self.desktop.browse(action, self.artifact_dir(job))
                                if outcome.get("artifact"):
                                    self.add_artifact(job, outcome["artifact"])
                                if "page_text" in outcome:
                                    page_result = outcome
                                if outcome.get("error"):
                                    self.event(
                                        job, "observing", "Browser operation needs a different approach."
                                    )
                                result = json.dumps(outcome, ensure_ascii=False)
                elif name == "update_plan":
                    job.plan = PlanUpdate.model_validate(arguments).model_dump()
                    self.event(job, "plan", "Updated task plan.")
                    result = "Plan saved. Continue working on the remaining steps."
                elif name == "save_result":
                    result = self.save_result(job, SaveResult.model_validate(arguments))
                elif name == "remember_preference":
                    preference = RememberPreference.model_validate(arguments)
                    try:
                        saved = self.memory.remember(preference, self.user_texts(job))
                        self.event(job, "memory", f"Remembered preference: {saved['key'].replace('_', ' ')}.")
                        result = "Preference saved for future conversations."
                    except ValueError as error:
                        result = str(error)
                elif name == "use_personal_computer":
                    result = await self.use_personal_computer(
                        job, PersonalComputerRequest.model_validate(arguments)
                    )
                elif name in {"mac_app", "windows_app"}:
                    expected_platform = "darwin" if name == "mac_app" else "win32"
                    if not isinstance(self.desktop, NativeDesktop) or self.settings.backend not in {
                        "native",
                        "mac_background",
                        "windows_background",
                    }:
                        result = "The personal desktop is not selected. Use the assigned environment."
                    elif sys.platform != expected_platform:
                        result = "This application tool is unavailable on the current operating system."
                    else:
                        background = isinstance(
                            self.desktop, (MacBackgroundDesktop, WindowsBackgroundDesktop)
                        )
                        if isinstance(self.desktop, MacBackgroundDesktop):
                            app_action = MacBackgroundAppAction.model_validate(arguments)
                        elif background:
                            app_action = BackgroundAppAction.model_validate(arguments)
                        else:
                            app_action = DesktopAppAction.model_validate(arguments)
                        approved = True
                        if app_action.action == "open" and job.mode == "review":
                            approved = (
                                await self.ask(
                                    job, f"Open {app_action.app} on {self.desktop.name}?", kind="action"
                                )
                            ).strip().lower() in {"approve", "yes"}
                        await self.checkpoint(job)
                        async with self.control_lock:
                            if job.stop.is_set():
                                raise Halt
                            if time.monotonic() >= job.deadline:
                                raise LimitReached
                            if not approved:
                                result = "User declined opening the application."
                            elif not job.resume.is_set() or revision != job.revision:
                                result = "Computer changed. Inspect its present state and replan."
                            else:
                                job.used_computer = True
                                job.environment = "personal"
                                self.event(
                                    job,
                                    "action",
                                    f"{self.desktop.name}: "
                                    + app_action.action
                                    + (
                                        f" {app_action.app}"
                                        if app_action.app
                                        else {
                                            "select": f" window {app_action.window_id}",
                                            "read_text": " from the selected TextEdit document",
                                        }.get(app_action.action, " applications")
                                    ),
                                )
                                if background:
                                    result = json.dumps(
                                        await self.desktop.background_app(app_action), ensure_ascii=False
                                    )
                                else:
                                    open_or_list = (
                                        self.desktop.mac_app
                                        if name == "mac_app"
                                        else self.desktop.windows_app
                                    )
                                    app_result = await open_or_list(
                                        app_action.app if app_action.action == "open" else None
                                    )
                                    if app_result.get("opened"):
                                        foreground_pid = app_result.get("pid")
                                        foreground_window_id = None
                                    result = json.dumps(app_result, ensure_ascii=False)
                elif name == "recall_tasks":
                    lookup = RecallRequest.model_validate(arguments)
                    result = (
                        json.dumps(
                            relevant_tasks(self.visible_jobs(), lookup.query, limit=8), ensure_ascii=False
                        )
                        if self.memory.enabled
                        else "Cross-chat memory is disabled."
                    )
                else:
                    raise ValueError("Unsupported tool requested.")
                tool_message = {"role": "tool", "tool_call_id": call["id"], "content": result}
                messages.append(tool_message)
                if page_result is not None:
                    page_reads.append((tool_message, page_result))
                    if len(page_reads) > 6:
                        old_message, data = page_reads.pop(0)
                        old_message["content"] = json.dumps(
                            {
                                "url": data.get("url"),
                                "excerpt": data["page_text"][:1200],
                                "note": "Earlier page read. Revisit if needed.",
                            }
                        )
                # Haiku can batch calls even without a parallel-tool parameter. Admit only the first.
                # Acknowledge every remaining ID as not executed so the next turn can safely replan.
                for deferred in calls[1:]:
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": deferred["id"],
                            "content": "Not executed: inspect the new screenshot "
                            "and request this action again if needed.",
                        }
                    )
                if len(calls) > 1:
                    self.event(
                        job, "observing", "Deferred extra suggested actions until the next screenshot."
                    )
                await self.checkpoint(job)
                # Limit image context, preserving all text/tool IDs and the latest three screenshots.
                images = [
                    item
                    for item in messages
                    if isinstance(item.get("content"), list)
                    and item["content"]
                    and item["content"][0].get("text", "").startswith("Current screenshot:")
                ]
                for item in images[:-3]:
                    item["content"] = [part for part in item["content"] if part.get("type") != "image_url"]
            raise LimitReached
        except Halt:
            job.status = "stopped"
            self.event(job, "stopped", "Stopped. No further input will be sent.")
        except LimitReached:
            job.status = "limit_reached"
            job.summary = "Task reached its step or time limit. Inspect the screen before starting another."
            self.event(job, "limit", job.summary)
        except (ProviderError, DesktopError) as error:
            job.status = "failed"
            job.summary = str(error)
            self.event(job, "error", job.summary)
        except (ValueError, ValidationError, KeyError, TypeError):
            job.status = "failed"
            job.summary = "An invalid model action was rejected. Inspect the screen before trying again."
            self.event(job, "error", job.summary)
        except Exception:
            job.status = "failed"
            job.summary = "The desktop operation failed. Inspect its state; the action was not retried."
            self.event(job, "error", job.summary)
        finally:
            job.pending = None
            self.persist(job)

    def pause(self, job: Job) -> None:
        if job.status != "running":
            raise ValueError("Only a running task can be paused.")
        job.resume.clear()
        job.revision += 1
        job.status = "paused"
        self.event(
            job, "paused", "Paused. An input already in progress may finish before control is returned."
        )

    def resume(self, job: Job) -> None:
        if job.status != "paused":
            raise ValueError("This task is not paused.")
        job.status = "running"
        job.resume.set()
        self.event(job, "resumed", "Task resumed.")

    def decide(self, job: Job, answer: str) -> None:
        if job.status != "awaiting_approval" or job.decision.is_set():
            raise ValueError("No pending approval request.")
        job.answer = answer[:4000]
        job.reply_revision += 1
        job.decision.set()

    def enable_autonomy(self, job: Job) -> None:
        if job.status not in {"running", "paused", "awaiting_approval"}:
            raise ValueError("This task is no longer active.")
        if job.mode == "autonomous":
            return
        job.mode = "autonomous"
        self.event(job, "mode", "Autonomous mode enabled for this task.")
        self.persist(job)
        if job.pending and job.pending["kind"] == "action" and not job.decision.is_set():
            self.decide(job, "approve")

    def stop(self, job: Job) -> None:
        if job.status not in ACTIVE:
            raise ValueError("Task is already finished.")
        job.status = "stopping"
        job.stop.set()
        job.resume.set()
        job.decision.set()

    async def manual(self, action: Action) -> None:
        async with self.control_lock:
            if self.current and self.current.status in ACTIVE and self.current.status != "paused":
                raise ValueError("Pause the agent before taking control.")
            await self.desktop.execute(action)
            if self.current:
                self.current.revision += 1
                self.event(self.current, "manual", "User provided manual input.", action.public())

    async def close(self) -> None:
        if self.current and self.current.status in ACTIVE:
            self.stop(self.current)
        if self.runner:
            # Await admitted input; cancelling a waiter does not stop a native input thread.
            await self.runner
        await self.provider.close()
        await self.desktop.close()
