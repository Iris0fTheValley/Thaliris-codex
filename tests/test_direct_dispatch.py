"""A fresh Controller selection and reservation in one native call."""
import io
import json
import sys

import pytest

from thaliris import core, recovery
from thaliris_codex import cli, codex_adapter, codex_app_server, dispatch, lifecycle, task_authority
from tests.test_dispatch_by_work import register, updated
from tests.test_dispatch_retry import attempt
from tests.test_evidence_continuity_adapter import (
    _event, _identity, _opaque_request, _protected_evidence_bytes, _register_requirement,
    _selected_message, _spawn, evidence_task,
)
from tests.test_execution_constraint import constrained, spawn
from tests.test_native_dependency_recovery import OWNER, _dispose, _recover
from tests.test_native_spawn_identity import CALL, CHILD, THREAD, TURN, NativeReader, activity, ledger
from tests.test_parallel_dispatch import parallel, request, reservations
from tests.test_repair_feedback import _report
from tests.test_verification_first_adapter import _claim, typed_task
from tests.test_work_prompts import check_output, config, read


def deny(root, event, reason):
    task = core.selected_task(root)
    before = _protected_evidence_bytes(root, task)
    inbox = recovery.inbox_pending(root, task)
    raw = lifecycle.handle_hook(root, "PreToolUse", event)
    assert "deny" in raw and reason in raw, raw
    assert _protected_evidence_bytes(root, task) == before
    assert recovery.inbox_pending(root, task) == inbox
    return raw


def test_hook_cli_reserves_without_a_selection_command(evidence_task, monkeypatch, capsys):
    root, task = evidence_task
    _register_requirement(root)
    monkeypatch.chdir(root)
    event = {**attempt(CALL, task_name="th__screen__scan__r1"), "hook_event_name": "PreToolUse",
             "cwd": str(root), "permission_mode": "default", "transcript_path": None}
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(event).encode())))
    assert cli.main(["audit-hook", "PreToolUse", "--managed-hook-abi", lifecycle.MANAGED_HOOK_ABI]) == 0
    output = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert output["updatedInput"] == {**event["tool_input"], "model": "gpt-6-luna", "reasoning_effort": "high"}
    assert ledger(root, task)["pending_authorized_spawn"]["parallel_readonly"]


def test_one_call_matches_registered_selection_and_preserves_independent_retry(typed_task):
    root, task = typed_task
    initial = core._load_state(root)["revision"]
    selected = {"work": "screen", "candidate": "pass_a", "requirement_refs": ["R2", "R1"]}
    registered = register(root, selected)
    route = updated(root, attempt("first"))
    original = ledger(root, task)["pending_authorized_spawn"]
    assert core._load_state(root)["revision"] == initial + 2
    _dispose(root, task, _recover(root)[0])
    retry, = codex_adapter.task_recovery(root, OWNER)["dispatch_retries"]
    assert retry["package_id"] == registered["dispatch_hint"]["package_id"]
    before = core._load_state(root)["revision"]
    direct = attempt("second", task_name="th__screen__pass_a__r2__r1")
    routed = updated(root, direct)
    assert routed == {**direct["tool_input"], **{key: route[key] for key in ("model", "reasoning_effort")}}
    assert core._load_state(root)["revision"] == before + 1
    state = ledger(root, task)
    fresh = state["pending_authorized_spawn"]
    assert "next_evidence_dispatch" not in state and set(fresh) == set(original)
    assert fresh["parallel_readonly"] and fresh["preselected"]
    assert dispatch.valid_package_id(fresh["package_id"]) and fresh["package_id"] != original["package_id"]
    assert fresh["handoff_id"] != original["handoff_id"]
    for key in ("role", "work", "expected_agent_type", "expected_route", "depth", "parent_role", "session_id_hash"):
        assert fresh[key] == original[key]
    handoff = core.task_get(root, fresh["handoff_id"])["object"]
    assert (handoff["candidate"], handoff["requirement_refs"]) == ("pass_a", ["R2", "R1"])
    assert codex_adapter.task_recovery(root, OWNER)["dispatch_retries"] == [retry]
    _dispose(root, task, _recover(root)[0])
    retries = codex_adapter.task_recovery(root, OWNER)["dispatch_retries"]
    second, = [item for item in retries if item != retry]
    assert second["package_id"] == fresh["package_id"]
    updated(root, attempt("third", task_name=second["task_name"]))
    assert ledger(root, task)["pending_authorized_spawn"]["package_id"] == fresh["package_id"]
    assert codex_adapter.task_recovery(root, OWNER)["dispatch_retries"] == [retry]


