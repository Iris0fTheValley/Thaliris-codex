"""Read a bounded native task_complete for an already bound, stopped turn.

No search, subscription, model call, tool invocation or caller-supplied path.
The Host index only locates candidates. Match both the native tree edge and
the child header before considering any completion. Failures leave UNKNOWN.
"""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import UUID

from .usage_projection import _rollout

BATCH_LIMIT = 16


def _hash(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def _read(path: Path, session: str, parent: str, thread: str, child: dict, root_turn: str) -> dict | None:
    if path.suffix != ".jsonl":
        return None
    with path.open("rb") as stream:
        header = json.loads(stream.readline(128 * 1024))
        meta = header["payload"]
        if (header["type"] != "session_meta" or meta["id"] != thread or meta["session_id"] != session
                or meta["parent_thread_id"] != parent or meta["agent_role"] != child["agent_type"]
                or child.get("task_name_hash") and _hash(meta["agent_path"]) != child["task_name_hash"]):
            return None
        start = stream.tell()
        end = stream.seek(0, 2)
        offset = max(start, end - 256 * 1024)
        stream.seek(offset)
        tail = stream.read(end - offset)
        if offset > start:
            tail = tail.partition(b"\n")[2]
        if not tail.endswith(b"\n") or stream.read(1):
            return None
    completed = None
    prior = None
    started = False
    for line in tail.splitlines():
        row = json.loads(line)
        if row["type"] == "session_meta":
            return None
        if row["type"] != "event_msg":
            continue
        event = row["payload"]
        if event["type"] not in {"task_complete", "task_started", "turn_aborted"}:
            continue
        if completed is not None:
            return None
        if _hash(event["turn_id"]) != child["turn_id_hash"]:
            if started:
                return None
            prior = event["type"]
            continue
        if event["type"] == "turn_aborted" or _hash(event["root_turn_id"]) != root_turn:
            return None
        if event["type"] == "task_started":
            if started or prior == "task_started":
                return None
            started = True
        if event["type"] == "task_complete":
            text = event["last_agent_message"]
            if (prior and not started) or (text is not None and not isinstance(text, str)):
                return None
            completed = {"completed": text}
    return completed


def completed_turns(home: Path, session: str, children: list[dict], roots: dict) -> dict[str, dict]:
    """Read at most 16 exact child headers and tails in one Controller callback."""
    found = {}
    try:
        home = home.resolve(strict=True)
        if str(UUID(session)) != session:
            return {}
        selected = {child["agent_id_hash"]: child for child in children}
        if len(selected) != len(children) or len(children) > BATCH_LIMIT:
            return {}
        index = home / "state_5.sqlite"
        if index.resolve(strict=True).parent != home:
            return {}
        with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True, timeout=0.05)) as db:
            rows = db.execute("""
                SELECT e.parent_thread_id, t.id, t.rollout_path
                FROM thread_spawn_edges e JOIN threads t ON e.child_thread_id=t.id
                WHERE e.parent_thread_id=? OR e.parent_thread_id IN
                    (SELECT child_thread_id FROM thread_spawn_edges WHERE parent_thread_id=?)
                LIMIT 2049
                """, (session, session)).fetchall()
        if len(rows) > 2048:
            return {}
        matched = set()
        for parent, thread, value in rows:
            if not isinstance(thread, str) or (key := _hash(thread)) not in selected:
                continue
            if key in matched:
                found.pop(key, None)
                continue
            matched.add(key)
            child = selected[key]
            try:
                root_turn = roots[child["root_handoff_id"]]["spawn_turn_id_hash"]
                if (_hash(parent) != (child.get("parent_agent_id_hash") or child["session_id_hash"])
                        or child["session_id_hash"] != _hash(session)):
                    continue
                path = _rollout(home, thread, value)
                if path and (result := _read(path, session, parent, thread, child, root_turn)):
                    found[key] = result
            except (OSError, KeyError, TypeError, ValueError, AttributeError, RuntimeError):
                continue
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError, RuntimeError):
        return {}
    return found
