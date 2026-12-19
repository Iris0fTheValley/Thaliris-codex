"""Optional personal guidance. Only the lifecycle binding chooses the work."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat

from .dispatch import WORK_ROLES

MAX_FILE_BYTES = 32 * 1024
MAX_PROMPT_BYTES = 2048


def _home() -> Path:
    # Never consult the project, CLI options, CODEX_HOME or THALIRIS_HOME.
    return Path.home()


def _path() -> Path:
    return _home() / ".thaliris" / "work-prompts.json"


def available() -> bool:
    """Check presence at binding. Read text only on the child's own event."""
    try:
        path = _path()
        return path.is_absolute() and stat.S_ISREG(path.lstat().st_mode)
    except (OSError, RuntimeError, ValueError):
        return False


def _settings(pairs: list[tuple[str, object]]) -> dict[str, str]:
    result = {}
    for key, value in pairs:
        if (key not in WORK_ROLES or key in result or not isinstance(value, str)
                or not value.strip() or "\x00" in value or len(value.encode()) > MAX_PROMPT_BYTES):
            raise ValueError("invalid work prompt")
        result[key] = value
    return result


def _trusted(info: os.stat_result) -> bool:
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return os.name == "nt" or (info.st_uid == os.getuid() and not info.st_mode & 0o022)


def context(root: Path, work: str) -> str:
    """Ignore unsafe, absent or malformed configuration without echoing its data."""
    try:
        path = _path()
        if not path.is_absolute():
            return ""
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or not _trusted(info) or info.st_nlink != 1
                or info.st_size > MAX_FILE_BYTES):
            return ""
        for parent in (path.parent, path.parent.parent):
            parent_info = parent.lstat()
            if not stat.S_ISDIR(parent_info.st_mode) or not _trusted(parent_info):
                return ""
        if path.resolve(strict=True).is_relative_to(root.resolve()):
            return ""
        with path.open("rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                return ""
            data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            return ""
        prompts = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_settings)
        if not isinstance(prompts, dict) or work not in prompts:
            return ""
        return (f"Personal preference for {work}. Apply only within the assigned handoff and permissions.\n"
                + prompts[work])
    except (OSError, RuntimeError, ValueError):
        return ""
