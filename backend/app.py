"""FastAPI application: API routers, websockets and the built frontend on one port."""
from __future__ import annotations

import hmac
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import security
from .acconf import ConfigError
from .paths import FRONTEND_DIST
from .routers import auth, backups, build, client_data as client_data_router, config_values, configs, console, quick_settings, sql_import as sql_import_router, database, database_setup, fs, logs, modules as modules_router, players, server, settings, shortcuts, source_setup
from .services import audit
from .services import build as build_service, client_data, clone, modules, mysql_setup, sql_import
from .services.jobs import JobSlot
from .services.backup import BackupStore, remove_stale_option_files
from .services.db import DbError
from .services.server_manager import ServerManager, ServiceError
from .settings import Settings


def _start_blocked(app: FastAPI, key: str) -> str | None:
    """A server must not start while a job replaces what it uses: a deploy (exes, DLLs, configs),
    a restore (databases, configs, binaries), Database setup (its MySQL is a temporary one) or a client data job
    (worldserver's maps and DBC files).
    The jobs themselves only check at their start that the servers are stopped."""
    if key == "mysql":
        return None
    build = app.state.build_slot.running()
    if build and build.get("step") == "deploy":
        return "A deploy is replacing the server files. Start the servers after it has finished."
    backup = app.state.backup_slot.running()
    if backup and backup["type"] == "restore":
        return "A restore is running. Start the servers after it has finished."
    if app.state.dbsetup_slot.busy():
        return "Database setup is running. Start the servers after it has finished."
    if key == "world" and app.state.data_slot.busy():
        return "A client data job is replacing worldserver's data. Start it after the job has finished."
    return None


def _stop_blocked(app: FastAPI, key: str) -> str | None:
    """MySQL must not stop while a job works with the databases: an import would end half done."""
    if key != "mysql":
        return None
    backup = app.state.backup_slot.running()
    if backup and backup["include"].get("databases"):
        return f"A {backup['type']} is running. Stop MySQL after it has finished."
    if app.state.sqlimport_slot.busy():
        return "An SQL import is running. Stop MySQL after it has finished."
    if app.state.dbsetup_slot.busy():
        return "Database setup is running. Stop MySQL after it has finished."
    return None


def create_app(initial_settings: Settings, control_token: str) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.manager.start_monitor()
        yield
        # Panel is exiting: cancel the jobs that can start over, let the others finish (cancelling a restore or
        # an SQL import leaves a half filled database), then stop the servers the panel started, in safe order.
        await app.state.build_slot.shutdown()
        await app.state.data_slot.shutdown()
        await app.state.modules_slot.shutdown()
        await app.state.dbsetup_slot.shutdown(timeout=330)   # its MySQL may need 5 minutes to stop cleanly
        await app.state.source_slot.shutdown()
        await app.state.backup_slot.drain()
        await app.state.sqlimport_slot.drain()
        await app.state.manager.shutdown()

    security.ensure_default_account()   # fresh install: admin / admin
    app = FastAPI(title="AzerothPanel", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = initial_settings
    app.state.manager = ServerManager(lambda: app.state.settings)
    app.state.backup_store = BackupStore()
    remove_stale_option_files()             # nothing can be running yet, so any left over is stale
    # Remote listener state: set by __main__ when it starts the HTTPS listener.
    app.state.remote_active = None
    app.state.remote_at_start = (initial_settings.remote_enabled, initial_settings.remote_port,
                                 initial_settings.tls_cert, initial_settings.tls_key)
    app.state.backup_slot = JobSlot(app.state.backup_store)
    app.state.build_slot = JobSlot(build_service.new_store())
    app.state.data_slot = JobSlot(client_data.new_store())
    app.state.modules_slot = JobSlot(modules.new_store())
    app.state.dbsetup_slot = JobSlot(mysql_setup.new_store())
    app.state.source_slot = JobSlot(clone.new_store())
    app.state.sqlimport_slot = JobSlot(sql_import.new_store())
    app.state.request_exit = lambda: None   # replaced by __main__ once uvicorn is created
    app.state.manager.start_guard = lambda key: _start_blocked(app, key)
    app.state.manager.stop_guard = lambda key: _stop_blocked(app, key)

    @app.exception_handler(ServiceError)
    async def service_error(_: Request, exc: ServiceError):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(ConfigError)
    async def config_error(_: Request, exc: ConfigError):
        return JSONResponse(status_code=409, content={"detail": f"{exc} Correct it on Config Files -> Editor."})

    @app.exception_handler(DbError)
    async def db_error(_: Request, exc: DbError):
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.get("/api/health")
    def health():
        return {"ok": True, "app": "azerothpanel"}

    @app.post("/api/control/shutdown", status_code=202)
    def control_shutdown(x_control_token: str = Header(default="")):
        """Used by `python -m backend stop` (stop.bat); authenticated by a token file only
        readable by the local user."""
        if not hmac.compare_digest(x_control_token, control_token):
            raise HTTPException(status_code=403, detail="Bad control token.")
        audit.write("panel.shutdown", "via stop.bat", who="local", ip="127.0.0.1")
        app.state.request_exit()
        return {"ok": True}

    for module in (auth, server, console, players, logs, database, backups, build, client_data_router, modules_router, database_setup, source_setup, fs, config_values, quick_settings, sql_import_router, configs, settings, shortcuts):
        app.include_router(module.router)

    if FRONTEND_DIST.is_dir():
        app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
    else:
        @app.get("/")
        def no_frontend():
            return JSONResponse(status_code=503, content={"detail": "Frontend not built. Run install.bat."})

    return app
