"""Check both orders of the native callbacks and the owner's recovery surface."""
import json

import pytest

from thaliris_codex import lifecycle, work_prompts
from tests.test_evidence_continuity_adapter import _event, evidence_task
from tests.test_native_spawn_identity import ledger
from tests.test_verification_first_adapter import _stop
from tests.test_work_prompts import check_output, config, correlate, read, reserve


def test_spawn_confirmed_before_start_returns_needs_no_tool(evidence_task, config, monkeypatch):
    root, task_id = evidence_task
    request, child = reserve(root, "review")
    record = lifecycle._record_subagent_start

    def interleaved(root, payload):
        bound = record(root, payload)
        assert not bound
        correlate(root, request)
        return bound

    monkeypatch.setattr(lifecycle, "_record_subagent_start", interleaved)
    check_output(lifecycle.handle_hook(root, "SubagentStart", child), "SubagentStart", "review")
    assert "work_prompt_pending" not in ledger(root, task_id)["children"][-1]
    assert not lifecycle.handle_hook(root, "PreToolUse", read(child))


@pytest.mark.parametrize("event,fields", [
    ("SessionStart", {"source": source}) for source in ("startup", "clear", "resume")
] + [("UserPromptSubmit", {"prompt": "continue"})])
def test_pending_delivery_on_first_identified_child_event(evidence_task, config, event, fields):
    root, _ = evidence_task
    request, child = reserve(root, "review")
    assert not lifecycle.handle_hook(root, "SubagentStart", child)
    correlate(root, request)
    payload = {**child, **fields}
    for invalid in ({"agent_id": "other"}, {"turn_id": None}, {"session_id": "other"},
                    {"agent_type": "thaliris-implementer"}, {"fenced": True}):
        assert "[private/" not in lifecycle.handle_hook(root, event, {**payload, **invalid})
    output = check_output(lifecycle.handle_hook(root, event, payload), event, "review")
    assert "requirement_refs" in output["additionalContext"]
    assert not lifecycle.handle_hook(root, event, payload)
    assert not lifecycle.handle_hook(root, "PreToolUse", read(child))


def test_zero_event_child_cannot_recover_through_stop_or_owner(evidence_task, config):
    root, _ = evidence_task
    request, child = reserve(root, "review")
    assert not lifecycle.handle_hook(root, "SubagentStart", child)
    correlate(root, request)
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, "done"))
    assert not lifecycle.handle_hook(root, "UserPromptSubmit", {**child, "prompt": "continue"})
    assert not lifecycle.handle_hook(root, "SessionStart", {**child, "source": "compact"})
    assert "[private/" not in lifecycle.handle_hook(root, "SessionStart", _event(source="resume"))


def test_owner_notice_only_at_managed_entry_and_recovery(evidence_task, monkeypatch):
    root, task_id = evidence_task
    lifecycle._write_session_association(root, task_id, lifecycle._identity_hash("other"))
    calls = []
    notice = "Check personal work-prompts.json."
    monkeypatch.setattr(work_prompts, "owner_notice", lambda root: calls.append(root) or notice)
    for event, fields in [
        ("SessionStart", {"source": "resume"}), ("SessionStart", {"source": "compact"}),
        *(("PostToolUse", {"tool_name": "Bash", "tool_input": {
            "command": f"thaliris --root '{root}' {operation}"}})
          for operation in ("codex-bootstrap", "task-start goal")),
    ]:
        for invalid in ({"agent_id": "child"}, {"agentType": "worker"}, {"session_id": "other"},
                        {"readonly": True}, {"fenced": True}):
            assert notice not in lifecycle.handle_hook(root, event, _event(**fields, **invalid))
        output = json.loads(lifecycle.handle_hook(root, event, _event(**fields)))["hookSpecificOutput"]
        assert output["hookEventName"] == event
        assert output["additionalContext"].count(notice) == 1
        assert notice not in lifecycle.handle_hook(root, "UserPromptSubmit", _event(prompt="continue"))
        assert notice not in lifecycle.handle_hook(root, "PostToolUse", read(_event()))
    assert calls == [root] * 4
