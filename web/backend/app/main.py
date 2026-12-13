from __future__ import annotations

import asyncio
import logging
import os
from contextlib import suppress
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import load_config
from .scheduler import run_scheduler
from .timeutil import iso_now
from .db import Database
from .events import EventHub
from .logging_config import configure_logging
from .routers import admin, auth, node, xboard

configure_logging()
logger = logging.getLogger("ssl_sync.app")


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    config = app.state.config
    logger.info(
        "service started db=%s log_dir=%s node_offline_after_seconds=%s",
        config.db_path,
        config.log_dir,
        config.node_heartbeat_interval_seconds * config.node_offline_missed_heartbeats,
    )
    if not os.getenv("FORWARDED_ALLOW_IPS", "").strip():
        logger.warning(
            "FORWARDED_ALLOW_IPS is unset. If a reverse proxy is in use, configure its trusted peer IPs "
            "so clients behind it have separate login rate limits."
        )
    scheduler = asyncio.create_task(run_scheduler(app))
    try:
        yield
    finally:
        scheduler.cancel()
        with suppress(asyncio.CancelledError):
            await scheduler
        logger.info("service stopped")


def create_app() -> FastAPI:
    config = load_config()
    config.data_dir.mkdir(parents=True, exist_ok=True)
    config.log_dir.mkdir(parents=True, exist_ok=True)
    config.runtime_config_dir.mkdir(parents=True, exist_ok=True)
    config.runtime_tmp_dir.mkdir(parents=True, exist_ok=True)

    db = Database(config.db_path)
    db.init(config.admin_username, config.admin_password, config.default_acme_home)

    app = FastAPI(
        title="SSL Certificate Sync Master API",
        version="0.1.0",
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        lifespan=_lifespan,
    )
    app.state.config = config
    app.state.db = db
    app.state.event_hub = EventHub(db)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.allow_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def record_admin_operation(request: Request, call_next):
        # Never persist bodies, query strings, authentication headers or exception messages.
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path != "/api/admin/backup":
            return await call_next(request)
        code = 500
        try:
            response = await call_next(request)
            code = response.status_code
            return response
        finally:
            actor = getattr(request.state, "audit_actor", None)
            route = request.scope.get("route")
            if actor and route:
                params = request.path_params
                target = next((params[k] for k in ("domain_id", "channel_id", "node_id") if k in params), None)
                operation = route.path.removeprefix("/api/")
                if params.get("action") in {"issue", "renew", "sync"}:
                    operation = operation.replace("{action}", params["action"])
                try:
                    # Keep the event loop (and every SSE stream) responsive while SQLite waits on a writer.
                    await asyncio.to_thread(
                        db.execute,
                        """INSERT INTO admin_audit(actor,method,operation,target,status,created_at)
                           VALUES(?,?,?,?,?,?)""",
                        (actor, request.method, operation, target, code, iso_now()),
                    )
                except Exception:
                    logger.exception("Unable to persist admin audit entry")

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException):
        if isinstance(exc.detail, dict):
            return JSONResponse(status_code=exc.status_code, headers=exc.headers, content=exc.detail)
        return JSONResponse(status_code=exc.status_code, headers=exc.headers, content={"error": str(exc.detail)})

    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(node.router)
    app.include_router(node.bootstrap_router)
    app.include_router(xboard.router)

    _mount_frontend(app, config.frontend_dist)
    return app


def _mount_frontend(app: FastAPI, dist_dir: Path | None) -> None:
    if dist_dir is None or not dist_dir.exists():
        return
    dist_dir = dist_dir.resolve()
    assets = dist_dir / "assets"
    if assets.is_dir() and assets.resolve().is_relative_to(dist_dir):
        app.mount("/assets", StaticFiles(directory=assets), name="frontend-assets")

    index_html = (dist_dir / "index.html").resolve()
    if not index_html.is_relative_to(dist_dir) or not index_html.is_file():
        return

    @app.get("/")
    async def frontend_index():
        return FileResponse(index_html)

    @app.get("/{path:path}")
    async def frontend_spa(path: str):
        if path.startswith("api/"):
            return JSONResponse(status_code=404, content={"error": "Not found"})
        # Starlette has already URL-decoded path. Resolve both parent segments
        # and symlinks before checking the boundary, including absolute paths.
        try:
            candidate = (dist_dir / path).resolve()
        except (OSError, RuntimeError, ValueError):
            return JSONResponse(status_code=404, content={"error": "Not found"})
        if not candidate.is_relative_to(dist_dir):
            return JSONResponse(status_code=404, content={"error": "Not found"})
        if candidate.exists() and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(index_html)


app = create_app()
