"""Credential-free desktop worker. Only its separate control token enters this process."""

from __future__ import annotations

import argparse
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .desktop import NativeDesktop
from .schemas import Action


def create_worker(token: str, desktop=None):
    if len(token) < 24:
        raise ValueError("Worker token must be at least 24 characters.")
    desktop = desktop or NativeDesktop()

    @asynccontextmanager
    async def lifespan(app):
        await desktop.start()
        try:
            yield
        finally:
            await desktop.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def auth(request: Request, call_next):
        if not secrets.compare_digest(request.headers.get("authorization", ""), "Bearer " + token):
            return JSONResponse({"detail": "Unauthorized"}, 401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/screen")
    async def screen():
        frame = await desktop.screenshot()
        headers = {}
        if desktop.cursor is not None:
            headers["X-Zeno-Cursor-X"], headers["X-Zeno-Cursor-Y"] = map(str, desktop.cursor)
        return Response(frame.png, media_type="image/png", headers=headers)

    @app.post("/action")
    async def action(body: Action):
        try:
            await desktop.execute(body)
        except ValueError:
            raise HTTPException(422, "Unsupported action or screenshot coordinates.") from None
        return {"acknowledged": True}

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--container", action="store_true")
    args = parser.parse_args()
    token = os.environ.get("ZENO_WORKER_TOKEN", "")
    path = os.environ.get("ZENO_WORKER_TOKEN_FILE")
    if path:
        token = Path(path).read_text().strip()
    uvicorn.run(
        create_worker(token), host="0.0.0.0" if args.container else "127.0.0.1", port=8001, access_log=False
    )


if __name__ == "__main__":
    main()
