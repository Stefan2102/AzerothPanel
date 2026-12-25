"""First line of defence for the SQL runner: allow a single read-only statement.

The second (authoritative) line is the READ ONLY transaction in db.run_readonly,
where MySQL itself rejects any write.
"""
import re

ALLOWED = {"select", "show", "describe", "desc", "explain", "with"}
_QUOTED = r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.|\"\")*\"|`(?:[^`]|``)*`"
_STRINGS = re.compile(_QUOTED, re.S)
# Quoted text comes first, so a # or -- inside it is no comment. For MySQL, -- needs a space or line end after it (5--3 is 8).
_TOKENS = re.compile(rf"({_QUOTED})|/\*.*?\*/|--(?=\s|\Z)[^\n]*|#[^\n]*", re.S)
_FORBIDDEN = re.compile(r"\b(into\s+(outfile|dumpfile)|for\s+update|lock\s+in\s+share\s+mode|sleep\s*\(|benchmark\s*\()", re.I)


class QueryRejected(ValueError):
    pass


def check_readonly(sql: str) -> str:
    """Return the statement without a trailing semicolon, or raise QueryRejected."""
    body = _TOKENS.sub(lambda m: m.group(1) or " ", sql).strip()
    masked = _STRINGS.sub("''", body)
    masked = masked.rstrip().rstrip(";").rstrip()
    if not masked:
        raise QueryRejected("The query is empty.")
    if ";" in masked:
        raise QueryRejected("Only one statement at a time is allowed.")
    first = masked.split(None, 1)[0].lower()
    if first not in ALLOWED:
        raise QueryRejected(f"Only read-only statements are allowed ({', '.join(sorted(ALLOWED)).upper()}).")
    if _FORBIDDEN.search(masked):
        raise QueryRejected("That clause is not allowed in the read-only runner.")
    return body.rstrip().rstrip(";")
