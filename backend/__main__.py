"""Entry point.

  python -m backend start   start the panel in the background (if needed) and open the browser
  python -m backend stop    safely stop the servers the panel started, then the panel
  python -m backend run     run the panel in the foreground (used by `start`)
  python -m backend running exit code 3 while the panel runs (used by install.bat and clean.bat)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

import psutil

from .paths import ROOT_DIR, PANEL_LOG_FILE, PANEL_PID_FILE, ensure_dirs
from .security import new_control_token, read_control_token
from .settings import load_settings


def _url(path: str = "") -> str:
    s = load_settings()
    return f"http://{s.host}:{s.port}{path}"


def _healthy() -> bool:
    try:
        with urllib.request.urlopen(_url("/api/health"), timeout=1) as r:
            return json.load(r).get("app") == "azerothpanel"
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _panel_process() -> psutil.Process | None:
    """The panel's process from the PID file, also while it is still stopping its servers and no longer answers.
    After a crash the file stays, and Windows may give its number to another program."""
    try:
        proc = psutil.Process(int(PANEL_PID_FILE.read_text()))
        if proc.cmdline()[1:] == ["-m", "backend", "run"] and Path(proc.cwd()) == ROOT_DIR:
            return proc
    except (OSError, ValueError, psutil.Error):
        pass
    return None


def run() -> int:
    import asyncio

    import uvicorn

    from . import security
    from .app import create_app
    from .services import audit, tls
    from .services.conpty import enable_ctrl_c_for_children

    enable_ctrl_c_for_children()
    ensure_dirs()
    settings = load_settings()
    app = create_app(settings, new_control_token())
    common = {"log_level": "warning", "timeout_graceful_shutdown": 5, "ws_ping_interval": 20}

    # Local listener (plain HTTP, this PC only). It owns the app lifespan:
    # monitor start, and the safe stop of all servers on exit.
    servers = [uvicorn.Server(uvicorn.Config(app, host=settings.host, port=settings.port, **common))]
    print(f"AzerothPanel listening on http://{settings.host}:{settings.port}", flush=True)

    # Remote listener (HTTPS on all interfaces), only when switched on in Settings.
    app.state.remote_active = None
    if settings.remote_enabled and security.default_password_in_use():
        # The account was reset (data\auth.json deleted): anyone in the network could sign in as admin / admin.
        msg = "remote access not started: the panel still has the default password. Change it, then restart the panel"
        print(msg, flush=True)
        audit.write("remote.error", msg, "ERROR", "panel")
    elif settings.remote_enabled:
        try:
            cert, key = tls.paths(settings)
            tls.validate(cert, key)
            servers.append(uvicorn.Server(uvicorn.Config(
                app, host="0.0.0.0", port=settings.remote_port, lifespan="off",
                ssl_certfile=str(cert), ssl_keyfile=str(key), **common)))
            app.state.remote_active = settings.remote_port
            print(f"Remote access on https://0.0.0.0:{settings.remote_port}", flush=True)
        except tls.TlsError as exc:
            print(f"Remote access NOT started: {exc}", flush=True)
            audit.write("remote.error", f"remote access not started: {exc}", "ERROR", "panel")

    def request_exit() -> None:
        for s in servers:
            s.should_exit = True

    async def serve_remote(server: uvicorn.Server) -> None:
        # uvicorn exits via SystemExit when it can't bind; that must not stop the local panel.
        try:
            await server.serve()
        except SystemExit:
            app.state.remote_active = None
            msg = f"remote access stopped: port {settings.remote_port} could not be opened (in use?)"
            print(msg, flush=True)
            audit.write("remote.error", msg, "ERROR", "panel")

    async def serve() -> None:
        remote = asyncio.create_task(serve_remote(servers[1])) if len(servers) > 1 else None
        await servers[0].serve()            # the local listener decides the panel's lifetime
        request_exit()
        if remote:
            await remote

    app.state.request_exit = request_exit
    PANEL_PID_FILE.write_text(str(os.getpid()))
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass                                # Ctrl+C in a foreground run; servers were stopped already
    finally:
        if PANEL_PID_FILE.is_file() and PANEL_PID_FILE.read_text() == str(os.getpid()):
            PANEL_PID_FILE.unlink()
    print("AzerothPanel stopped.", flush=True)
    return 0


def _wait_while_silent(proc: psutil.Process, message: str) -> None:
    """Wait until this panel answers (it was starting) or has ended (it was stopping)."""
    said = False
    while proc.is_running() and not _healthy():
        if not said:
            print(message, flush=True)
            said = True
        time.sleep(0.5)


def start() -> int:
    if not _healthy() and (old := _panel_process()):
        _wait_while_silent(old, "The panel is still stopping its servers. It starts again after that...")
    if not _healthy():
        ensure_dirs()
        log = PANEL_LOG_FILE.open("ab")
        log.write(f"\n==== panel start {time.strftime('%Y-%m-%d %H:%M:%S')} ====\n".encode())
        log.flush()
        proc = subprocess.Popen(
            [sys.executable, "-m", "backend", "run"], cwd=ROOT_DIR,
            stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            # No CREATE_NEW_PROCESS_GROUP: it disables Ctrl-C for the panel and, by
            # inheritance, for every server it starts (their safe stop relies on Ctrl-C).
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        for _ in range(100):
            if _healthy():
                break
            if proc.poll() is not None:
                print(f"The panel failed to start. See {PANEL_LOG_FILE}", file=sys.stderr)
                return 1
            time.sleep(0.2)
        else:
            print(f"The panel did not answer within 20 s. See {PANEL_LOG_FILE}", file=sys.stderr)
            return 1
    print(f"AzerothPanel is running at {_url()}")
    webbrowser.open(_url())
    return 0


def stop() -> int:
    proc = _panel_process()
    if not _healthy():
        if proc is None:
            print("The panel is not running.")
            return 0
        _wait_while_silent(proc, "The panel is already stopping its servers. Waiting until it has finished...")
        if not proc.is_running():
            print("Panel stopped.")
            return 0
    token = read_control_token() or ""
    req = urllib.request.Request(_url("/api/control/shutdown"), method="POST", headers={"X-Control-Token": token})
    try:
        urllib.request.urlopen(req, timeout=5).close()
    except urllib.error.URLError as exc:
        print(f"Could not ask the panel to stop: {exc}", file=sys.stderr)
        return 1
    print("Stopping servers safely (worldserver -> authserver -> MySQL), then the panel...")
    print(f"A running backup, restore or SQL import finishes first. {PANEL_LOG_FILE} shows what the panel waits for.", flush=True)
    # The HTTP port closes first; the process exits only after every server has shut down.
    if proc:
        proc.wait()
    print("Panel stopped.")
    return 0


def running() -> int:
    """For install.bat and clean.bat: exit code 3 while the panel's process exists."""
    return 3 if _panel_process() else 0


def main() -> int:
    command = sys.argv[1] if len(sys.argv) > 1 else "start"
    commands = {"run": run, "start": start, "stop": stop, "running": running}
    if command not in commands:
        print(__doc__)
        return 2
    return commands[command]()


if __name__ == "__main__":
    sys.exit(main())
