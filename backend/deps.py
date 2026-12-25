"""Shared FastAPI dependencies."""
from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException, Request

from .acconf import ServerConfig, load_server_config
from .services.server_manager import ServerManager
from .settings import Settings


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_manager(request: Request) -> ServerManager:
    return request.app.state.manager


def refuse_during_database_job(request: Request) -> None:
    """For jobs that work with the databases: only one of them runs at a time."""
    state = request.app.state
    for slot, name in ((state.dbsetup_slot, "Database setup"), (state.sqlimport_slot, "An SQL import"),
                       (state.backup_slot, "A backup or restore")):
        if slot.busy():
            raise HTTPException(status_code=409, detail=f"{name} is running. Start this after it has finished.")
    if state.manager.services["mysql"].state == "stopping":
        raise HTTPException(status_code=409, detail="MySQL is stopping. Start MySQL first.")


def refuse_during_deploy(request: Request) -> None:
    """For jobs that read or write the server files. A build that is still compiling doesn't touch them."""
    build = request.app.state.build_slot.running()
    if build and build.get("step") == "deploy":
        raise HTTPException(status_code=409, detail="A deploy is replacing the server files. Start this after it has finished.")


def get_server_dir(request: Request) -> Path:
    """The server folder, also when a config in it has a mistake (the editor must still open it)."""
    settings: Settings = request.app.state.settings
    if not settings.configured:
        raise HTTPException(status_code=409, detail="AzerothCore isn't set up yet: choose the AzerothCore folder and build and deploy it (Setup, Compilation).")
    return settings.server_path


def get_config(request: Request) -> ServerConfig:
    return load_server_config(get_server_dir(request))
