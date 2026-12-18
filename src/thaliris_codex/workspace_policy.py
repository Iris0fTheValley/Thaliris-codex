"""Guarded publication of workspace policy in an already activated project."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets

from thaliris import core

from . import codex_adapter as adapter, runtime_identity


def require_direct(path: Path) -> None:
    if (runtime_identity._is_link(path) or path.resolve() != path
            or (path.exists() and not path.is_dir() and (not path.is_file() or path.stat().st_nlink != 1))):
        raise ValueError(f"unsafe policy path: {path}")


def _publish(path: Path, expected: bytes | None, replacement: bytes | None) -> None:
    """Check the candidate again after staging, including on error recovery."""
    def check() -> None:
        require_direct(path.parent)
        require_direct(path)
        if (path.read_bytes() if path.exists() else None) != expected:
            raise ValueError(f"policy file changed during bootstrap: {path}")

    check()
    if replacement is None:
        path.unlink()
        return
    with adapter._staged_host_write(path, replacement) as staged:
        check()
        if expected is None and os.name == "nt":
            os.rename(staged, path)  # Windows refuses an existing destination.
        elif expected is None:
            # A concurrently created document wins even after the last check.
            os.link(staged, path)
        else:
            os.replace(staged, path)


def apply(root: Path, originals: dict[str, bytes | None], writes: dict[str, bytes]) -> str:
    """Write a Core rollback-compatible backup of precisely the approved snapshots.

    Core's general init transaction rereads original files when making the
    backup. Here an intervening edit must invalidate the plan, never authorize it.
    The caller holds the project lock throughout planning and publication.
    """
    now = datetime.now(timezone.utc)
    backup_id = f"{now:%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
    changes = []
    for name, rendered in writes.items():
        before = originals[name]
        changes.append({"path": name, "old": None if before is None else base64.b64encode(before).decode(),
                        "old_hash": core._digest(before), "written_hash": core._digest(rendered)})
    record = {"version": 1, "action": "workspace-policy", "created_at": now.isoformat(), "changes": changes}
    backup = root / ".context" / "backups" / f"{backup_id}.json"
    _publish(backup, None, (json.dumps(record, sort_keys=True, indent=2) + "\n").encode())
    applied: list[str] = []
    try:
        for name, rendered in writes.items():
            _publish(root / name, originals[name], rendered)
            applied.append(name)
    except BaseException as exc:
        conflicts = []
        for name in reversed(applied):
            try:
                _publish(root / name, writes[name], originals[name])
            except (OSError, ValueError, RuntimeError):
                conflicts.append(name)
        if conflicts:
            raise OSError(f"policy recovery conflict; backup={backup_id}; paths={','.join(conflicts)}") from exc
        raise
    return backup_id
