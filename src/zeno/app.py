from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import Settings
from .desktop import BrowserDesktop, DesktopError, NativeDesktop, RemoteDesktop
from .engine import ACTIVE, Engine
from .provider import OpenRouter
from .schemas import Action, Preference, TaskRequest

STATIC = Path(__file__).parent / "static"


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str
    answer: str = Field(default="", max_length=4000)


class MemoryToggle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


def create_app(settings: Settings | None = None, desktop=None, provider=None) -> FastAPI:
    settings = settings or Settings.load()

    @asynccontextmanager
    async def lifespan(app):
        nonlocal desktop, provider
        provider = provider or OpenRouter(settings)
        if desktop is None:
            if settings.backend == "browser":
                desktop = BrowserDesktop(settings.data_dir)
            elif settings.backend == "native":
                desktop = NativeDesktop()
            elif settings.backend == "remote":
                desktop = RemoteDesktop(settings.worker_url, settings.worker_token)
            else:
                raise ValueError("ZENO_BACKEND must be browser, remote or native.")
        try:
            await desktop.start()
            app.state.engine = Engine(settings, desktop, provider)
            yield
        finally:
            if hasattr(app.state, "engine"):
                await app.state.engine.close()
            else:
                await provider.close()
                await desktop.close()

    app = FastAPI(title="Zeno", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver", "agent"])

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            token = request.headers.get("x-zeno-token", "")
            if not secrets.compare_digest(token, settings.access_token):
                return JSONResponse({"detail": "Connect using the private link shown in your terminal."}, 401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path == "/fixture":
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "frame-ancestors 'none'"
            )
        else:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
            )
        return response

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/fixture")
    async def fixture():
        return FileResponse(STATIC / "fixture.html")

    @app.get("/health")
    async def health():
        return {"status": "ready"}

    @app.get("/api/state")
    async def state():
        engine = app.state.engine
        browser = await desktop.info() if isinstance(desktop, BrowserDesktop) else None
        return {
            "name": "Zeno",
            "model": settings.model,
            "backend": settings.backend,
            "computer": desktop.name,
            "key_configured": bool(settings.api_key),
            "max_steps": settings.max_steps,
            "max_seconds": settings.max_seconds,
            "current": engine.current.public() if engine.current else None,
            "browser": browser,
            "chats": engine.chats(),
            "memory_enabled": engine.memory.enabled,
            "tasks": [
                {"id": j.id, "prompt": j.prompt, "status": j.status} for j in reversed(engine.jobs.values())
            ],
        }

    @app.get("/api/screen")
    async def screen():
        try:
            frame = await desktop.screenshot()
        except Exception:
            raise HTTPException(503, "Desktop screenshot unavailable.") from None
        return Response(frame.png, media_type="image/png")

    @app.post("/api/tasks", status_code=201)
    async def start_task(body: TaskRequest):
        if not settings.api_key:
            raise HTTPException(503, "Configure the OpenRouter key on the agent server first.")
        try:
            return (await app.state.engine.start(body)).public()
        except ValueError as error:
            raise HTTPException(409, str(error)) from None

    @app.post("/api/tasks/{task_id}/control")
    async def control(task_id: str, body: Control):
        engine = app.state.engine
        job = engine.jobs.get(task_id)
        if not job:
            raise HTTPException(404, "Task not found.")
        try:
            if body.command == "pause":
                engine.pause(job)
                # Return takeover control only after any already-admitted input finishes.
                async with engine.control_lock:
                    pass
            elif body.command == "resume":
                engine.resume(job)
            elif body.command == "stop":
                engine.stop(job)
            elif body.command == "answer":
                engine.decide(job, body.answer)
            else:
                raise ValueError("Unknown control command.")
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        return job.public()

    @app.post("/api/manual")
    async def manual(body: Action):
        try:
            await app.state.engine.manual(body)
        except (ValueError, DesktopError) as error:
            raise HTTPException(409, str(error)) from None
        return {"ok": True}

    @app.post("/api/reset-fixture")
    async def reset_fixture():
        engine = app.state.engine
        if engine.current and engine.current.status in ACTIVE:
            raise HTTPException(409, "Stop the active task first.")
        if not isinstance(desktop, BrowserDesktop):
            raise HTTPException(409, "Practice task is available in browser preview only.")
        await desktop.reset()
        return {"ok": True}

    @app.get("/api/tasks/{task_id}/files/{filename}")
    async def task_file(task_id: str, filename: str):
        engine = app.state.engine
        job = engine.jobs.get(task_id)
        if not job or not any(item["name"] == filename for item in job.artifacts):
            raise HTTPException(404, "File not found.")
        path = engine.artifact_dir(job) / filename
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404, "File not found.")
        return FileResponse(path, filename=filename, media_type="application/octet-stream")

    @app.get("/api/tasks/{task_id}")
    async def task_detail(task_id: str):
        job = app.state.engine.jobs.get(task_id)
        if not job:
            raise HTTPException(404, "Task not found.")
        return job.public()

    @app.get("/api/chats/{chat_id}")
    async def chat_detail(chat_id: str):
        jobs = app.state.engine.chat_jobs(chat_id)
        if not jobs:
            raise HTTPException(404, "Conversation not found.")
        return {"id": chat_id, "title": jobs[0].prompt[:100], "turns": [job.public() for job in jobs]}

    @app.get("/api/memory")
    async def memory():
        return app.state.engine.memory.public()

    @app.put("/api/memory")
    async def memory_put(body: Preference):
        store = app.state.engine.memory
        try:
            return store.put(body)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @app.patch("/api/memory")
    async def memory_toggle(body: MemoryToggle):
        store = app.state.engine.memory
        store.toggle(body.enabled)
        return store.public()

    @app.delete("/api/memory/{key}")
    async def memory_remove(key: str):
        store = app.state.engine.memory
        try:
            store.remove(key)
        except KeyError:
            raise HTTPException(404, "Preference not found.") from None
        return store.public()

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
