"""Reuse declared checks through the existing native handoff and evidence command."""
import json
import shlex

import pytest

from thaliris import core
from thaliris_codex import cli, dispatch, lifecycle
from tests.test_dispatch_by_work import register
from tests.test_evidence_continuity_adapter import _identity, _opaque_request, evidence_task
from tests.test_native_spawn_identity import ledger
from tests.test_verification_first_adapter import _check, _declare
from tests.test_work_prompts import read


@pytest.mark.parametrize("work,delivery", [
    ("implement", "SubagentStart"), ("design", "PreToolUse"), ("verify", "PostToolUse"),
])
def test_optional_checks_reach_bound_owner_and_run_as_that_handoff(
        evidence_task, capsys, monkeypatch, work, delivery):
    root, task_id = evidence_task
    role = dispatch.WORK_ROLES[work]
    selection = register(root, {"work": work, "requirement_refs": ["R2", "R1"]},
                         requirements=[{"id": ref, "workchain_ref": "private-" + ref}
                                       for ref in ("R1", "R2", "R3")])
    checks = [_check("unrelated", ("R3",)), _check("mixed", ("R1", "R3")),
              _check("-smoke"), _check("pair", ("R1", "R2")), _check("second", ("R2",))]
    code, result = _declare(root, task_id, capsys, {"checks": checks})
    assert code == 0, result
    request = _opaque_request(role)
    child = {**_identity(role, "recipient"), "readonly": work == "verify"}
    assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", request)
    if delivery != "SubagentStart":
        assert not lifecycle.handle_hook(root, "SubagentStart", child)
    lifecycle.handle_hook(root, "PostToolUse", {
        **request, "tool_response": {"agent_id": "recipient", "nickname": None}})
    if delivery != "SubagentStart":
        assert "optional_checks" not in lifecycle.handle_hook(root, delivery, read({**child, "fenced": True}))
    raw = lifecycle.handle_hook(root, delivery, child if delivery == "SubagentStart" else read(child))
    context = json.loads(raw)["hookSpecificOutput"]["additionalContext"]
    instruction, data = context.splitlines()
    assert instruction == ("Bound handoff. Use only these requirement_refs for typed claims. "
                           "Optional checks use task-verify --check=<id>.")
    handoff_id = ledger(root, task_id)["children"][-1]["handoff_id"]
    assert json.loads(data) == {
        "handoff_id": handoff_id, "candidate": "C1", "requirement_refs": ["R2", "R1"],
        "work": work, "package_id": selection["dispatch_hint"]["package_id"],
        "optional_checks": ["-smoke", "pair", "second"],
    }
    assert not lifecycle.handle_hook(root, "PreToolUse", read(child))

    # Exercise the emitted spelling (including a legal dash-leading ID) without identity flags.
    binary = root / "thaliris-run.cmd"
    binary.touch()
    monkeypatch.setattr(lifecycle, "_trusted_installed_runner", lambda trusted: binary)
    suffix = instruction.split("Optional checks use ")[1].removesuffix(".").replace("<id>", "-smoke")
    command = f"& '{binary}' --root '{root}' {suffix}"
    raw = lifecycle.handle_hook(root, "PreToolUse", {
        **child, "tool_name": "exec_command", "tool_input": {"cmd": command, "shell": "powershell"}})
    updated = json.loads(raw)["hookSpecificOutput"]["updatedInput"]["cmd"]
    tokens = [token.strip("'") for token in shlex.split(updated, posix=False)]
    capsys.readouterr()
    assert cli.main(tokens[2:]) == 0
    result = json.loads(capsys.readouterr().out)["result"]
    assert result["status"] == "green"
    assert core.task_get(root, result["id"])["object"]["observed_by"] == "handoff:" + handoff_id
    compact = lifecycle.handle_hook(root, "SessionStart", {**child, "source": "compact"})
    assert json.loads(compact)["hookSpecificOutput"]["additionalContext"] == context


def test_projection_is_bounded_and_does_not_expand_other_handoffs(evidence_task):
    root, task_id = evidence_task
    register(root, {"work": "implement"}, requirements=[{"id": "R1", "workchain_ref": "private"}])
    request = _opaque_request()
    assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", request)
    lifecycle.handle_hook(root, "PostToolUse", {
        **request, "tool_response": {"agent_id": "recipient", "nickname": None}})
    raw = lifecycle.handle_hook(root, "SubagentStart", _identity("implementer", "recipient"))
    child = ledger(root, task_id)["children"][-1]
    state = core._load_state(root)
    base = json.loads(raw)["hookSpecificOutput"]["additionalContext"]
    assert "task-verify" not in base and "optional_checks" not in base
    state["checks"] = [_check("mixed", ("R1", "R3")), _check("empty", ())]
    assert lifecycle._child_evidence_context(state, child) == base
    state["checks"] = [_check(str(i).zfill(core.CHECK_ID_MAX)) for i in range(core.CHECKS_MAX)]
    projected = lifecycle._child_evidence_context(state, child)
    assert len(projected) - len(base) <= 200
    assert json.loads(projected.splitlines()[1])["optional_checks"] == [c["id"] for c in state["checks"][:3]]
    for other in ({"external": {"handoff_id": "other"}}, {"work": "operate"},
                  {"role": "reviewer", "work": "review"}, {"role": "verifier"}, {"work": None}):
        context = lifecycle._child_evidence_context(state, {**child, **other})
        assert "task-verify" not in context and "optional_checks" not in context
    state["evidence_continuity"]["handoffs"][-1]["parent_handoff_id"] = "another"
    assert not lifecycle._child_evidence_context(state, child)
