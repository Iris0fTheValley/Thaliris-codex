"""Optional personal guidance. Only the lifecycle binding chooses the work."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import time

from thaliris import core

from . import task_authority
from .dispatch import WORK_ROLES

MAX_FILE_BYTES = 32 * 1024
MAX_PROMPT_BYTES = 2048


def _home() -> Path:
    # Never consult the project, CLI options, CODEX_HOME or THALIRIS_HOME.
    return Path.home()


def _path() -> Path:
    return _home() / ".thaliris" / "work-prompts.json"


def available() -> bool:
    """Check for a regular file before attempting child delivery."""
    try:
        path = _path()
        return path.is_absolute() and stat.S_ISREG(path.lstat().st_mode)
    except (OSError, RuntimeError, ValueError):
        return False


def _trusted(info: os.stat_result) -> bool:
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return os.name == "nt" or (info.st_uid == os.getuid() and not info.st_mode & 0o022)


def _location(root: Path, path: Path, *, missing_parent: bool = False) -> None:
    home = _home()
    if (not home.is_absolute() or path == home or not path.is_relative_to(home) or ".." in path.parts
            or any(":" in part for part in path.relative_to(home).parts)):
        raise ValueError("unsafe work prompt location")
    for parent in path.parents:
        try:
            info = parent.lstat()
        except FileNotFoundError:
            if missing_parent and parent == _path().parent:
                continue
            raise
        if not stat.S_ISDIR(info.st_mode) or not _trusted(info):
            raise ValueError("unsafe work prompt directory")
        if parent == home:
            break
    if path.resolve().is_relative_to(root.resolve()):
        raise ValueError("work prompt file inside project")


def _read(path: Path, *, optional: bool = False) -> bytes | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        if optional:
            return None
        raise
    if (not stat.S_ISREG(info.st_mode) or not _trusted(info) or info.st_nlink != 1
            or info.st_size > MAX_FILE_BYTES):
        raise ValueError("unsafe work prompt file")
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("work prompt file changed")
        data = stream.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("oversized work prompt file")
    return data


def _reject_constant(_value: str):
    raise ValueError("non-JSON number")


def _value_error(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return "expected nonblank text without NUL"
    try:
        if len(value.encode()) > MAX_PROMPT_BYTES:
            return f"text exceeds {MAX_PROMPT_BYTES} UTF-8 bytes"
    except UnicodeEncodeError:
        return "invalid Unicode text"
    return ""


def _parse(data: bytes, *, partial: bool = False, label: str = "file") -> dict[str, str]:
    # Tuples preserve duplicate keys and distinguish objects from JSON arrays.
    # Numbers are always invalid values, so avoid the integer digit limit.
    try:
        pairs = json.loads(data.decode("utf-8-sig"), object_pairs_hook=tuple,
                           parse_constant=_reject_constant, parse_int=float)
    except (ValueError, RecursionError):
        raise ValueError(f"invalid work prompt {label}, expected UTF-8 JSON") from None
    if not isinstance(pairs, tuple):
        raise ValueError(f"invalid work prompt {label}, expected a JSON object")
    prompts = {}
    seen = set()
    for index, (key, value) in enumerate(pairs, 1):
        if key not in WORK_ROLES:
            issue = "unknown work key"
        elif key in seen:
            issue = "duplicate work key"
        else:
            issue = _value_error(value)
        seen.add(key)
        if not issue:
            prompts[key] = value
        elif partial:
            prompts.pop(key, None)
        else:
            raise ValueError(f"invalid work prompt {label} entry {index}, {issue}")
    return prompts


def owner_notice(root: Path) -> str:
    """Report only fixed diagnostics and entry positions to the owning Controller."""
    try:
        path = _path()
        path.lstat()
        _location(root, path)
        data = _read(path)
    except FileNotFoundError:
        return ""
    except (OSError, RuntimeError, ValueError):
        return "Check personal work-prompts.json location, permissions and 32 KiB size limit."
    try:
        _parse(data)
    except ValueError as error:
        return f"Check personal work-prompts.json ({error})."
    return ""


def context(root: Path, work: str) -> str:
    """Deliver only a unique, valid entry from a safe, well-formed file."""
    try:
        path = _path()
        _location(root, path)
        prompts = _parse(_read(path), partial=True)
        if work not in prompts:
            return ""
        return (f"Personal preference for {work}. Apply only within the assigned handoff and permissions.\n"
                + prompts[work])
    except (OSError, RuntimeError, ValueError):
        return ""


def _digest(*values) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _checked(root, owner, revision):
    from . import codex_adapter, lifecycle

    anchor = task_authority.check(root)
    task_id = core.selected_task(root)
    if (not anchor or anchor["status"] != "ACTIVE" or anchor["task_id"] != task_id
            or anchor["provenance"] != "CONTROLLER_ASSERTED_HUMAN_INSTRUCTION"
            or owner in anchor["fenced_sessions"]):
        raise ValueError("WORK_PROMPTS_ACTIVE_AUTHORITY_REQUIRED")
    codex_adapter.require_controller_owner(root, task_id, owner, "personal work preferences")
    core.check_revision(core._load_state(root, active=True), revision)
    path = lifecycle._lifecycle_path(root, task_id)
    return path, lifecycle._load_lifecycle(path, task_id), anchor["contract"]


def _binding(args, ticket, owner, contract):
    return _digest(ticket, owner, contract, args.base_revision, str(args.input), args.apply)


def authorize(root: Path, payload: dict) -> str:
    """Bind a single pinned Hook invocation, including preview vs. apply."""
    from . import cli, lifecycle, xhost

    owner = xhost._controller_hook_session(payload)
    selected = core.selected_task(root)
    _, tokens = lifecycle._context_invocation(payload, _piped=False)
    words = [lifecycle._unquoted_cli_value(word) for word in tokens]
    flags = [word.partition("=")[0] for word in words if word.startswith("--")]
    if (not selected or not owner or lifecycle._direct_context_root(payload) != root
            or len(flags) != len(set(flags))
            or set(flags) - {"--root", "--task-id", "--session-id", "--base-revision", "--input", "--apply",
                             "--current-user-intent", "--pretty"}):
        raise ValueError("WORK_PROMPTS_AMBIGUOUS_COMMAND")
    args = cli._parser().parse_args(words)
    if (args.command != "work-prompts-update" or args.selected_task_id not in {None, selected}
            or args.session_id is not None and args.session_id != payload["session_id"]
            or args.task_id not in {None, selected} or not args.input.is_absolute()):
        raise ValueError("WORK_PROMPTS_AMBIGUOUS_COMMAND")
    with task_authority._lock(root):
        path, ledger, contract = _checked(root, owner, args.base_revision)
        ticket = secrets.token_hex(32)
        ledger["work_prompt_update"] = {"owner": owner, "expiry": time.time_ns() + xhost.TICKET_LIFETIME_NS,
                                        "binding": _binding(args, ticket, owner, contract)}
        lifecycle._write_capture(path, ledger)
    return ("--task-id " + selected + " " if "--task-id" not in flags else "") + "--prompt-ticket " + ticket


def update(root: Path, args) -> dict:
    from . import lifecycle

    task_id = core.selected_task(root)
    if not task_id or not args.prompt_ticket or not args.current_user_intent:
        raise ValueError("WORK_PROMPTS_HOOK_TICKET_REQUIRED")
    with task_authority._lock(root):
        owner = lifecycle.active_controller_owner(root, task_id)
        path, ledger, contract = _checked(root, owner, args.base_revision)
        admission = ledger.pop("work_prompt_update", None)
        if (not isinstance(admission, dict) or admission.get("expiry", 0) < time.time_ns()
                or admission.get("owner") != owner
                or admission.get("binding") != _binding(args, args.prompt_ticket, owner, contract)):
            raise ValueError("WORK_PROMPTS_HOOK_TICKET_REQUIRED")
        lifecycle._write_capture(path, ledger)
        return _merge(root, args, _digest(str(root), task_id, owner, contract, args.base_revision))


def _merge(root: Path, args, authority: str) -> dict:
    target, source = _path(), args.input
    if source.is_relative_to(target.parent):
        raise ValueError("select a separate private work prompt source")
    _location(root, source)
    _location(root, target, missing_parent=True)
    raw = _read(source)
    patch = _parse(raw, label="source")
    if not patch:
        raise ValueError("empty work prompt update")
    prior = _read(target, optional=True)
    current = {} if prior is None else _parse(prior, label="target")
    changed = sorted(k for k, value in patch.items() if current.get(k) != value)
    data = ((json.dumps(current | patch, ensure_ascii=False, indent=2) + "\n").encode()
            if changed else prior)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("oversized work prompt result")
    result = {"ok": True, "changed": changed, "selected": sorted(patch),
              "source_sha256": hashlib.sha256(raw).hexdigest(),
              "prior_sha256": hashlib.sha256(prior).hexdigest() if prior is not None else "ABSENT",
              "result_sha256": hashlib.sha256(data).hexdigest()}
    plan = _digest(authority, str(source), str(target), result)
    if args.apply is None:
        return {**result, "status": "PREVIEW", "plan_sha256": plan, "append_to_command": "--apply " + plan}
    if args.apply != plan:
        raise ValueError("WORK_PROMPTS_STALE_PLAN: preview again")
    if not changed:
        return {**result, "status": "UNCHANGED"}
    target.parent.mkdir(mode=0o700, exist_ok=True)
    _location(root, target)
    lock = target.with_suffix(".json.lock")
    _read(lock, optional=True)
    with core._file_lock(lock):
        _location(root, source)
        _location(root, target)
        if _read(source) != raw or _read(target, optional=True) != prior:
            raise ValueError("WORK_PROMPTS_STALE_PLAN: preview again")
        if prior is not None:
            backup = target.with_suffix(".json.backup-" + result["prior_sha256"])
            previous = _read(backup, optional=True)
            if previous is None:
                core._atomic_write(backup, prior)
            if _read(backup) != prior:
                raise ValueError("work prompt backup conflict")
            result["backup"] = backup.name
        _location(root, target)
        if _read(source) != raw or _read(target, optional=True) != prior:
            raise ValueError("WORK_PROMPTS_STALE_PLAN: preview again")
        core._atomic_write(target, data)
        if _read(target) != data:
            raise ValueError("work prompt write verification failed")
    return {**result, "status": "APPLIED"}
