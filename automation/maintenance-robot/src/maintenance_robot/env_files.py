"""Read and rewrite simple `KEY=value` / `KEY="value"` pin files, keeping comments and quoting."""

from __future__ import annotations

from pathlib import Path
import re

from maintenance_robot.common import MaintenanceError

LINE = re.compile(r'^(?P<key>[A-Z][A-Z0-9_]*)=(?:"(?P<quoted>[^"\n]*)"|(?P<bare>[^\s"#]*))[ \t]*$', re.M)


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for match in LINE.finditer(path.read_text(encoding="utf-8")):
        value = match["quoted"] if match["quoted"] is not None else match["bare"]
        if match["key"] in values:
            raise MaintenanceError(f"{path.name} defines {match['key']} more than once")
        values[match["key"]] = value
    return values


def write_env(path: Path, updates: dict[str, str]) -> None:
    text = path.read_text(encoding="utf-8")
    seen: set[str] = set()

    def replace(match: re.Match[str]) -> str:
        key = match["key"]
        if key not in updates:
            return match[0]
        seen.add(key)
        quoted = match["quoted"] is not None
        return f'{key}="{updates[key]}"' if quoted else f"{key}={updates[key]}"

    text = LINE.sub(replace, text)
    missing = set(updates) - seen
    if missing:
        raise MaintenanceError(f"{path.name} is missing {', '.join(sorted(missing))}")
    path.write_text(text, encoding="utf-8")
