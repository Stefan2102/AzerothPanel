r"""Database -> Import SQL: run one or more .sql files against one database with MySQL's own client (mysql.exe).

mysql.exe handles everything AzerothCore's SQL files use (DELIMITER blocks, many statements, large dumps).
The panel feeds each file to its stdin in chunks, which gives the progress and lets Cancel stop it; the login
goes in a temporary option file, never on the command line. Running each file in its own mysql.exe process
keeps session state (DELIMITER, variables) isolated and preserves accurate per-file line numbers on errors.
Optionally the target database is dumped once first (mysqldump) to backups\before-import-<db>-<time>.sql,
which can be imported the same way to undo.
"""
from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from ..acconf import DbInfo
from ..paths import BACKUP_DIR, DATA_DIR
from .backup import dump_command, find_mysql_tool, option_file
from .jobs import JobError, JobStore, LogFn, ProcessRunner, decode_line

CHUNK = 1024 * 1024
MAX_SIZE = 4 * 1024 ** 3          # 4 GB; larger files are better imported by hand
MAX_FILES = 500
SHOWN_ERRORS = 5                  # skipped errors kept on the job for the result message (all are in the log)


def new_store() -> JobStore:
    return JobStore(DATA_DIR / "sql-import.json", max_jobs=100, max_log_lines=3000, log_dir=DATA_DIR / "sql-import-logs")


def check_file(path: str) -> Path:
    raw = path.strip().strip('"')
    file = Path(raw)
    if not raw or not file.is_absolute() or not file.is_file():
        raise JobError(f"File not found: {raw}" if raw else "Choose an existing .sql file.")
    if file.suffix.lower() != ".sql":
        raise JobError(f"Only .sql files can be imported ({file.name}).")
    if file.stat().st_size > MAX_SIZE:
        raise JobError(f"{file.name} is larger than 4 GB; import it with mysql.exe directly.")
    return file


def check_files(paths: list[str]) -> list[Path]:
    if not paths:
        raise JobError("Choose at least one .sql file.")
    if len(paths) > MAX_FILES:
        raise JobError(f"Too many files selected (maximum {MAX_FILES} at once).")
    out: list[Path] = []
    seen: set[str] = set()
    for raw in paths:
        file = check_file(raw)
        key = os.path.normcase(str(file.resolve()))
        if key not in seen:
            seen.add(key)
            out.append(file)
    return out