def test_opaque_direct_requires_exact_native_identity_for_bound_work(evidence_task, config, monkeypatch):
    root, task = evidence_task
    _register_requirement(root)
    name = "th__facts__source__r1"
    event = attempt(CALL, task_name=name)
    assert updated(root, event)["model"] == "gpt-6.2-sol"
    child = _identity("investigator", CHILD)
    pending = ledger(root, task)["pending_authorized_spawn"]
    assert not lifecycle.handle_hook(root, "SubagentStart", child)
    reader = NativeReader([{"data": [activity(agentPath="/root/" + name)]}])
    monkeypatch.setattr(codex_app_server, "_native_lifecycle_client", lambda _home: reader)
    native = codex_app_server.native_spawn_identity
    monkeypatch.setattr(codex_app_server, "native_spawn_identity", lambda home, payload, name, **kwargs:
        native(home, {**payload, "session_id": THREAD, "turn_id": TURN}, name, **kwargs))
    lifecycle.handle_hook(root, "PostToolUse", {**event, "tool_response": {"task_name": "/root/" + name}})
    deny(root, attempt("a-different-call", task_name=name), "name already used")
    result = check_output(lifecycle.handle_hook(root, "PreToolUse", read(child)), "PreToolUse", "facts")
    packet = json.loads(result["additionalContext"].splitlines()[1])
    assert packet["candidate"] == "source" and packet["requirement_refs"] == ["R1"]
    assert packet["package_id"] == pending["package_id"] and packet["handoff_id"] == pending["handoff_id"]


def test_ambiguous_unknown_malformed_and_pending_are_atomic(evidence_task):
    root, task = evidence_task
    direct = attempt(CALL, task_name="th__facts__fresh__r1")
    deny(root, direct, "registered refs")
    _register_requirement(root)
    for name in ("th__", "th__facts__fresh", "th__facts____r1", "th__facts__Fresh__r1",
                 "th__facts__fresh__r1__r1", "th__facts__fresh__r2", "th__facts__fresh__r1__",
                 "th__missing__fresh__r1", "th__facts__" + "a" * 256 + "__r1"):
        deny(root, attempt(CALL, task_name=name), "DIRECT_DISPATCH")
    deny(root, _opaque_request("investigator", task_name="th__facts__fresh__r1",
                               message=_selected_message("other")), "UNAVAILABLE")
    register(root, {"work": "facts"}, requirements=[{"id": "r1", "workchain_ref": "distinct"}])
    deny(root, direct, "DISPATCH_PENDING")
    updated(root, attempt("th_ordinary_name"))
    deny(root, direct, "DISPATCH_PENDING")
    _dispose(root, task, _recover(root)[0])
    assert not dispatch.direct_available(core._load_state(root))
    deny(root, direct, "uniquely matched")


def test_offer_and_selection_use_the_same_set_of_encodable_refs():
    data = {"requirements": [{"id": label} for label in ("A", "a", "two-words", "K")]}
    state = {"evidence_continuity": data}
    assert not dispatch.direct_available(state)
    data["requirements"].append({"id": "B_2"})
    assert dispatch.direct_available(state)
    assert dispatch.direct_selection("th__facts__test__b_2", state)["requirement_refs"] == ["B_2"]
    for ambiguous in ("a", "k"):
        with pytest.raises(ValueError, match="uniquely matched"):
            dispatch.direct_selection("th__facts__test__" + ambiguous, state)


def test_must_not_fall_back_to_unmanaged_or_weaker_routes(evidence_task):
    root, task = evidence_task
    _register_requirement(root)
    name = "th__design__candidate__r1"
    event = _opaque_request("focused-implementer", task_name=name)
    deny(root, {**event, "session_id": "unassociated"}, "DIRECT_DISPATCH")
    for change, code in [({"readonly": True}, "READONLY"), ({"fenced": True}, "FENCED"),
                         ({"agentId": "child"}, "DIRECT_DISPATCH"), ({"agentType": "child"}, "DIRECT_DISPATCH"),
                         (_identity("implementer", "child"), "BOUND_ROLE_SESSION_REQUIRED")]:
        deny(root, {**event, **change}, code)
    for override, code in [
        ({"fork_turns": "all"}, "ISOLATION_REQUIRED"), ({"agent_type": "worker"}, "DIRECT_DISPATCH"),
        ({"agent_type": "thaliris-implementer"}, "DIRECT_DISPATCH"),
        ({"agent_type": "thaliris-focused-implementer-astra-medium"}, "DIRECT_DISPATCH"),
        ({"reasoning_effort": "medium"}, "DESIGN_ROUTE_CONFLICT"),
    ]:
        deny(root, {**event, "tool_input": {**event["tool_input"], **override}}, code)
    assert updated(root, event)["model"] == "gpt-6.3-astra"


