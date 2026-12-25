"""Small edits to AzerothCore .conf files: set the value of keys that are already in the file.

Only existing `Key = ...` lines are changed (comments, order and everything else stay), so a key that
a config doesn't have (e.g. DataDir in authserver.conf) is never added.
"""
from __future__ import annotations

import re
from pathlib import Path


def read_text(path: Path) -> str:
    """The file exactly as it is: line ends stay, and bytes that aren't UTF-8 survive read_text + write_text."""
    return path.read_bytes().decode("utf-8", errors="surrogateescape")


def write_text(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8", errors="surrogateescape"))


def _line(key: str) -> re.Pattern[str]:
    """(everything before the value)(the value). Never crosses a line end, also when the value is empty."""
    return re.compile(rf"^([ \t]*{re.escape(key)}[ \t]*=[ \t]*)([^\r\n]*?)(?=[ \t]*\r?$)", re.M)


def set_values(path: Path, values: dict[str, str]) -> list[str]:
    """Set `Key = "value"` for each key present in the file. Returns the keys that changed."""
    text = read_text(path)
    changed = []
    for key, value in values.items():
        quoted = f'"{value}"'
        m = _line(key).search(text)
        if m and m.group(2) != quoted:
            text = text[:m.start(2)] + quoted + text[m.end(2):]
            changed.append(key)
    if changed:
        write_text(path, text)
    return changed


def set_raw(path: Path, values: dict[str, str]) -> list[str]:
    """Like set_values, but keeps each line's own style: quoted stays quoted, a bare number stays bare."""
    text = read_text(path)
    changed = []
    for key, value in values.items():
        m = _line(key).search(text)
        if not m:
            continue
        old = m.group(2)
        new = f'"{value}"' if old.startswith('"') else value
        if old != new:
            text = text[:m.start(2)] + new + text[m.end(2):]
            changed.append(key)
    if changed:
        write_text(path, text)
    return changed
