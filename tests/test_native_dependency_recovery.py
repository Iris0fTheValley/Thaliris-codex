"""Desktop restoration exposes unresolved work without guessing native liveness."""

import hashlib
import json
import shlex

import pytest

from thaliris import core
from thaliris_codex import cli, codex_adapter, lifecycle, task_authority
from tests.test_evidence_continuity_adapter import (
    _event, _identity, _invoke_hook_command, _opaque_request, _preselect, _protected_evidence_bytes, _register_requirement,
    _selected_message, _spawn, evidence_task,
)
from tests.test_history_optimizations import observe_native, wait
from tests.test_session_continuity import _dispose_from_denial


OWNER = lifecycle._identity_hash(_event()["session_id"])


def _recover(root):
    return codex_adapter.task_recovery(root, OWNER)["native_dependencies"]["unresolved"]


def _dispose(root, task_id, row):
    command = row["dispose_if_abandoned"]
    assert lifecycle.HOST_RUN_SCRIPT_NAME in command and str(root) in command and task_id in command
    result = _dispose_from_denial(root, command, "drop unresolved handoff after desktop change")
    assert result["handoff_id"] == row["handoff_id"] and result["writing_risk"] == "UNKNOWN"


@pytest.mark.parametrize("evidence_task", ["git", "plain"], indirect=True)
def test_resume_three_bound_one_pending_then_fresh_dispatch(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    bound = [_spawn(root, "implementer", agent, marker=_selected_message(agent))[1] for agent in ("A", "B", "C")]
    _preselect(root, candidate="D")
    request = {**_opaque_request(), "tool_use_id": "interrupted-call"}
    assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", request)
    before = _protected_evidence_bytes(root, task_id)
    hint = lifecycle.dependency_recovery_hint(task_id)
    for source in ("resume", "compact"):
        raw = lifecycle.handle_hook(root, "SessionStart", _event(source=source, cwd=str(root)))
        assert hint in raw and "dispose_if_abandoned" not in raw
    assert hint in lifecycle.handle_hook(root, "PostToolUse", _event(tool_name="list_agents", tool_response={"agents": []}))
    assert hint not in lifecycle.handle_hook(root, "PostToolUse", _event(tool_name="Bash", tool_response="ok"))
    blocked = wait(root)
    assert "THALIRIS_WAIT_DEPENDENCY_UNKNOWN" in blocked and hint in blocked
    status = cli._task_status(root, suppress_protocol_notice=False)
    assert hint == status["Native dependencies"] and "dispose_if_abandoned" not in str(status)
    assert "Native dependencies" not in cli._task_status(root, suppress_protocol_notice=True)
    for unknown in (None, lifecycle._identity_hash("other-session")):
        with pytest.raises(core.ThalirisError):
            codex_adapter.task_recovery(root, unknown)
    rows = _recover(root)
    assert _protected_evidence_bytes(root, task_id) == before
    assert [row["binding"] for row in rows] == ["bound"] * 3 + ["pending"]
    assert [row["handoff_id"] for row in rows[:-1]] == bound
    assert [row["candidate"] for row in rows] == ["A", "B", "C", "D"]
    assert all(row["last_native_status"] == "UNKNOWN" and row["requirement_refs"] == ["R1"] for row in rows)
    for remaining in range(4, 0, -1):
        current = _recover(root)
        assert len(current) == remaining
        _dispose(root, task_id, current[-1])
    assert "native_dependencies" not in codex_adapter.task_recovery(root, OWNER)
    assert "Native dependencies" not in cli._task_status(root, suppress_protocol_notice=False)
    _preselect(root, candidate="D")
    fresh = {**_opaque_request(), "tool_use_id": "fresh-call"}
    assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", fresh)
    lifecycle.handle_hook(root, "PostToolUse", {**request, "tool_response": {"agent_id": "old", "nickname": None}})
    assert not lifecycle._record_subagent_start(root, _identity("implementer", "old"))
    lifecycle.handle_hook(root, "PostToolUse", {**fresh, "tool_response": {"agent_id": "fresh", "nickname": None}})
    assert lifecycle._record_subagent_start(root, _identity("implementer", "fresh"))
    replacement, = _recover(root)
    assert replacement["binding"] == "bound" and replacement["candidate"] == "D"
    assert replacement["handoff_id"] not in {row["handoff_id"] for row in rows}


def test_late_native_evidence_invalidates_disposal_and_preserves_sibling(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    child, first = _spawn(root, "implementer", "A", marker=_selected_message("A"))
    _, second = _spawn(root, "implementer", "B", marker=_selected_message("B"))
    original = codex_adapter.task_recovery(root, OWNER)
    digest = task_authority.digest(lifecycle._lifecycle_path(root, task_id))
    assert digest in original["native_dependencies"]["unresolved"][0]["dispose_if_abandoned"]
    observe_native(root, [{"agent_name": "/root/A", "agent_status": "running"}])
    assert _recover(root)[0]["last_native_status"] == "running"
    with pytest.raises(ValueError, match="TASK_LIFECYCLE_CHANGED"):
        lifecycle.task_dispose_dependency(root, first, original["revision"], digest, "stale")
    assert wait(root) == ""
    observe_native(root, [{"agent_name": "/root/A", "agent_status": {"completed": "confirmed result"}}])
    observe_native(root, [])
    outstanding, = _recover(root)
    assert outstanding["handoff_id"] == second
    _dispose(root, task_id, outstanding)
    recorded = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task_id), task_id)["children"][0]
    assert recorded["native_terminal_status"] == "completed" and "management_disposition" not in recorded
    assert not lifecycle._abandoned_child_fenced(root, child)


