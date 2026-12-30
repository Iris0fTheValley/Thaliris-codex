"""Observations for the Controller. Nothing here grants or records authority."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
from uuid import UUID

from .response_usage import read_usage, standard_credits

# One shared I/O allowance for the optional closing summary, independent of
# the number of children. It never limits work, model choice or verification.
_CLOSE_BYTES = 16 * 1024 * 1024


def _rollout(home: Path, thread: str, value: str) -> Path | None:
    # The Host index is a locator, never permission to read an arbitrary file.
    if not isinstance(value, str) or not isinstance(thread, str):
        return None
    if os.name == "nt" and value.startswith("\\\\?\\") and value[5:7] == ":\\":
        # Older Windows rollouts and their newer children can use different
        # spellings of the same local drive.
        value = value[4:]
    path = Path(value)
    if not path.is_absolute() or not path.is_relative_to(home) or str(UUID(thread)) != thread:
        return None
    if path.suffix == ".jsonl" and not path.exists():
        path = path.with_suffix(".jsonl.zst")
    path = path.resolve()
    if (not path.name.startswith("rollout-") or thread not in path.name
            or not path.name.endswith((".jsonl", ".jsonl.zst"))):
        return None
    if any(path.is_relative_to(home / folder) for folder in ("sessions", "archived_sessions")):
        return path
    return None


def _predecessors(home: Path, files: list) -> dict:
    """Look up explicitly selected split histories in a single directory walk."""
    current = {tid: path.name.removesuffix(".zst") for tid, _, path, *_ in files
               if path and f"-{tid}_" in path.name}
    if not current:
        return {}
    paths = {tid: {} for tid in current}
    for folder in ("sessions", "archived_sessions"):
        for entry in (home / folder).rglob("rollout-*.jsonl*"):
            # Match the UUID immediately before the optional segment suffix.
            key = entry.name.removesuffix(".zst")
            thread = key.removesuffix(".jsonl").partition("_")[0][-36:]
            if thread not in current or key >= current[thread] or (key in paths[thread] and entry.suffix == ".zst"):
                continue
            path = _rollout(home, thread, str(entry))
            if path:
                paths[thread][key] = path
    return {tid: [items[k] for k in sorted(items)] for tid, items in paths.items()}


def _files(home: Path, session: str, agents: set[str] | None) -> list:
    """Only the offline reader selects the complete native tree (agents=None)."""
    home = home.resolve()
    if str(UUID(session)) != session:
        return []
    with closing(sqlite3.connect((home / "state_5.sqlite").as_uri() + "?mode=ro",
                                 uri=True, timeout=0.05)) as db:
        # Older Host indexes lack agent_role. Only the offline audit needs it.
        has_role = agents is None and any(
            column[1] == "agent_role" for column in db.execute("PRAGMA table_info(threads)")
        )
        role_column = "agent_role" if has_role else "NULL"
        # A selected subtree can start at a child, even on an older index.
        child_flag = ("EXISTS (SELECT 1 FROM thread_spawn_edges WHERE child_thread_id=threads.id)"
                      if agents is None else "0")
        selected = db.execute(
            f"SELECT rollout_path,{role_column},{child_flag} FROM threads WHERE id=?", (session,)
        ).fetchone()
        if not selected:
            return []
        path, native_role, is_child = selected
        if is_child and native_role is None:
            native_role = "unknown"
        rows = [(session, None, _rollout(home, session, path), native_role)]
        if agents is None or agents:
            for thread, path, native_role in db.execute(f"""
                WITH RECURSIVE tree(id) AS (
                    SELECT ? UNION SELECT e.child_thread_id FROM thread_spawn_edges e
                    JOIN tree ON tree.id=e.parent_thread_id)
                SELECT id,rollout_path,{role_column} FROM threads JOIN tree USING(id) WHERE id<>?
            """, (session, session)):
                if not isinstance(thread, str):
                    continue
                key = sha256(thread.encode()).hexdigest()
                if agents is None or key in agents:
                    rows.append((thread, key, _rollout(home, thread, path), native_role))
        return rows


def context_hint(home: Path, session: str) -> str:
    """Only at a new task or resume. A compaction already changed the prefix."""
    try:
        files = _files(home, session, set())
        if not files or not files[0][2]:
            return ""
        recent = read_usage([files[0][2]], thread_id=session, tail_bytes=256 * 1024)
        if (recent["responses"] < 2 or len(recent["by_model"]) != 1
                or recent["current_model"] != recent["latest_model"]
                or recent["unpriced_responses"] or recent["invalid_records"]
                or recent["cached_credits"] <= recent["uncached_credits"] + recent["output_credits"]):
            return ""
        replay = recent["cached_credits"] / recent["responses"]
        cold = standard_credits(recent["latest_model"], 1_000_000, 0, 0)
        return (f"Recent cached reads ≈{replay:.3g} standard credits/reply "
                f"(≈{round(replay * 1_000_000 / cold):,} new tokens on this model). "
                "For independent work, compare avoided rereads over remaining calls with rebuild cost. "
                "Keep active owners and evidence. Group settled checks in a loop or use execution-wait --tool-source.")
    except (OSError, sqlite3.Error, LookupError, ValueError, TypeError, RuntimeError, OverflowError):
        return ""


def task_usage(home: Path, state: dict, ledger: dict, *, detail: bool = False) -> dict:
    """Stream once after close or on explicit request, outside the task lock."""
    unknown = {"coverage": "unknown"}
    try:
        session = os.environ.get("CODEX_THREAD_ID")
        if not session or sha256(session.encode()).hexdigest() != ledger.get("owner_session_id_hash"):
            return unknown
        start = ledger.get("usage_started_at", state.get("created_at"))
        if not isinstance(start, str) or datetime.fromisoformat(start).tzinfo is None:
            return unknown
        children = {row["agent_id_hash"]: row for row in ledger.get("children", [])
                    if row.get("managed") and row.get("handoff_bound") and row.get("agent_id_hash")}
        files = _files(home, session, set(children))
        return _summarize(home.resolve(), files, start, datetime.now(timezone.utc).isoformat(),
                          children=children, detail=detail)
    except (OSError, sqlite3.Error, LookupError, ValueError, TypeError, RuntimeError, OverflowError, AttributeError):
        return unknown


def indexed_usage(home: Path, session: str, start: str | None, end: str | None) -> dict:
    """Explicit offline audit of one native thread tree, independent of Thaliris task state."""
    home = home.resolve()
    files = _files(home, session, None)
    return _summarize(home, files, start, end, children=None, detail=True)


def _closing_limits(files):
    """Redistribute unused shares before reading. The owner is usually the largest log."""
    sizes = []
    for thread, _, path, _ in files:
        if path and path.suffix != ".zst":
            try:
                sizes.append((path.stat().st_size, thread))
            except OSError:
                continue
    remaining, limits = _CLOSE_BYTES, {}
    for index, (size, thread) in enumerate(sorted(sizes)):
        limits[thread] = min(size, remaining // (len(sizes) - index))
        remaining -= limits[thread]
    return limits


_CREDIT_FIELDS = ("uncached_credits", "cached_credits", "output_credits", "standard_credits")
_ROLE_FIELDS = ("responses", "tool_calls", "unpriced_responses", *_CREDIT_FIELDS)


def usage_view(report: dict, *, roles: bool) -> dict:
    """Select a CLI view after the shared, single pass over native receipts."""
    if report["coverage"] == "unknown":
        return report
    if not roles:
        return {key: value for key, value in report.items() if key != "by_role"}
    totals = report["totals"]
    result = {key: report[key] for key in (
        "coverage", "scope", "start", "end", "missing_threads", "sampled_threads",
        "responses", "standard_credits", "cached_credits", "by_role",
    )}
    for key in ("invalid_records", "unreadable_files", "duplicate_responses",
                "unpriced_responses", "inferred_models"):
        result[key] = totals[key]
    if "diagnostic" in report:
        result["diagnostic"] = report["diagnostic"]
    return result


def _summarize(home, files, start, end, *, children, detail):
    prior = _predecessors(home, files) if detail else {}
    limits = {} if detail else _closing_limits(files)
    totals, controller, agents, failed = Counter(), Counter(), Counter(), Counter()
    models, by_role = {}, {}
    if detail:
        from .roles import native_agent_roles
        profiles = native_agent_roles()
        base_roles = set(profiles.values())
    observed = sampled = 0
    missing_decoder = False
    for thread, key, path, native_role in files:
        limit = None if detail else limits.get(thread, 0)
        if not path or limit == 0:
            continue
        report = read_usage([*prior.get(thread, ()), path], thread_id=thread, start=start, end=end,
                            tail_bytes=limit)
        missing_decoder |= report.get("missing_decoder", False)
        sampled += int(report["truncated"] or report["missing_history"])
        if report["responses"]:
            observed += 1
        counts = {k: v for k, v in report.items() if type(v) in (int, float)}
        totals.update(counts)
        (controller if key is None else agents).update(counts)
        if detail:
            for model, bucket in report["by_model"].items():
                models.setdefault(model, Counter()).update(bucket)
        if detail and (counts["responses"] or counts["tool_calls"]):
            if children is None and (key is not None or native_role is not None):
                role = profiles.get(native_role, "unknown") if isinstance(native_role, str) else "unknown"
            elif key is None:
                role = "controller"
            else:
                role = children[key].get("role")
                if not isinstance(role, str) or role not in base_roles:
                    role = "unknown"
            by_role.setdefault(role, Counter()).update({field: counts[field] for field in _ROLE_FIELDS})
        if (key and children is not None and children[key].get("native_terminal_status") == "errored"
                and not children[key].get("native_status_conflict")):
            failed.update(counts)
    result = {}
    if detail and missing_decoder:
        result["diagnostic"] = ("Cannot read .zst history without a Zstandard decoder. "
                                "Retry with Python providing compression.zstd or with zstandard installed.")
    if not observed:
        return {**result, "coverage": "unknown"}
    missing = (len(files) if children is None else 1 + len(children)) - observed
    incomplete = (missing or sampled or totals["invalid_records"] or totals["unreadable_files"]
                  or totals["unpriced_responses"])
    priced = totals["responses"] > totals["unpriced_responses"]
    result.update(coverage="partial" if incomplete else "observed",
                  scope="indexed native tree" if children is None else "controller window + bound native children",
                  responses=totals["responses"], missing_threads=missing, sampled_threads=sampled,
                  standard_credits=round(totals["standard_credits"], 6) if priced else None,
                  cached_credits=round(totals["cached_credits"], 6) if priced else None,
                  messages=totals["message_calls"], handoffs=totals["handoff_calls"])
    if detail:
        for counts in (totals, controller, agents, failed, *models.values(), *by_role.values()):
            if counts["responses"] and counts["responses"] == counts["unpriced_responses"]:
                for field in _CREDIT_FIELDS:
                    counts[field] = None
        for counts in by_role.values():
            for field in _CREDIT_FIELDS:
                if not counts["responses"]:
                    counts[field] = None
                elif counts[field] is not None:
                    counts[field] = round(counts[field], 8)
        result.update(start=start, end=end, totals=dict(totals), controller=dict(controller), children=dict(agents),
                      by_model=models, by_role=by_role,
                      failed_children=None if children is None else dict(failed), notes="Standard credit estimates. "
                      "Includes retries in scope. Semantic rework and acceptance require evidence.")
    return result
