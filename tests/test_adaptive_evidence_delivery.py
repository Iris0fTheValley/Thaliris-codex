"""Adaptive counters and the per-session evidence cursor, in private fixture tasks."""
import json
import uuid

from thaliris import core, recovery
from thaliris_codex import cli, lifecycle, recovery_context
from tests.test_evidence_continuity_adapter import _event, _selected_message, _spawn
from tests.test_verification_first_adapter import (
    FAILING, OWNER_HASH, _check, _claim, _claims, _complete, _declare, _local_fact, _packet, _register, _revision, _run, _stop,
    adaptive_task,
)


def _output(root, response="next"):
    return lifecycle.handle_hook(root, "PostToolUse", _event(tool_name="Bash", tool_response=response))


def test_adaptive_diagnostic_changes_do_not_repeat_standing_advisories(adaptive_task, capsys):
    root, task_id = adaptive_task
    _register(root, task_id, capsys, {"id": "R1", "workchain_ref": "opaque"})
    _, first = _packet(_output(root, "x" * 120_004))
    assert [item["code"] for item in first["Advisories"]["items"]] == [
        "JUDGMENT_ONLY_REQUIREMENT", "CONTROLLER_TOOL_OUTPUT"]

    def changed_packet():
        context, packet = _packet(_output(root))
        assert "Advisories" not in context
        assert packet["task_revision"] == _revision(root)
        assert not _output(root)
        return packet

    for index, polarity in enumerate(("contradicts", "unknown"), 1):
        child, _ = _spawn(root, "investigator", f"change-{index}", marker=_selected_message("C1"))
        message = _claims(_claim(polarity, "Review the boundary."))
        assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, message))
        _complete(root, child, message)
        packet = changed_packet()
        assert packet["Claims"]["handoffs_ingested"] == index
        assert packet["unincorporated"][0]["claim"]["polarity"] == polarity
    assert _declare(root, task_id, capsys, _check(command=FAILING))[0] == 0
    for _ in range(2):
        assert _run(root, task_id, capsys, "task-verify", "--role", "controller", "--check", "C1",
                    "--controller-session-id-hash", OWNER_HASH)[0] == 0
        rerun = changed_packet()
        assert rerun["Verification"]["red"] == 1 and "Claims" not in rerun
    child, handoff = _spawn(root, "investigator", "missing", marker=_selected_message("C1"))
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, "No claim block here."))
    _complete(root, child, "No claim block here.")
    missing = changed_packet()
    assert handoff in missing["Claims"]["without_typed_claims"]["ids"]
    assert "Verification" not in missing
    _register(root, task_id, capsys, {"id": "R2", "workchain_ref": "another"})
    context, updated = _packet(_output(root))
    assert updated["Advisories"]["items"][0]["requirements"] == ["R1", "R2"]
    assert "Verification" not in context and "Claims" not in context
    assert not _output(root)

    # After compaction, all three standings are needed in the new context.
    _, recovered = _packet(lifecycle.handle_hook(root, "SessionStart", _event(source="compact")))
    assert recovered["Verification"]["red"] == 1
    assert handoff in recovered["Claims"]["without_typed_claims"]["ids"]
    assert recovered["Advisories"]["items"][0]["requirements"] == ["R1", "R2"]
    assert not _output(root)


def test_adaptive_green_rerun_remains_visible_with_no_other_evidence(adaptive_task, capsys):
    root, task_id = adaptive_task
    _register(root, task_id, capsys, {"id": "R1", "workchain_ref": "opaque"})
    assert _declare(root, task_id, capsys, _check())[0] == 0
    assert "JUDGMENT_ONLY_REQUIREMENT" in _output(root)
    for _ in range(2):
        assert _run(root, task_id, capsys, "task-verify", "--role", "controller", "--check", "C1",
                    "--controller-session-id-hash", OWNER_HASH)[0] == 0
        context, packet = _packet(_output(root))
        assert packet["Verification"]["green"] == 1 and "Advisories" not in context
        assert not _output(root)


def test_handoff_and_inbox_diagnostics_change_independently(tmp_path):
    state = {"task_id": str(uuid.uuid4()), "revision": 7, "status": "ACTIVE", "verification_results": []}

    def deliver(handoff, inbox, *, reset=False):
        packet = {"unassociated_handoffs_total": 1, "unassociated_handoffs": [{"handoff_id": handoff}],
                  "inbox_pending": inbox}
        recovery_context.delivery_delta(tmp_path, state, OWNER_HASH, packet, {}, reset=reset)
        return packet

    pending = {"refs": ["entry"], "total": 1}
    unknown = {"status": "UNKNOWN"}
    first = deliver("a", pending)
    assert first["unassociated_handoffs"] and first["inbox_pending"] == pending
    changed = deliver("a", unknown)
    assert "unassociated_handoffs" not in changed and changed["inbox_pending"] == unknown
    changed = deliver("b", unknown)
    assert changed["unassociated_handoffs"] == [{"handoff_id": "b"}] and "inbox_pending" not in changed
    recovered = deliver("b", unknown, reset=True)
    assert recovered["unassociated_handoffs"] and recovered["inbox_pending"] == unknown


