"""One Controller selection may take multiple native launch attempts."""
import json

import pytest

from thaliris import core
from thaliris_codex import codex_adapter, codex_app_server, lifecycle
from tests.test_dispatch_by_work import register, updated
from tests.test_evidence_continuity_adapter import (
    _event, _identity, _opaque_request, _register_requirement, evidence_task,
)
from tests.test_native_dependency_recovery import OWNER, _dispose, _recover
from tests.test_native_spawn_identity import CALL, CHILD, NAME, THREAD, TURN, NativeReader, activity, ledger
from tests.test_parallel_dispatch import SESSION, dispose, parallel, request, reservations
from tests.test_session_continuity import _dispose_from_denial
from tests.test_upgrade_continuity import old_code_write
from tests.test_verification_first_adapter import _packet
from tests.test_work_prompts import check_output, config, read


def attempt(call, *, task_name=None, **changes):
    return {**_opaque_request("investigator", task_name=task_name or call, message="gAAAAAB" + call, **changes),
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
        def old_pending(value):
            for key in ("preselected", "package_id"):
                value["pending_authorized_spawn"].pop(key)
        old_code_write(root, old_pending)
    else:
        lifecycle.handle_hook(root, "PostToolUse", {**first, "tool_response": {"error": "duplicate task name"}})
    retry = attempt(CALL)
    assert "UNBOUND_DISPATCH_PENDING" in lifecycle.handle_hook(root, "PreToolUse", retry)
    with pytest.raises(core.ThalirisError, match="already pending"):
        register(root, {"work": "screen"})
    original, = _recover(root)
    result = _dispose_from_denial(root, original["dispose_if_abandoned"], "duplicate task name")
    released = result["retry_available"]
    assert released == codex_adapter.task_recovery(root, OWNER)["dispatch_retries"][0]
    assert released["work"] == "facts" and released["candidate"] == "selected"
    if not legacy:
        assert released["package_id"] == original["package_id"]
    retry = attempt(CALL, task_name=released["task_name"])
    assert result["native_execution"] == result["writing_risk"] == "UNKNOWN"
    assert "ISOLATION_REQUIRED" in lifecycle.handle_hook(root, "PreToolUse", attempt("bad", fork_turns="all"))
    compact = lifecycle.handle_hook(root, "SessionStart", _event(source="compact", cwd=str(root)))
    assert released["task_name"] in compact and released["package_id"] in compact
    route = updated(root, retry)
    assert (route["model"], route["reasoning_effort"]) == ("gpt-6.2-sol", "medium")
    second, = _recover(root)
    assert second["handoff_id"] != original["handoff_id"]
    assert second["package_id"] == released["package_id"]
    assert "dispatch_retries" not in codex_adapter.task_recovery(root, OWNER)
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
    retry, = codex_adapter.task_recovery(root, OWNER)["dispatch_retries"]
    lifecycle._write_session_association(root, task_id, lifecycle._identity_hash("other-session"))
    assert "DISPATCH_CONFLICT" in lifecycle.handle_hook(root, "PreToolUse", {
        **attempt("foreign", task_name=retry["task_name"]), "session_id": "other-session"})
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
        assert updated(root, attempt("retry", task_name=retry["task_name"]))["reasoning_effort"] == "medium"


@pytest.mark.parametrize("status", [{"errored": "failed"}, "interrupted", "shutdown", {"completed": "result"}])
def test_unbound_exact_native_failure_retries_but_completion_does_not(evidence_task, status):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "facts"})
    first = attempt("first")
    updated(root, first)
    lifecycle.handle_hook(root, "PostToolUse", {**first, "tool_response": {"task_name": NAME}})
    request = _event(tool_name="list_agents", tool_use_id="list", tool_input={})
    lifecycle.handle_hook(root, "PreToolUse", request)
    observed = lifecycle.handle_hook(root, "PostToolUse", {
        **request, "tool_response": {"agents": [{"agent_name": NAME, "agent_status": status}]}})
    recovery = codex_adapter.task_recovery(root, OWNER)
    name = None
    if status == {"completed": "result"}:
        assert "dispatch_retries" not in recovery
    else:
        retry, = recovery["dispatch_retries"]
        name = retry["task_name"]
        assert name in observed
        ordinary = _event(tool_name="Bash", tool_response="ok")
        assert name not in lifecycle.handle_hook(root, "PostToolUse", ordinary)
        register(root, {"work": "screen"})
        assert name not in lifecycle.handle_hook(root, "PostToolUse", ordinary)
    updated(root, attempt("next", task_name=name))
    pending = ledger(root, task_id)["pending_authorized_spawn"]
    assert pending.get("work") == (None if status == {"completed": "result"} else "facts")


