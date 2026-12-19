"""One Controller selection may take multiple native launch attempts."""
import json

import pytest

from thaliris import core
from thaliris_codex import codex_adapter, codex_app_server, lifecycle
from tests.test_dispatch_by_work import register, updated
from tests.test_evidence_continuity_adapter import (
    _event, _identity, _opaque_request, _register_requirement, evidence_task,
)
from tests.test_history_optimizations import observe_native
from tests.test_native_dependency_recovery import OWNER, _dispose, _recover
from tests.test_native_spawn_identity import CALL, CHILD, NAME, THREAD, TURN, NativeReader, activity, ledger
from tests.test_parallel_dispatch import SESSION, dispose, parallel, request, reservations
from tests.test_session_continuity import _dispose_from_denial
from tests.test_upgrade_continuity import old_code_write
from tests.test_work_prompts import check_output, config, read


def attempt(call, **changes):
    return {**_opaque_request("investigator", task_name=call, message="gAAAAAB" + call, **changes),
            "tool_name": "collaborationspawn_agent", "tool_use_id": call}


@pytest.mark.parametrize("legacy", [False, True])
def test_duplicate_name_retry_renames_opaque_call_and_delivers_only_to_exact_child(
        evidence_task, config, monkeypatch, legacy):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "facts", "candidate": "selected"})
    first = attempt("duplicate")
    updated(root, first)
    if legacy:
        old_code_write(root, lambda value: value["pending_authorized_spawn"].pop("preselected"))
    else:
        lifecycle.handle_hook(root, "PostToolUse", {**first, "tool_response": {"error": "duplicate task name"}})
    retry = attempt(CALL)
    assert "UNBOUND_DISPATCH_PENDING" in lifecycle.handle_hook(root, "PreToolUse", retry)
    with pytest.raises(core.ThalirisError, match="already pending"):
        register(root, {"work": "screen"})
    original, = _recover(root)
    result = _dispose_from_denial(root, original["dispose_if_abandoned"], "duplicate task name")
    assert result["retry_available"] == {"work": "facts", "role": "investigator", "candidate": "selected"}
    assert result["native_execution"] == result["writing_risk"] == "UNKNOWN"
    assert "ISOLATION_REQUIRED" in lifecycle.handle_hook(root, "PreToolUse", attempt("bad", fork_turns="all"))
    lifecycle.handle_hook(root, "SessionStart", _event(source="compact", cwd=str(root)))
    route = updated(root, retry)
    assert (route["model"], route["reasoning_effort"]) == ("gpt-6.2-sol", "medium")
    second, = _recover(root)
    assert second["handoff_id"] != original["handoff_id"]
    assert (second["candidate"], second["requirement_refs"]) == ("selected", ["R1"])
    assert core.task_get(root, original["handoff_id"])["object"]["usage"]["outcome"] == "disposed"
    lifecycle.handle_hook(root, "PostToolUse", {**first, "tool_response": {"agent_id": "late", "nickname": None}})
    assert not lifecycle.handle_hook(root, "SubagentStart", _identity("investigator", "late"))
    assert "native_agent_id_hash" not in ledger(root, task_id)["pending_authorized_spawn"]
    reader = NativeReader([{"data": [activity()]}])
    monkeypatch.setattr(codex_app_server, "_native_lifecycle_client", lambda _home: reader)
    native = codex_app_server.native_spawn_identity
    monkeypatch.setattr(codex_app_server, "native_spawn_identity", lambda home, payload, name, **kwargs:
        native(home, {**payload, "session_id": THREAD, "turn_id": TURN}, name, **kwargs))
    lifecycle.handle_hook(root, "PostToolUse", {**retry, "tool_response": {"task_name": NAME}})
    child = _identity("investigator", CHILD)
    check_output(lifecycle.handle_hook(root, "SubagentStart", child), "SubagentStart", "facts")
    assert not lifecycle.handle_hook(root, "PreToolUse", read(child))
    # Disposing a bound child cannot make the same selection available again.
    result = _dispose_from_denial(root, _recover(root)[0]["dispose_if_abandoned"], "drop bound child")
    assert "retry_available" not in result
    updated(root, attempt("independent"))
    pending = ledger(root, task_id)["pending_authorized_spawn"]
    assert "work" not in pending and _recover(root)[0]["candidate"] is None