def test_counter_filter_keeps_other_diagnostic_changes(tmp_path):
    state = {"task_id": str(uuid.uuid4()), "revision": 29, "status": "ACTIVE", "verification_results": []}

    def deliver(count, other=1, **extra):
        warning = {"code": "CONTROLLER_TOOL_OUTPUT", "threshold": 30_000, "tokens": count, **extra}
        lines = {"Advisories": {"blocking": False, "items": [warning, {"code": "OTHER", "tokens": other}]}}
        packet = {"task_revision": state["revision"], "unassociated_handoffs_total": 0, "unassociated_handoffs": []}
        changed = recovery_context.delivery_delta(tmp_path, state, OWNER_HASH, packet, lines, reset=False)
        assert "cursor_status" not in packet and "revision_changed" not in packet
        return changed

    assert deliver(30_001)
    assert not deliver(31_600)
    assert deliver(31_601, other=2)
    assert deliver(31_602, other=2, detail="new diagnostic")
    assert not deliver(31_603, other=2, detail="new diagnostic")
    state["verification_results"].append({"id": "new-result-same-standing"})
    assert deliver(31_604, other=2, detail="new diagnostic")


def test_adaptive_output_warns_on_crossing_and_rearms_after_clear(adaptive_task, monkeypatch):
    root, task_id = adaptive_task
    limit = core.advisory_thresholds(root)["controller_tool_output_tokens"]
    assert not _output(root, "x" * (4 * limit))
    context, first = _packet(_output(root))
    assert "Delegate broad reads and tests" in context and "No task-mode change needed" in context
    warning = {"code": "CONTROLLER_TOOL_OUTPUT", "tokens": limit + 1, "threshold": limit}
    assert first["Advisories"]["items"] == [warning]
    cursor = recovery._task_file(root, task_id, f"evidence-cursors/{OWNER_HASH}.json")
    original = cursor.read_bytes()
    for result in ("a", {"result": "more"}, "x" * 400_000):
        assert not _output(root, result)
    assert cursor.read_bytes() == original
    count = core.lane_counters(root, task_id)["controller_tool_output_tokens"]
    assert count > 100_000
    status = cli._task_status(root, suppress_protocol_notice=True)
    assert status["Advisories"]["items"] == [{**warning, "tokens": count}]

    thresholds = {**core.advisory_thresholds(root), "controller_tool_output_tokens": limit + 5}
    monkeypatch.setattr(core, "advisory_thresholds", lambda root: thresholds)
    _, updated = _packet(_output(root))
    assert updated["Advisories"]["items"] == [{**warning, "threshold": limit + 5, "tokens": count + 1}]
    assert not _output(root)
    core.task_lane_counter(root, set_to=limit + 4)
    assert not _output(root)
    _, again = _packet(_output(root))
    assert again["Advisories"]["items"][0]["tokens"] == limit + 6
    assert not _output(root)


def test_adaptive_revision_only_refresh_and_compaction(adaptive_task, capsys):
    root, task_id = adaptive_task
    _, initial = _packet(_output(root, "x" * 120_004))
    assert _run(root, task_id, capsys, "task-update", "--role", "controller",
                "--base-revision", str(initial["task_revision"]), "--json",
                json.dumps({"active_work": ["review the changes"]}))[0] == 0
    current = _revision(root)
    assert current > initial["task_revision"]
    refresh = json.loads(_output(root))["hookSpecificOutput"]["additionalContext"]
    assert refresh == f"Current task revision {current} (next --base-revision)."
    assert not _output(root)
    compact = lifecycle.handle_hook(root, "SessionStart", _event(source="compact"))
    _, recovered = _packet(compact)
    assert recovered["task_revision"] == current and "task-status" in recovered["on_demand"]
    assert recovered["Advisories"]["items"][0]["tokens"] == 30_003
    assert not _output(root)


def test_adaptive_old_cursor_preserves_carry_and_fresh_adverse_evidence(adaptive_task, capsys):
    root, task_id = adaptive_task
    _register(root, task_id, capsys, {"id": "R1", "workchain_ref": "opaque"})
    assert "Use task-mode only with explicit user authorization" in _output(root)
    old_id = _local_fact(root)
    _, first = _packet(_output(root, "x" * 120_004))
    assert first["unincorporated"][0]["observation_id"] == old_id
    # Recreate the old token-sensitive digest and absence of a revision baseline.
    cursor = recovery._task_file(root, task_id, f"evidence-cursors/{OWNER_HASH}.json")
    legacy = json.loads(cursor.read_bytes())
    for key in ("task_revision", "advisories", "verification", "claims", "unassociated", "inbox"):
        legacy.pop(key, None)
    lines = {"Advisories": first["Advisories"]}
    legacy["diagnostics"] = recovery_context._fingerprint([0, [], None, None, lines, []])
    cursor.write_bytes(recovery.canonical_json(legacy))
    _, transition = _packet(_output(root))
    assert transition["unincorporated"] == [] and transition["unincorporated_total"] == 1
    assert transition["Advisories"]["items"][0]["code"] == "JUDGMENT_ONLY_REQUIREMENT"
    assert not _output(root)
    new_id = _local_fact(root, "O-new")
    context, fresh = _packet(_output(root))
    assert fresh["unincorporated"][0]["observation_id"] == new_id
    assert old_id not in context and "CONTROLLER_TOOL_OUTPUT" not in context
    child, _ = _spawn(root, "investigator", "new-result", marker=_selected_message("C1"))
    message = _claims(_claim("contradicts", "Mismatch at the checked boundary."))
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, message))
    _complete(root, child, message)
    _, adverse = _packet(_output(root))
    assert adverse["unincorporated"][0]["claim"]["polarity"] == "contradicts"
    assert adverse["task_revision"] == _revision(root)
    assert not _output(root)