class ImportJob:
    def __init__(self, info: DbInfo, mysql_dir: Path | None, files: list[Path] | Path, force: bool, backup: bool,
                 log: LogFn, progress: Callable[[dict], None]) -> None:
        self.info = info
        self.mysql_dir = mysql_dir
        self.files = [files] if isinstance(files, Path) else list(files)
        self.force = force
        self.backup = backup
        self.log, self._progress = log, progress
        self.runner = ProcessRunner()           # mysqldump, then mysql.exe; cancel kills the running one

    def cancel(self) -> None:
        self.runner.cancel()

    def _tool(self, name: str) -> Path:
        exe = find_mysql_tool(self.mysql_dir, name)
        if exe is None:
            raise JobError(f"{name}.exe not found (choose the MySQL folder on Setup -> Requirements).")
        return exe

    def _dump(self) -> Path:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        target = BACKUP_DIR / f"before-import-{self.info.database}-{time.strftime('%Y%m%d-%H%M%S')}.sql"
        self._progress({"step": "backup", "progress": 0, "detail": f"Backing up {self.info.database}…"})
        self.log(f"[step] Backing up {self.info.database} to {target}")
        opt = option_file(self.info, DATA_DIR)
        try:
            exe, *args = dump_command(self._tool("mysqldump"), self.info.database)
            with target.open("wb") as out:
                proc = self.runner.start([exe, f"--defaults-extra-file={opt}", *args], stdout=out, stderr=subprocess.PIPE)
                _, err = proc.communicate()
            self.runner.check()
            if proc.returncode != 0:
                raise JobError(f"The backup failed, nothing was imported: {err.decode(errors='replace').strip()}")
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        finally:
            opt.unlink(missing_ok=True)
        self.log(f"  ✓ {target.stat().st_size // 1024} KB. To undo the import, import this file the same way.")
        return target

    def _import_one(self, file: Path, index: int, total_files: int, done_before: int, total_bytes: int,
                    opt: Path, mysql_exe: Path) -> list[str]:
        """Feed one file to mysql.exe; returns the SQL errors it reported (skipped with --force)."""
        size = file.stat().st_size
        prefix = f"[{index}/{total_files}] " if total_files > 1 else ""
        self.log(f"[step] Importing {prefix}{file.name} ({size // 1024} KB) into {self.info.database}"
                 + (" (continuing after errors)" if self.force else ""))

        def report(done_in_file: int) -> None:
            done_total = done_before + done_in_file
            pct = min(99, int(done_total * 100 / total_bytes))
            detail = (f"{prefix}{file.name} — {done_total / CHUNK:.1f} / {total_bytes / CHUNK:.1f} MB"
                      if total_files > 1 else f"{done_in_file / CHUNK:.1f} / {max(size, 1) / CHUNK:.1f} MB")
            self._progress({"step": "import", "progress": pct, "detail": detail})

        report(0)
        errors: list[str] = []
        proc = self.runner.start([str(mysql_exe), f"--defaults-extra-file={opt}", "--default-character-set=utf8mb4",
                                  *(["--force"] if self.force else []), self.info.database],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        def read() -> None:                       # MySQL's messages (errors carry "at line N")
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = decode_line(raw)
                if line.startswith("ERROR"):
                    errors.append(f"{file.name}: {line}" if total_files > 1 else line)
                self.log(f"  {line}")

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        done, last = 0, time.monotonic()
        assert proc.stdin is not None
        try:
            with file.open("rb") as f:
                while chunk := f.read(CHUNK):
                    self.runner.check()
                    proc.stdin.write(chunk)
                    done += len(chunk)
                    if time.monotonic() - last > 0.5:
                        last = time.monotonic()
                        report(done)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass                                  # mysql.exe stopped (first error, or cancelled)
        code = proc.wait()
        reader.join(10)
        self.runner.check()
        if code != 0 and not self.force:
            err = errors[-1] if errors else f"exit code {code}"
            if total_files > 1:
                earlier = (f"{index - 1} earlier file(s) and everything before the error were already imported."
                           if index > 1 else "Everything before it was already imported.")
                raise JobError(f"MySQL stopped on {file.name} ({index}/{total_files}): {err}. {earlier}")
            raise JobError(f"MySQL stopped at the first error: {err}. Everything before it was already imported.")
        return errors

    def _import(self) -> list[str]:
        """Run all queued SQL files in order against the target database."""
        mysql_exe = self._tool("mysql")
        sizes = [f.stat().st_size for f in self.files]
        total_bytes = sum(sizes) or 1
        all_errors: list[str] = []
        done_before = 0
        opt = option_file(self.info, DATA_DIR)
        try:
            for idx, (file, size) in enumerate(zip(self.files, sizes), start=1):
                self.runner.check()
                all_errors.extend(self._import_one(file, idx, len(self.files), done_before, total_bytes, opt, mysql_exe))
                done_before += size
        finally:
            opt.unlink(missing_ok=True)
        return all_errors

    def run_sync(self) -> dict:
        started = time.monotonic()
        backup = self._dump() if self.backup else None
        errors = self._import()
        self._progress({"step": "done", "progress": 100, "detail": None})
        target = self.files[0].name if len(self.files) == 1 else f"{len(self.files)} files"
        self.log(f"[done] Imported {target} into {self.info.database}"
                 + (f" with {len(errors)} error(s) skipped (see above)." if errors else "."))
        return {
            "errors": len(errors),
            "first_errors": errors[:SHOWN_ERRORS],
            "backup_file": backup.name if backup else None,
            "files_imported": len(self.files),
            "duration": round(time.monotonic() - started),
        }