@pytest.mark.parametrize("action", ["replace", "cancel", "independent"])
def test_only_owner_can_reuse_or_supersede_failed_selection(evidence_task, action):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "facts"})
    updated(root, attempt("failed"))
    _dispose(root, task_id, _recover(root)[0])
    lifecycle._write_session_association(root, task_id, lifecycle._identity_hash("other-session"))
    assert "DISPATCH_CONFLICT" in lifecycle.handle_hook(root, "PreToolUse", {
        **attempt("foreign"), "session_id": "other-session"})
    with pytest.raises(core.ThalirisError):
        register(root, {"work": "screen"}, session="other-session")
    if action == "replace":
        register(root, {"work": "screen", "candidate": "new"})
        assert updated(root, attempt("different"))["model"] == "gpt-6-luna"
        assert _recover(root)[0]["candidate"] == "new"
        assert ledger(root, task_id)["pending_authorized_spawn"]["parallel_readonly"]
    elif action == "cancel":
        source = root / "cancel.json"
        source.write_text(json.dumps({"cancel_next_dispatch": {"reason": "drop work"}}), encoding="utf-8")
        codex_adapter.task_evidence_register(root, "controller", core._load_state(root)["revision"], str(source), OWNER)
        updated(root, attempt("different"))
        assert "work" not in ledger(root, task_id)["pending_authorized_spawn"]
    else:
        updated(root, {**_opaque_request("reviewer"), "tool_use_id": "different"})
        assert _recover(root)[0]["candidate"] is None
        _dispose(root, task_id, _recover(root)[0])
        assert updated(root, attempt("retry"))["reasoning_effort"] == "medium"


@pytest.mark.parametrize("status", [{"errored": "failed"}, "interrupted", "shutdown", {"completed": "result"}])
def test_unbound_exact_native_failure_retries_but_completion_does_not(evidence_task, status):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "facts"})
    first = attempt("first")
    updated(root, first)
    lifecycle.handle_hook(root, "PostToolUse", {**first, "tool_response": {"task_name": NAME}})
    observe_native(root, [{"agent_name": NAME, "agent_status": status}])
    updated(root, attempt("next"))
    pending = ledger(root, task_id)["pending_authorized_spawn"]
    assert pending.get("work") == (None if status == {"completed": "result"} else "facts")


def test_parallel_sibling_cannot_take_retry_for_other_stream(parallel):
    root = parallel
    _register_requirement(root)
    register(root, {"work": "implement"}, session=SESSION)
    updated(root, request(workstream="ws-a", call="first"))
    dispose(root, reservations(root)[0]["handoff_id"])
    updated(root, request(workstream="ws-b"))
    updated(root, request(workstream="ws-a", call="second"))
    sibling, retry = reservations(root)
    assert "work" not in sibling and retry["work"] == "implement"


def test_retry_rechecks_design_profile_floor_and_fulfillment(evidence_task, monkeypatch):
    root, task_id = evidence_task
    _register_requirement(root)
    case = {"request_id": "ui", "case_id": "panel"}
    monkeypatch.setattr(lifecycle.fulfillment, "get", lambda *_: {"status": "open"})
    register(root, {"work": "design", "fulfillment": case})
    spawn = _opaque_request("focused-implementer")
    updated(root, spawn)
    _dispose(root, task_id, _recover(root)[0])
    assert "DISPATCH_CONFLICT" in lifecycle.handle_hook(
        root, "PreToolUse", _opaque_request("focused-implementer-astra-medium"))
    assert "DESIGN_ROUTE_CONFLICT" in lifecycle.handle_hook(
        root, "PreToolUse", _opaque_request("focused-implementer", reasoning_effort="low"))
    monkeypatch.setattr(lifecycle.fulfillment, "get", lambda *_: {"status": "satisfied", "criteria_version": "1"})
    assert "FULFILLMENT_SATISFIED" in lifecycle.handle_hook(root, "PreToolUse", spawn)
    assert ledger(root, task_id)["next_evidence_dispatch"]["fulfillment"] == case


def test_role_only_selection_keeps_curator_paths_across_multiple_failures(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    paths = [".agent-memory/selected.md"]
    register(root, {"role": "curator", "durable_paths": paths})
    for launch in range(3):
        updated(root, {**_opaque_request("curator"), "tool_use_id": str(launch)})
        row, = _recover(root)
        assert core.task_get(root, row["handoff_id"])["object"]["durable_paths"] == paths
        _dispose(root, task_id, row)
