"""Small atomic JSON store helpers shared by per-chat state services."""

from __future__ import annotations

import json
import logging
import os
from contextlib import suppress
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

FILE_MODE = 0o600
DIR_MODE = 0o700


def load_json(path: Path, *, expected: type = dict) -> Any | None:
    """Read JSON, returning None on missing/corrupt/wrong-shape files."""
    if not path.exists():
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("JSON store at %s is unreadable (%s); ignoring", path, exc)
        return None
    if not isinstance(data, expected):
        logger.warning("JSON store at %s has the wrong shape; ignoring", path)
        return None
    return data


def save_json_atomic(path: Path, data: Any, *, indent: int = 2) -> None:
    """Write JSON through a temp file + atomic replace, with 0600 permissions."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with suppress(OSError):
            path.parent.chmod(DIR_MODE)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=indent)
        os.replace(tmp_path, path)
        with suppress(OSError):
            path.chmod(FILE_MODE)
    except OSError as exc:
        logger.warning("Failed to persist JSON store at %s: %s", path, exc)


class JsonStore:
    """Tiny synchronous JSON store for small per-account state files."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self) -> dict[str, Any]:
        data = load_json(self.path)
        return data if isinstance(data, dict) else {}

    def write(self, data: dict[str, Any]) -> None:
        save_json_atomic(self.path, data)
