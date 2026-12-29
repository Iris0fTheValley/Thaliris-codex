"""Exercise selected evidence on the child's own hook, without personal prompts."""
import json

import pytest

from thaliris import core
from thaliris_codex import lifecycle, work_prompts
from tests.test_dispatch_by_work import register
from tests.test_evidence_continuity_adapter import (
    _event, _identity, _opaque_request, _register_requirement, _selected_message, evidence_task,
)
from tests.test_native_spawn_identity import ledger
from tests.test_verification_first_adapter import _claim, _claims, _stop
from tests.test_work_prompts import read


def packet(raw, event):
    output = json.loads(raw)["hookSpecificOutput"]
    assert set(output) == {"hookEventName", "additionalContext"}
    assert output["hookEventName"] == event
    instruction, data = output["additionalContext"].splitlines()
    assert instruction == "Bound handoff. Use only these requirement_refs for typed claims."
    return json.loads(data)


@pytest.mark.parametrize("delivery", ["SubagentStart", "PreToolUse", "PostToolUse", "SessionStart"])
def test_opaque_selection_delivered_only_to_exact_child(evidence_task, delivery, monkeypatch):
    root, task_id = evidence_task
    assert not work_prompts.available()
    refs = ["R2", "R1"]
    result = register(root, {"work": "review", "requirement_refs": refs},
                      requirements=[{"id": ref, "workchain_ref": "private-" + ref} for ref in [*refs, "R3"]])
    request = _opaque_request("reviewer")
    child = _identity("reviewer", "recipient")
    assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", request)
    pending = ledger(root, task_id)["pending_authorized_spawn"]
    expected = {"handoff_id": pending["handoff_id"], "candidate": "C1", "requirement_refs": refs,
                "package_id": result["dispatch_hint"]["package_id"], "work": "review"}
    if delivery != "SubagentStart":
        assert not lifecycle.handle_hook(root, "SubagentStart", child)
    parent = lifecycle.handle_hook(root, "PostToolUse", {
        **request, "tool_response": {"agent_id": "recipient", "nickname": None}})
    assert "Bound handoff." not in parent
    assert "Bound handoff." not in lifecycle.handle_hook(root, "SessionStart", _event(source="compact"))
    if delivery in {"PreToolUse", "PostToolUse"}:
        for invalid in ({"agent_id": "other"}, {"turn_id": None}, {"session_id": "other"},
                        {"agent_type": "thaliris-implementer"}, {"fenced": True}):
            assert "Bound handoff." not in lifecycle.handle_hook(root, delivery, read({**child, **invalid}))
        denied = lifecycle.handle_hook(root, "PreToolUse", {
            **child, "tool_name": "Bash", "tool_input": {"command": "Set-Content a b"}})
        assert "READONLY" in denied and "Bound handoff." not in denied
    compact = {**child, "source": "compact"}
    payload = {"SubagentStart": child, "SessionStart": compact}.get(delivery, read(child))
    delivered = packet(lifecycle.handle_hook(root, delivery, payload), delivery)
    assert delivered == expected
    assert packet(lifecycle.handle_hook(root, "SessionStart", compact), "SessionStart") == expected
    with monkeypatch.context() as patch:
        patch.setattr(lifecycle, "_child_work_output", lambda *_: pytest.fail("repeated child delivery"))
        for event in ("PreToolUse", "PostToolUse"):
            assert not lifecycle.handle_hook(root, event, read(child))
    claim = _claim("supports", "Verified exact selection.", delivered["requirement_refs"][0])
    lifecycle.handle_hook(root, "SubagentStop", _stop(child, _claims(claim)))
    lifecycle._reconcile_lifecycle_post_tool(root, _event(tool_name="wait_agent", tool_input={"targets": ["recipient"]},
        tool_response={"status": {"recipient": {"completed": _claims(claim)}}, "timed_out": False}), "wait_agent")
    handoff = core._load_state(root)["evidence_continuity"]["handoffs"][-1]
    assert handoff["id"] == delivered["handoff_id"]
    assert handoff["claims"]["supports"][0]["requirement"] == "R2"
    assert not lifecycle.handle_hook(root, "SessionStart", compact)


@pytest.mark.parametrize("selected", [True, False])
def test_legacy_spawn_never_fabricates_a_package_or_selection(evidence_task, selected):
    root, task_id = evidence_task
    _register_requirement(root)
    request = _opaque_request(message=_selected_message() if selected else "R1")
    assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", request)
    lifecycle.handle_hook(root, "PostToolUse", {
        **request, "tool_response": {"agent_id": "recipient", "nickname": None}})
    raw = lifecycle.handle_hook(root, "SubagentStart", _identity("implementer", "recipient"))
    if selected:
        assert packet(raw, "SubagentStart") == {
            "handoff_id": ledger(root, task_id)["children"][-1]["handoff_id"],
            "candidate": "candidate-current", "requirement_refs": ["R1"]}
    else:
        assert not raw


def test_late_lookup_reads_archived_handoff_without_rehydrating(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    state = core._load_state(root)
    lifecycle._register_spawn_evidence(state, "H1", "reviewer", _selected_message(), None)
    keep = core._hot_keep(state)
    keep["handoffs"].remove("H1")
    archived, segment = core._evict_settled(state, keep)
    core._write_archive_segment(root, task_id, segment)
    text = lifecycle._child_evidence_context(archived, {"handoff_id": "H1"})
    assert json.loads(text.splitlines()[-1]) == {
        "handoff_id": "H1", "candidate": "candidate-current", "requirement_refs": ["R1"]}
    assert not archived["evidence_continuity"]["handoffs"]
