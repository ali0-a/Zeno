from __future__ import annotations

import asyncio
import secrets
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import Settings
from .connections import ENVIRONMENT, ConnectionInput, ConnectionStore, SavedConnections
from .desktop import BrowserDesktop, DesktopError, NativeDesktop, RemoteDesktop, preview_with_cursor
from .engine import ACTIVE, Engine
from .mac_background import MacBackgroundDesktop
from .provider import ChatCompletions
from .schemas import Action, Preference, TaskRequest
from .windows_background import WindowsBackgroundDesktop

STATIC = Path(__file__).parent / "static"


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str
    answer: str = Field(default="", max_length=4000)


class MemoryToggle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class DesktopTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    backend: Literal["browser", "native", "remote", "mac_background", "windows_background"]


def create_app(settings: Settings | None = None, desktop=None, provider=None) -> FastAPI:
    settings = settings or Settings.load()
    desktop_cache = {}
    connections = ConnectionStore(settings)
    connection_lock = asyncio.Lock()

    async def activate_backend(backend: str):
        nonlocal desktop
        if not settings.allow_native:
            raise DesktopError("Personal computer control is not enabled on this server.")
        if settings.backend == backend:
            return desktop
        candidate = desktop_cache.get(backend)
        if candidate is None:
            if backend == "browser":
                candidate = BrowserDesktop(settings.data_dir)
            elif backend == "native":
                candidate = NativeDesktop()
            elif backend == "mac_background":
                candidate = MacBackgroundDesktop()
            elif backend == "windows_background":
                candidate = WindowsBackgroundDesktop()
            else:
                candidate = RemoteDesktop(settings.worker_url, settings.worker_token)
        try:
            if backend in {"native", "mac_background"} and sys.platform == "darwin":
                permissions = await asyncio.to_thread(NativeDesktop.mac_permissions, True)
                if not all(permissions.values()):
                    raise DesktopError(
                        "Enable Mac app control (Accessibility or System & App Protection Override) "
                        "and Screen & System Audio Recording for Zeno "
                        "in macOS System Settings → Privacy & Security."
                    )
            if isinstance(candidate, (MacBackgroundDesktop, WindowsBackgroundDesktop)):
                candidate.reset_target()
            if backend not in desktop_cache:
                await candidate.start()
                desktop_cache[backend] = candidate
            else:
                await candidate.screenshot()
        except Exception:
            if backend not in desktop_cache:
                await candidate.close()
            raise
        desktop = candidate
        settings.backend = backend
        return candidate

    @asynccontextmanager
    async def lifespan(app):
        nonlocal desktop, provider
        cleanup = None
        app.state.dedicated_unavailable = False
        provider = provider or ChatCompletions(settings, connection=connections.current)
        if desktop is None:
            if settings.prefer_dedicated and settings.backend == "browser":
                settings.backend = "remote"
            if settings.backend == "browser":
                desktop = BrowserDesktop(settings.data_dir)
            elif settings.backend == "native":
                desktop = NativeDesktop()
            elif settings.backend == "mac_background":
                desktop = MacBackgroundDesktop()
            elif settings.backend == "windows_background":
                desktop = WindowsBackgroundDesktop()
            elif settings.backend == "remote":
                desktop = RemoteDesktop(settings.worker_url, settings.worker_token)
            else:
                raise ValueError("Unknown Zeno backend.")
        try:
            try:
                await desktop.start()
            except DesktopError:
                if not (settings.prefer_dedicated and settings.allow_native and settings.backend == "remote"):
                    raise
                await desktop.close()
                settings.backend = "browser"
                desktop = BrowserDesktop(settings.data_dir)
                await desktop.start()
                app.state.dedicated_unavailable = True
            desktop_cache[settings.backend] = desktop
            app.state.engine = Engine(settings, desktop, provider, desktop_selector=activate_backend)

            async def clean_trash():
                while True:
                    await asyncio.sleep(60)
                    try:
                        app.state.engine.purge_deleted()
                    except OSError:
                        # Retain the deletion record and retry on the next pass.
                        continue

            cleanup = asyncio.create_task(clean_trash())
            yield
        finally:
            if cleanup:
                cleanup.cancel()
                await asyncio.gather(cleanup, return_exceptions=True)
            if hasattr(app.state, "engine"):
                await app.state.engine.close()
                for other in desktop_cache.values():
                    if other is not app.state.engine.desktop:
                        await other.close()
            else:
                await provider.close()
                await desktop.close()

    app = FastAPI(title="Zeno", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    allowed_hosts = ["localhost", "127.0.0.1", "testserver", "agent"]
    if settings.dashboard_host:
        allowed_hosts.append(settings.dashboard_host)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            token = request.headers.get("x-zeno-token", "")
            if not secrets.compare_digest(token.encode(), settings.access_token.encode()):
                return JSONResponse(
                    {"detail": "Connect using the private link shown in your terminal."},
                    status_code=401,
                    headers={"Cache-Control": "no-store"},
                )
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

    @app.get("/manifest.webmanifest")
    async def manifest():
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/service-worker.js")
    async def service_worker():
        return FileResponse(STATIC / "service-worker.js", media_type="text/javascript")

    @app.get("/fixture")
    async def fixture():
        return FileResponse(STATIC / "fixture.html")

    @app.get("/health")
    async def health():
        return {"status": "ready"}

    @app.get("/api/state")
    async def state():
        engine = app.state.engine
        try:
            engine.purge_deleted()
        except OSError:
            pass
        browser = await desktop.info() if isinstance(desktop, BrowserDesktop) else None
        return {
            "name": "Zeno",
            "model": connections.current.model,
            "model_connection": connections.current.public()["name"],
            "backend": settings.backend,
            "default_backend": engine.default_backend,
            "dedicated_unavailable": app.state.dedicated_unavailable,
            "allow_native": settings.allow_native,
            "platform": sys.platform,
            "computer": desktop.name,
            "key_configured": connections.current.public()["key_configured"],
            "max_steps": settings.max_steps,
            "max_seconds": settings.max_seconds,
            "current": engine.current.public() if engine.current else None,
            "browser": browser,
            "chats": engine.chats(),
            "deleted_chats": engine.deleted_chats(),
            "memory_enabled": engine.memory.enabled,
            "tasks": [
                {"id": j.id, "prompt": j.prompt, "status": j.status} for j in reversed(engine.visible_jobs())
            ],
        }

    @app.get("/api/screen")
    async def screen():
        try:
            frame = await desktop.screenshot()
        except Exception:
            raise HTTPException(503, "Desktop screenshot unavailable.") from None
        if desktop.background or isinstance(desktop, (BrowserDesktop, RemoteDesktop)):
            return Response(preview_with_cursor(frame, desktop.cursor), media_type="image/png")
        return Response(frame.png, media_type="image/png")

    @app.post("/api/desktop")
    async def switch_desktop(body: DesktopTarget):
        nonlocal desktop
        if not settings.allow_native:
            raise HTTPException(403, "This dashboard was not launched with personal desktop control enabled.")
        engine = app.state.engine
        async with engine.start_lock, engine.control_lock:
            if engine.runner and not engine.runner.done():
                raise HTTPException(409, "Stop the active task before switching computers.")
            try:
                engine.desktop = await activate_backend(body.backend)
            except DesktopError as error:
                raise HTTPException(409, str(error)) from None
            except Exception:
                raise HTTPException(503, "Could not connect to the selected desktop.") from None
            return {"backend": settings.backend, "computer": desktop.name}

    @app.get("/api/connections")
    async def list_connections():
        return connections.public()

    async def save_connection_change(saved: SavedConnections):
        engine = app.state.engine
        current = connections.current
        next_connection = next(
            (item for item in saved.connections if item.id == saved.active), connections.environment
        )
        replacing = next_connection != current
        if replacing and engine.runner and not engine.runner.done():
            raise HTTPException(409, "Wait for the current task to end before changing its model connection.")
        next_provider = ChatCompletions(settings, connection=next_connection) if replacing else None
        try:
            await asyncio.to_thread(connections.commit, saved)
        except OSError:
            if next_provider:
                await next_provider.close()
            raise HTTPException(503, "Zeno could not save API connections to its data folder.") from None
        if next_provider:
            previous = engine.provider
            engine.provider = next_provider
            await previous.close()
        return connections.public()

    @app.post("/api/connections", status_code=201)
    @app.put("/api/connections/{connection_id}")
    async def upsert_connection(request: Request, connection_id: str | None = None):
        # FastAPI's default validation response can reflect raw request inputs.
        try:
            body = ConnectionInput.model_validate(await request.json())
        except ValueError:
            raise HTTPException(422, "Check the provider, model ID, API base URL, and key format.") from None
        async with connection_lock:
            existing = connections.get(connection_id) if connection_id else None
            if connection_id == ENVIRONMENT:
                raise HTTPException(400, "Change this connection in Zeno’s environment settings.")
            if connection_id and not existing:
                raise HTTPException(404, "API connection not found.")
            if not existing and len(connections.saved.connections) >= 24:
                raise HTTPException(409, "Remove an unused connection before adding another.")
            try:
                connection = connections.prepare(body, existing)
            except ValueError as error:
                raise HTTPException(422, str(error)) from None
            items = [
                connection if item.id == connection.id else item for item in connections.saved.connections
            ]
            if not existing:
                items.append(connection)
            active_id = connections.saved.active
            if not connections.current.api_key.get_secret_value():
                active_id = connection.id
            return await save_connection_change(SavedConnections(active=active_id, connections=items))

    @app.post("/api/connections/{connection_id}/activate")
    async def activate_connection(connection_id: str):
        async with connection_lock:
            connection = connections.get(connection_id)
            if not connection:
                raise HTTPException(404, "API connection not found.")
            if not connection.api_key.get_secret_value():
                raise HTTPException(422, "This connection does not have an API key.")
            return await save_connection_change(
                connections.saved.model_copy(update={"active": connection_id})
            )

    @app.delete("/api/connections/{connection_id}")
    async def delete_connection(connection_id: str):
        async with connection_lock:
            if connection_id == ENVIRONMENT:
                raise HTTPException(400, "Change this connection in Zeno’s environment settings.")
            if not connections.get(connection_id):
                raise HTTPException(404, "API connection not found.")
            items = [item for item in connections.saved.connections if item.id != connection_id]
            active_id = ENVIRONMENT if connections.saved.active == connection_id else connections.saved.active
            return await save_connection_change(SavedConnections(active=active_id, connections=items))

    @app.post("/api/tasks", status_code=201)
    async def start_task(body: TaskRequest):
        async with connection_lock:
            if not connections.current.api_key.get_secret_value():
                raise HTTPException(503, "Add an API key from the dashboard’s API Keys panel.")
            try:
                return (await app.state.engine.start(body)).public()
            except ValueError as error:
                raise HTTPException(409, str(error)) from None

    @app.post("/api/tasks/{task_id}/control")
    async def control(task_id: str, body: Control):
        engine = app.state.engine
        job = engine.jobs.get(task_id)
        if not job or job.chat_id in engine.trash.entries:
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
            elif body.command == "autonomous":
                engine.enable_autonomy(job)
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
        async with engine.start_lock, engine.control_lock:
            if engine.current and engine.current.status in ACTIVE:
                raise HTTPException(409, "Stop the active task first.")
            if engine.default_backend != "browser":
                raise HTTPException(
                    409, "The practice form is available when browser preview is the default."
                )
            if engine.auto_route and settings.backend != "browser":
                engine.desktop = await activate_backend("browser")
            if not isinstance(desktop, BrowserDesktop):
                raise HTTPException(409, "Practice task is available in browser preview only.")
            await desktop.reset()
        return {"ok": True}

    @app.get("/api/tasks/{task_id}/files/{filename}")
    async def task_file(task_id: str, filename: str):
        engine = app.state.engine
        job = engine.jobs.get(task_id)
        if (
            not job
            or job.chat_id in engine.trash.entries
            or not any(item["name"] == filename for item in job.artifacts)
        ):
            raise HTTPException(404, "File not found.")
        path = engine.artifact_dir(job) / filename
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404, "File not found.")
        return FileResponse(path, filename=filename, media_type="application/octet-stream")

    @app.get("/api/tasks/{task_id}/attachments/{attachment_id}")
    async def attachment(task_id: str, attachment_id: str, preview: bool = False):
        engine = app.state.engine
        job = engine.jobs.get(task_id)
        if not job or job.chat_id in engine.trash.entries:
            raise HTTPException(404, "Attachment not found.")
        metadata = next((item for item in job.attachments if item["id"] == attachment_id), None)
        if not metadata:
            raise HTTPException(404, "Attachment not found.")
        if preview and metadata["kind"] != "image":
            raise HTTPException(404, "Image preview not found.")
        path = engine.attachment_dir(job) / (attachment_id + (".context" if preview else ".original"))
        if not path.is_file() or path.is_symlink():
            raise HTTPException(404, "Attachment not found.")
        if preview:
            return FileResponse(path, media_type="image/jpeg")
        return FileResponse(path, filename=metadata["name"], media_type="application/octet-stream")

    @app.get("/api/tasks/{task_id}")
    async def task_detail(task_id: str):
        engine = app.state.engine
        job = engine.jobs.get(task_id)
        if not job or job.chat_id in engine.trash.entries:
            raise HTTPException(404, "Task not found.")
        return job.public()

    @app.get("/api/chats/{chat_id}")
    async def chat_detail(chat_id: str):
        jobs = app.state.engine.chat_jobs(chat_id)
        if not jobs:
            raise HTTPException(404, "Conversation not found.")
        return {"id": chat_id, "title": jobs[0].prompt[:100], "turns": [job.public() for job in jobs]}

    @app.delete("/api/chats/{chat_id}")
    async def delete_chat(chat_id: str):
        engine = app.state.engine
        async with engine.start_lock:
            try:
                engine.delete_chat(chat_id)
            except KeyError:
                raise HTTPException(404, "Conversation not found.") from None
            except ValueError as error:
                raise HTTPException(409, str(error)) from None
        return {"deleted": True}

    @app.post("/api/chats/{chat_id}/restore")
    async def restore_chat(chat_id: str):
        try:
            app.state.engine.restore_chat(chat_id)
        except KeyError:
            raise HTTPException(404, "Deleted conversation not found.") from None
        return {"restored": True}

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