def test_parallel_sibling_cannot_take_retry_for_other_stream(parallel):
    root = parallel
    _register_requirement(root)
    register(root, {"work": "implement"}, session=SESSION)
    updated(root, request(workstream="ws-a", call="first"))
    retry = dispose(root, reservations(root)[0]["handoff_id"])["retry_available"]
    assert retry["workstream_id"] == "ws-a"
    wrong = request(workstream="ws-b", task_name=retry["task_name"])
    assert "RETRY_CONFLICT" in lifecycle.handle_hook(root, "PreToolUse", wrong)
    updated(root, request(workstream="ws-a", call="unrelated", task_name="unrelated"))
    unrelated, = reservations(root)
    assert "work" not in unrelated and "package_id" not in unrelated
    assert "retry_available" not in dispose(root, unrelated["handoff_id"])
    updated(root, request(workstream="ws-b"))
    updated(root, request(workstream="ws-a", call="second", task_name=retry["task_name"]))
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
    retry, = codex_adapter.task_recovery(root, OWNER)["dispatch_retries"]
    name = retry["task_name"]
    spawn = _opaque_request("focused-implementer", task_name=name)
    denied = lifecycle.handle_hook(root, "PreToolUse", _opaque_request("focused-implementer-astra-medium", task_name=name))
    assert "DISPATCH_CONFLICT" in denied and "task_name in cancel_next_dispatch" in denied
    assert "DESIGN_ROUTE_CONFLICT" in lifecycle.handle_hook(
        root, "PreToolUse", _opaque_request("focused-implementer", task_name=name, reasoning_effort="low"))
    monkeypatch.setattr(lifecycle.fulfillment, "get", lambda *_: {"status": "satisfied", "criteria_version": "1"})
    assert "FULFILLMENT_SATISFIED" in lifecycle.handle_hook(root, "PreToolUse", spawn)
    assert ledger(root, task_id)["dispatch_retries"][name]["fulfillment"] == case