def test_direct_cannot_override_controller_responsibility_or_ownership(evidence_task):
    root, task = evidence_task
    _register_requirement(root)
    lifecycle._write_session_association(root, task, lifecycle._identity_hash("other"))
    event = _opaque_request(task_name="th__operate__tab__r1")
    deny(root, {**event, "session_id": "other"}, "DIRECT_DISPATCH")
    anchor = task_authority.read(root)
    for mode, reason in (("controller-direct", "CONTROLLER_DIRECT_TASK"), ("single-agent", "SINGLE_AGENT_TASK")):
        anchor["contract"]["execution_mode"] = mode
        task_authority.write(root, anchor)
        deny(root, event, reason)


def test_late_counterevidence_requires_the_selection_receipt(typed_task):
    root, task = typed_task
    reviewer, _ = _spawn(root, "reviewer", "peer", marker=_selected_message("candidate"))
    event = _opaque_request(task_name="th__implement__candidate__r1")
    _report(root, reviewer, _claim("contradicts", "Private counterexample"))
    raw = deny(root, event, "prior_feedback")
    assert "Private counterexample" not in raw and "task-evidence-register" in raw
    result = register(root, {"work": "implement", "candidate": "candidate"})
    assert "Private counterexample" in str(result["dispatch_hint"]["prior_feedback"])
    updated(root, _opaque_request())


def test_candidate_case_cannot_bypass_feedback_or_guess_archived_spelling(typed_task):
    root, task = typed_task
    reviewer, _ = _spawn(root, "reviewer", "peer", marker=_selected_message("Direct"))
    _report(root, reviewer, _claim("contradicts", "Counterexample"))
    deny(root, _opaque_request(task_name="th__implement__direct__r1"), "differs only by case")
    state = core._load_state(root)
    name = "th__implement__unrelated__r1"
    assert dispatch.direct_selection(name, state)["candidate"] == "unrelated"
    with pytest.raises(ValueError, match="archived"):
        dispatch.direct_selection(name, {**state, "archive": [{"ids": {"judgments": "opaque"}}]})
    result = register(root, {"work": "implement", "candidate": "Direct"})
    assert "Counterexample" in str(result["dispatch_hint"]["prior_feedback"])


def test_frozen_constraint_still_applies(constrained):
    root, _ = constrained
    _register_requirement(root)
    deny(root, spawn("focused-implementer", task_name="th__design__code__r1"), "DESIGN_ROUTE_CONFLICT")
    deny(root, spawn("investigator", task_name="th__facts__source__r1", model="gpt-6-luna"), "EXECUTION_CONSTRAINT")


def test_parallel_direct_needs_write_stream_and_cannot_skip_pending_selection(parallel):
    root = parallel
    _register_requirement(root)
    name = "th__implement__code__r1"
    deny(root, request(task_name=name), "WORKSTREAM_REQUIRED")
    updated(root, request(task_name=name, workstream="ws-a"))
    pending, = reservations(root)
    assert pending["workstream_id"] == "ws-a" and pending["work"] == "implement"
    deny(root, request(task_name="th__implement__other__r1", workstream="ws-b"), "DISPATCH_PENDING")


def test_running_hook_offers_inline_selection_at_registration_and_reentry(evidence_task):
    root, task = evidence_task
    message = _event(tool_name="Bash", tool_input={"command":
        f'thaliris --root "{root}" --task-id {task} task-evidence-register --role controller '
        '--base-revision 1 --input requirement.json'}, tool_response={"exit_code": 0})
    offer = "task_name=th__work__candidate__ref"
    assert offer not in lifecycle.handle_hook(root, "PostToolUse", message)
    _register_requirement(root)
    assert offer in lifecycle.handle_hook(root, "PostToolUse", message)
    assert offer not in lifecycle.handle_hook(root, "PostToolUse", _event(tool_name="Bash", tool_response="other"))
    assert offer not in lifecycle.handle_hook(root, "PostToolUse", {**message, "session_id": "other"})
    for source in ("resume", "compact"):
        assert offer in lifecycle.handle_hook(root, "SessionStart", _event(source=source))
        assert offer not in lifecycle.handle_hook(root, "SessionStart", _event(source=source, readonly=True))
    register(root, {"work": "facts"})
    child, _ = _spawn(root, "investigator", "source")
    assert offer not in lifecycle.handle_hook(root, "PostToolUse", message)
    assert offer not in lifecycle.handle_hook(root, "SessionStart", {**child, "source": "compact"})


def test_unmanaged_task_name_does_not_reserve_the_prefix(tmp_path):
    request = _opaque_request("investigator", task_name="th__old_name")
    request["tool_input"]["agent_type"] = "worker"
    assert "DIRECT_DISPATCH" not in lifecycle.handle_hook(tmp_path, "PreToolUse", request)