def test_partial_listing_distinguishes_same_candidate_and_pinned_cli_roundtrip(
        evidence_task, capsys, managed_role_profile_home, monkeypatch):
    root, task_id = evidence_task
    runner = managed_role_profile_home / lifecycle.HOST_RUN_SCRIPT_NAME
    runner.touch()
    monkeypatch.setattr(lifecycle, "_trusted_installed_runner", lambda trusted: runner.resolve())
    _register_requirement(root)
    child, first = _spawn(root, "implementer", "live", marker=_selected_message())
    _, second = _spawn(root, "implementer", "lost", marker=_selected_message())
    agents = [{"agent_name": "/root/" + name, "agent_status": "running"} for name in ("live", "lost")]
    hint = lifecycle.dependency_recovery_hint(task_id)
    for listing in (agents, agents[:1]):
        raw = lifecycle.handle_hook(root, "PostToolUse", _event(tool_name="list_agents", tool_response={"agents": listing}))
        assert (hint in raw) == (len(listing) == 1)
    view = _recover(root)
    assert view[0]["candidate"] == view[1]["candidate"]
    assert view[0]["task_name_hash"] == hashlib.sha256(b"/root/live").hexdigest()
    assert view[1]["task_name_hash"] == hashlib.sha256(b"/root/lost").hexdigest()
    assert view[0]["handoff_id"] == first and view[1]["handoff_id"] == second
    command = view[1]["dispose_if_abandoned"]
    prefix = command.split(" task-dispose-dependency ", 1)[0]
    read = prefix + " task-recovery"
    assert "deny" in _invoke_hook_command(root, child, read)[0]
    raw, _ = _invoke_hook_command(root, _event(), read)
    assert "updatedInput" in raw, raw
    updated = json.loads(raw)["hookSpecificOutput"]["updatedInput"]["command"]
    assert OWNER in updated

    def run(text):
        capsys.readouterr()
        tokens = shlex.split(text[text.index("--root"):])
        assert cli.main(tokens) == 0
        return json.loads(capsys.readouterr().out)

    snapshot = run(updated)
    current = snapshot["native_dependencies"]["unresolved"][1]["dispose_if_abandoned"]
    assert "deny" not in _invoke_hook_command(root, _event(), current)[0]
    assert run(current)["handoff_id"] == second
    remaining, = _recover(root)
    assert remaining["handoff_id"] == first and remaining["last_native_status"] == "running"
    assert lifecycle._bound_managed_child(root, child)