def test_role_only_selection_keeps_curator_paths_across_multiple_failures(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    paths = [".agent-memory/selected.md"]
    register(root, {"role": "curator", "durable_paths": paths})
    name = "curator"
    for launch in range(3):
        updated(root, {**_opaque_request("curator", task_name=name), "tool_use_id": str(launch)})
        row, = _recover(root)
        assert core.task_get(root, row["handoff_id"])["object"]["durable_paths"] == paths
        _dispose(root, task_id, row)
        retry, = codex_adapter.task_recovery(root, OWNER)["dispatch_retries"]
        assert retry["task_name"] != name
        name = retry["task_name"]


def test_same_role_and_stream_fresh_retry_and_stale_name_do_not_alias(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    packages = []
    for work in ("facts", "screen"):
        result = register(root, {"work": work})
        selection = codex_adapter.task_recovery(root, OWNER)["next_dispatch"]
        assert selection["package_id"] == result["dispatch_hint"]["package_id"]
        assert selection["requirement_refs"] == ["R1"]
        for source in ("compact", "resume"):
            context = lifecycle.handle_hook(root, "SessionStart", _event(source=source, cwd=str(root)))
            assert selection["package_id"] in context and "next_dispatch" in context
            assert selection["package_id"] not in lifecycle.handle_hook(root, "SessionStart",
                _event(source=source, cwd=str(root), session_id="other"))
        updated(root, attempt(work))
        original, = _recover(root)
        assert original["package_id"] == selection["package_id"]
        _dispose(root, task_id, original)
        packages.append(selection["package_id"])
    first, second = sorted(codex_adapter.task_recovery(root, OWNER)["dispatch_retries"],
                           key=lambda row: packages.index(row["package_id"]))
    assert first["package_id"] != second["package_id"]
    assert "NAME_REQUIRED" in lifecycle.handle_hook(root, "PreToolUse", _opaque_request("investigator"))
    updated(root, attempt("unrelated"))
    sibling, = _recover(root)
    assert "package_id" not in sibling and sibling["candidate"] is None
    _dispose(root, task_id, sibling)
    updated(root, attempt("retry", task_name=first["task_name"]))
    row, = _recover(root)
    assert row["package_id"] == first["package_id"]
    assert ledger(root, task_id)["pending_authorized_spawn"]["work"] == "facts"
    _dispose(root, task_id, row)
    register(root, {"work": "screen", "candidate": "fresh"})
    assert "RETRY_CONFLICT" in lifecycle.handle_hook(root, "PreToolUse", attempt("stale", task_name=first["task_name"]))
    recovery = codex_adapter.task_recovery(root, OWNER)
    assert recovery["next_dispatch"]["candidate"] == "fresh" and len(recovery["dispatch_retries"]) == 2
    updated(root, attempt("fresh"))
    assert _recover(root)[0]["candidate"] == "fresh"
    source = root / "cancel.json"
    source.write_text(json.dumps({"cancel_next_dispatch": {"reason": "ambiguous"}}), encoding="utf-8")
    with pytest.raises(ValueError, match="multiple retries"):
        codex_adapter.task_evidence_register(root, "controller", core._load_state(root)["revision"], str(source), OWNER)
    source.write_text(json.dumps({"cancel_next_dispatch": {"reason": "drop", "task_name": second["task_name"]}}))
    result = codex_adapter.task_evidence_register(root, "controller", core._load_state(root)["revision"], str(source), OWNER)
    assert result["cancelled_next_dispatch"] == second
    remaining, = codex_adapter.task_recovery(root, OWNER)["dispatch_retries"]
    assert remaining["package_id"] == first["package_id"] and remaining["task_name"] != first["task_name"]


def test_existing_released_selection_recovered_without_mutating_ledger(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "facts"})

    def legacy(ledger):
        selection = ledger["next_evidence_dispatch"]
        selection.pop("package_id")
        selection["retry_workstream"] = None

    old_code_write(root, legacy)
    path = lifecycle._lifecycle_path(root, task_id)
    before = path.read_bytes()
    retry, = codex_adapter.task_recovery(root, OWNER)["dispatch_retries"]
    assert path.read_bytes() == before
    updated(root, attempt("legacy", task_name=retry["task_name"]))
    assert _recover(root)[0]["package_id"] == retry["package_id"]

def test_owner_delta_filters_before_truncating_and_compact_restores_available_retries(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    known = set()
    ordinary = _event(tool_name="Bash", tool_response="ok")
    for index in range(4):
        register(root, {"work": "facts"})
        updated(root, attempt("package_" + str(index)))
        _dispose(root, task_id, _recover(root)[0])
        assert "dispatch_retries" not in lifecycle.handle_hook(root, "PostToolUse", {**ordinary, "readonly": True})
        _, packet = _packet(lifecycle.handle_hook(root, "PostToolUse", ordinary))
        retry, = packet["dispatch_retries"]
        assert retry["task_name"] not in known
        known.add(retry["task_name"])
    assert packet["dispatch_retries_total"] == 4
    _, packet = _packet(lifecycle.handle_hook(root, "SessionStart", _event(source="compact", cwd=str(root))))
    assert len(packet["dispatch_retries"]) == 3 and packet["dispatch_retries_total"] == 4
    assert {row["task_name"] for row in codex_adapter.task_recovery(root, OWNER)["dispatch_retries"]} == known
    assert "dispatch_retries" not in lifecycle.handle_hook(root, "PostToolUse", ordinary)
