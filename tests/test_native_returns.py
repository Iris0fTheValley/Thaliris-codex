"""Real hook and Core transactions with private child identities and Host index."""
from contextlib import closing
import json
import sqlite3
import sys

import pytest

from thaliris import core, recovery
from thaliris_codex import codex_adapter, codex_app_server, lifecycle, native_returns, task_authority
from tests.test_evidence_continuity_adapter import _event, _register_requirement, _selected_message, _spawn, evidence_task
from tests.test_history_optimizations import wait
from tests.test_native_spawn_identity import THREAD, TURN, NAME, CHILD, request as spawn_request
from tests.test_verification_first_adapter import (
    _check, _child_record, _claim, _claims, _complete, _declare, _handoff, _list_agents, _revision, _state, _stop, typed_task,
)

OK = _claims(_claim("supports", "Observed the expected result."))
BAD = _claims(_claim("contradicts", "The saved result is incomplete."))
CHILD_TURN = "44444444-4444-4444-8444-444444444444"


def _pending(root, task):
    return {recovery.inbox_get(root, task, ref)["raw"]["message"] for ref in recovery.inbox_pending(root, task)}


def test_feedback_same_turn_verification_and_only_revised_result(typed_task, capsys):
    root, task = typed_task
    check = _check(command=[sys.executable, "-c", "from pathlib import Path; exit(int(not Path('fixed').exists()))"])
    assert _declare(root, task, capsys, check)[0] == 0
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message())

    def verify():
        return codex_adapter.task_verify(root, "implementer", "C1", handoff,
                                         lifecycle._identity_hash("author"))["result"]["status"]

    assert verify() == "red"
    assert json.loads(lifecycle.handle_hook(root, "SubagentStop", _stop(child, OK)))["decision"] == "block"
    assert not wait(root) and "claims" not in _handoff(root, handoff)
    (root / "fixed").write_text("ok", encoding="utf-8")
    assert verify() == "green"
    revised = _claims(_claim("supports", "Confirmed by the corrected run.", evidence="C1"))
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, revised, stop_hook_active=True))
    assert "claims" not in _handoff(root, handoff)
    assert "THALIRIS_WAIT_CHILD_STOP_OBSERVED" in wait(root)
    _list_agents(root, ("author", {"completed": revised}))
    assert _handoff(root, handoff)["claims"]["supports"][0]["evidence"] == "C1"
    item, = _state(root)["evidence_continuity"]["observations"]
    assert item["text"] == "Confirmed by the corrected run."
    assert lifecycle.native_execution_closed(root) and _pending(root, task) == {OK}
    with pytest.raises(core.ThalirisError):
        verify()


def test_unauthorized_stops_and_disposed_actors_do_not_stage_returns(typed_task):
    root, task = typed_task
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message())
    for change in ({"agent_type": "thaliris-investigator"}, {"turn_id": "other"}, {"session_id": "other"},
                   {"agent_id": "wrong"}, {"fenced": True}):
        assert not lifecycle.handle_hook(root, "SubagentStop", _stop({**child, **change}, BAD))
    assert not _pending(root, task)
    lifecycle.task_dispose_dependency(root, handoff, _revision(root),
                                      task_authority.digest(lifecycle._lifecycle_path(root, task)), "withdraw")
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, BAD))
    _list_agents(root, ("author", {"completed": BAD}))
    assert not _pending(root, task) and "claims" not in _handoff(root, handoff)


def test_missing_stop_and_completion_do_not_invent_a_body(typed_task):
    root, task = typed_task
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message())
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child))
    _list_agents(root, ("author", {"completed": None}))
    assert not _pending(root, task)
    assert _handoff(root, handoff)["usage"]["model"] is None
    assert "claims" not in _handoff(root, handoff)
    _list_agents(root, ("author", {"completed": BAD}))
    assert _handoff(root, handoff)["claims"]["status"] == "present"
    assert not _pending(root, task)


def test_unfinished_recovery_surfaces_only_an_adverse_receipt_to_the_owner(typed_task):
    root, task = typed_task
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message())
    revision = _revision(root)
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, BAD))
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, OK, stop_hook_active=True))
    adverse, support = _child_record(root, task, "author")["stop_reports"]
    tool = _event(tool_name="Bash", tool_response="ok")
    assert adverse not in lifecycle.handle_hook(root, "PostToolUse", tool)
    for flags in ({"session_id": "another"}, {"agent_id": "another"}, {"fenced": True}, {"readonly": True}):
        assert adverse not in lifecycle.handle_hook(root, "SessionStart", _event(source="compact", **flags))
    context = lifecycle.handle_hook(root, "SessionStart", _event(source="compact"))
    assert adverse in context and support not in context and "counterevidence" in context
    assert "incomplete" not in context and "Observed the expected result" not in context
    assert not lifecycle.handle_hook(root, "PostToolUse", tool)
    assert _revision(root) == revision and "claims" not in _handoff(root, handoff)
    assert not _state(root)["evidence_continuity"]["observations"]


def test_repeated_body_uses_second_stop_wall_time_and_model(typed_task, monkeypatch):
    root, task = typed_task
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message())
    started = _child_record(root, task, "author")["handoff_created_at_ns"]
    for elapsed, active, model in ((100, False, "first"), (240, True, "second")):
        monkeypatch.setattr(lifecycle.time, "time_ns", lambda: started + elapsed * 1_000_000)
        assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, OK, stop_hook_active=active, model=model))
    monkeypatch.setattr(lifecycle.time, "time_ns", lambda: started + 1_000_000_000)
    _list_agents(root, ("author", {"completed": OK}))
    usage = _handoff(root, handoff)["usage"]
    assert usage["duration_ms"] == 240 and usage["model"] == "second"


def test_empty_second_stop_cannot_lend_its_predecessors_model(typed_task):
    root, task = typed_task
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message())
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, OK))
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, "", stop_hook_active=True))
    _list_agents(root, ("author", {"completed": ""}))
    assert "claims" not in _handoff(root, handoff)
    assert _handoff(root, handoff)["usage"]["model"] is None
    assert _pending(root, task) == {OK}


@pytest.mark.parametrize("draft,final", [(BAD, OK), (OK, BAD)])
def test_continued_stop_and_repeated_completion(typed_task, draft, final):
    root, task = typed_task
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message())
    revision = _revision(root)
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, draft))
    assert "THALIRIS_WAIT_CHILD_STOP_OBSERVED" in wait(root)
    _list_agents(root, ("author", "running"))
    assert not wait(root)
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, final, stop_hook_active=True))
    assert "THALIRIS_WAIT_CHILD_STOP_OBSERVED" in wait(root)
    assert _revision(root) == revision and "claims" not in _handoff(root, handoff)
    assert _pending(root, task) == {draft, final}
    result = ("author", {"completed": final})
    delivery = _list_agents(root, result, result)
    assert "counterevidence" in delivery
    assert "incomplete" in delivery
    assert _revision(root) == revision + 1
    assert _pending(root, task) == {draft}
    marker = _handoff(root, handoff)["claims"]
    assert bool(marker["supports"]) == (final == OK)
    observations = _state(root)["evidence_continuity"]["observations"]
    assert len(observations) == (2 if final == OK else 1)
    assert sum("incomplete" in row["text"] for row in observations) == 1
    assert not _state(root)["evidence_continuity"]["judgments"]
    _list_agents(root, result)
    assert _revision(root) == revision + 1
    assert task_authority.check(root) is not None


@pytest.mark.parametrize("status", [{"completed": None}, "interrupted", {"errored": "no body"}])
def test_no_text_never_certifies_a_stop_and_does_not_hide_late_adverse(typed_task, status):
    root, task = typed_task
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message())
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, OK))
    _list_agents(root, ("author", status))
    assert lifecycle.native_execution_closed(root)
    assert "claims" not in _handoff(root, handoff)
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, BAD, stop_hook_active=True))
    assert "claims" not in _handoff(root, handoff)
    assert _pending(root, task) == {OK, BAD}
    observation, = _state(root)["evidence_continuity"]["observations"]
    assert "incomplete" in observation["text"]
    assert lifecycle._bound_child_record(lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task), task), child) is None


@pytest.mark.parametrize("sequence", [
    [[{"completed": OK}, {"completed": BAD}]], [[{"completed": OK}], [{"completed": BAD}]],
    [["running", {"completed": BAD}]], [[{"completed": BAD}, "running"]],
])
def test_conflicting_rows_do_not_select_the_first_or_lose_adverse(typed_task, sequence):
    root, task = typed_task
    _, handoff = _spawn(root, "implementer", "author", marker=_selected_message())
    for rows in sequence:
        _list_agents(root, *(("author", status) for status in rows))
    assert not lifecycle.native_execution_closed(root)
    assert _child_record(root, task, "author")["native_status_conflict"]
    assert BAD in _pending(root, task)
    if len(sequence) == 1:
        assert "claims" not in _handoff(root, handoff)
    assert any("incomplete" in row["text"] for row in _state(root)["evidence_continuity"]["observations"])


@pytest.mark.parametrize("actual", [BAD, "Could not finish."])
def test_previous_installation_does_not_claim_a_different_result(typed_task, actual):
    root, task = typed_task
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message())
    # A legacy Stop put the first block in Core before Host finality.
    state = core._load_state(root)
    core.ingest_claims(state, handoff, OK)
    core._write_state(root, state)
    task_authority.checkpoint(root)
    output = _list_agents(root, ("author", {"completed": actual}))
    assert "PREVIOUS_INSTALLATION_DIFFERENT_RETURN" in output
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, actual))
    assert _pending(root, task) == {actual}
    assert _child_record(root, task, "author")["legacy_return_mismatch"]
    if actual == BAD:
        assert any("incomplete" in row["text"] for row in _state(root)["evidence_continuity"]["observations"])
    assert _handoff(root, handoff)["claims"]["supports"]


def test_write_failure_retries_without_duplicate_projection(typed_task, monkeypatch):
    root, task = typed_task
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message())
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, BAD))
    with monkeypatch.context() as fault:
        def fail(*args, **kwargs):
            raise OSError("unavailable")
        fault.setattr(lifecycle, "_write_evidence_reservation", fail)
        _complete(root, child, BAD)
        assert "claims" not in _handoff(root, handoff)
        assert _pending(root, task) == {BAD}
    _complete(root, child, BAD)
    assert _handoff(root, handoff)["claims"]["status"] == "present"
    assert len(_state(root)["evidence_continuity"]["observations"]) == 1
    assert not _pending(root, task)


@pytest.fixture
def indexed(tmp_path, monkeypatch, managed_role_profile_home, simulated_codex_cli, request):
    root = tmp_path
    monkeypatch.setattr(task_authority, "directory", lambda: root.parent / (root.name + "-task-authority"))
    codex_adapter.init(root)
    task = core.task_start(root, "indexed native completion", None, None)["task_id"]
    core.select_task(root, task)
    owner = lifecycle._identity_hash(THREAD)
    task_authority.establish(root, core._load_state(root), {
        "human_instruction": "Fixture", "boundary": "Private directory", "invariants": "Local",
        "acceptance": "Exact body", "execution_mode": "delegated"}, owner)
    lifecycle.record_task_start_owner(root, task, owner)
    _register_requirement(root)
    monkeypatch.setattr(codex_app_server, "native_spawn_identity", lambda *args, **kwargs: CHILD)
    spawn = {**spawn_request(), "session_id": THREAD, "turn_id": TURN}
    assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", spawn)
    lifecycle.handle_hook(root, "PostToolUse", {**spawn, "tool_response": {"task_name": NAME}})
    child = _event(session_id=THREAD, turn_id=CHILD_TURN, agent_type="thaliris-implementer", agent_id=CHILD)
    assert lifecycle._record_subagent_start(root, child)
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(child, getattr(request, "param", BAD)))
    home = managed_role_profile_home
    path = home / "sessions" / f"rollout-2026-12-29-{CHILD}.jsonl"
    path.parent.mkdir()
    with closing(sqlite3.connect(home / "state_5.sqlite")) as db:
        db.execute("CREATE TABLE threads(id, rollout_path)")
        db.execute("CREATE TABLE thread_spawn_edges(parent_thread_id, child_thread_id)")
        db.execute("INSERT INTO threads VALUES (?,?)", (CHILD, str(path)))
        db.execute("INSERT INTO thread_spawn_edges VALUES (?,?)", (THREAD, CHILD))
        db.commit()
    meta = {"session_id": THREAD, "id": CHILD, "parent_thread_id": THREAD,
            "agent_role": child["agent_type"], "agent_path": NAME}
    done = {"type": "task_complete", "turn_id": CHILD_TURN, "root_turn_id": TURN, "last_agent_message": BAD}
    return root, task, path, meta, done


def _history(path, meta, *events):
    rows = [{"type": "session_meta", "payload": meta}, *({"type": "event_msg", "payload": event} for event in events)]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _snapshot(root, *statuses):
    event = _event(session_id=THREAD, turn_id=TURN, tool_name="list_agents", tool_use_id="snapshot", tool_input={})
    assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", event)
    return lifecycle.handle_hook(root, "PostToolUse", {**event, "tool_response": {"agents": [
        {"agent_name": NAME, "agent_status": value} for value in statuses]}})


def test_lost_transaction_after_eviction_retries_on_a_later_empty_snapshot(indexed, monkeypatch):
    root, task, path, meta, done = indexed
    _history(path, meta, done)
    with monkeypatch.context() as patch:
        def fail(*_args, **_kwargs):
            raise OSError("write failed")
        patch.setattr(lifecycle, "_write_evidence_reservation", fail)
        assert "error:OSError" in _snapshot(root)
    assert _pending(root, task) == {BAD}
    assert lifecycle.native_execution_closed(root)
    assert not _state(root)["evidence_continuity"]["observations"]
    assert "incomplete" in _snapshot(root)
    assert not _pending(root, task)
    assert len(_state(root)["evidence_continuity"]["observations"]) == 1


@pytest.mark.parametrize("indexed_first", [False, True])
def test_different_snapshot_and_exact_completion_conflict_either_order(indexed, indexed_first):
    root, task, path, meta, done = indexed
    _history(path, meta, done)
    if indexed_first:
        _snapshot(root)
    _snapshot(root, {"completed": OK})
    assert not lifecycle.native_execution_closed(root)
    assert _child_record(root, task, CHILD)["native_status_conflict"]
    assert any("incomplete" in row["text"] for row in _state(root)["evidence_continuity"]["observations"])


@pytest.mark.parametrize("active", ["pending_init", "running"])
def test_current_visible_activity_wins_then_missing_row_can_recover(indexed, active):
    root, task, path, meta, done = indexed
    _history(path, meta, done)
    _snapshot(root, active)
    lifecycle.handle_hook(root, "PostToolUse", _event(session_id=THREAD, turn_id=TURN, tool_name="Bash", tool_response="ok"))
    assert not lifecycle.native_execution_closed(root) and _pending(root, task) == {BAD}
    assert "incomplete" in _snapshot(root)
    assert lifecycle.native_execution_closed(root) and not _pending(root, task)


def test_single_matching_snapshot_is_checked_once(indexed, monkeypatch):
    root, task, path, meta, done = indexed
    _history(path, meta, done)
    calls = []
    lookup = native_returns.completed_turns
    monkeypatch.setattr(native_returns, "completed_turns", lambda *args: calls.append(1) or lookup(*args))
    assert "incomplete" in _snapshot(root, {"completed": BAD})
    _snapshot(root, {"completed": BAD})
    assert calls == [1]
    assert lifecycle.native_execution_closed(root) and not _pending(root, task)


@pytest.mark.parametrize("indexed", [OK], indirect=True)
@pytest.mark.parametrize("when", ["snapshot", "recovery"])
def test_unseen_final_stop_cannot_be_masked_by_matching_positive_snapshot(indexed, when):
    root, task, path, meta, done = indexed
    row = _child_record(root, task, CHILD)
    if when == "snapshot":
        _history(path, meta, done)
    output = _snapshot(root, {"completed": OK})
    if when == "recovery":
        assert lifecycle.native_execution_closed(root)
        _history(path, meta, done)
        output = lifecycle.handle_hook(root, "SessionStart", _event(source="compact", session_id=THREAD))
    else:
        assert "claims" not in _handoff(root, row["handoff_id"])
    assert "CONFLICTING_NATIVE_RESULTS" in output and "incomplete" in output
    assert not lifecycle.native_execution_closed(root)
    assert _child_record(root, task, CHILD)["native_status_identity_scope"] == "exact_turn"


@pytest.mark.parametrize("empty", [None, "", "   "])
def test_exact_empty_body_does_not_certify_snapshot(indexed, empty):
    root, task, path, meta, done = indexed
    _history(path, meta, {**done, "last_agent_message": empty})
    assert "CONFLICTING_NATIVE_RESULTS" in _snapshot(root, {"completed": OK})
    assert not lifecycle.native_execution_closed(root)
    assert "claims" not in _handoff(root, _child_record(root, task, CHILD)["handoff_id"])


def test_indexed_task_complete_after_eviction_is_one_automatic_batch(indexed, monkeypatch):
    root, task, path, meta, done = indexed
    payload = _event(session_id=THREAD, turn_id=TURN, tool_name="Bash", tool_response="ok")
    _history(path, meta, {**done, "type": "task_started"})
    assert "list_agents once" in lifecycle.handle_hook(root, "PostToolUse", payload)
    _history(path, meta, done)
    with monkeypatch.context() as patch:
        patch.setattr(native_returns, "completed_turns", lambda *_: pytest.fail("unexpected hot-path retry"))
        lifecycle.handle_hook(root, "PostToolUse", payload)
    assert not lifecycle.native_execution_closed(root)
    event = {**payload, "tool_name": "list_agents", "tool_use_id": "snapshot", "tool_input": {}}
    assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", event)
    output = lifecycle.handle_hook(root, "PostToolUse", {**event, "tool_response": {"agents": []}})
    assert "incomplete" in output
    assert lifecycle.native_execution_closed(root) and not _pending(root, task)
    child = _child_record(root, task, CHILD)
    assert child["native_terminal_source"] == "task_complete"
    assert child["native_status_identity_scope"] == "exact_turn"
    assert child["claim_ingest"]["source"] == "task_complete"
    assert task_authority.check(root) is not None


def test_indexed_completion_requires_exact_owner_header_turn_and_latest_status(indexed):
    root, task, path, meta, done = indexed
    row = _child_record(root, task, CHILD)
    home = path.parent.parent
    def read():
        return native_returns.completed_turns(home, THREAD, [row], {row["handoff_id"]: row})
    for wrong in ("session_id", "id", "parent_thread_id", "agent_role", "agent_path"):
        _history(path, {**meta, wrong: "wrong"}, done)
        assert not read()
    for change in ({"turn_id": TURN}, {"root_turn_id": CHILD_TURN}, {"type": "task_started"},
                   {"type": "agent_message"}, {"last_agent_message": []}):
        _history(path, meta, {**done, **change})
        assert not read()
    _history(path, meta, done, {**done, "type": "task_started", "turn_id": TURN})
    assert not read()
    _history(path, meta, done, done)
    assert not read()
    _history(path, meta, {**done, "turn_id": TURN}, done)
    assert not read()
    _history(path, meta, {**done, "turn_id": TURN}, {**done, "type": "task_started"}, done)
    assert read() == {row["agent_id_hash"]: {"completed": BAD}}
    _history(path, meta, done)
    assert read() == {row["agent_id_hash"]: {"completed": BAD}}
    output = lifecycle.handle_hook(root, "PostToolUse", _event(
        session_id=THREAD, turn_id=TURN, tool_name="Bash", tool_response="ok"))
    assert "incomplete" in output and lifecycle.native_execution_closed(root)


def test_failed_first_page_cannot_starve_new_or_later_turns(indexed, monkeypatch):
    root, task, _, _, _ = indexed
    ledger = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task), task)
    template, = ledger["children"]
    ledger["children"] = [{**template, "agent_id_hash": str(i)} for i in range(33)]
    calls = []

    def unavailable(home, session, children, roots):
        calls.append([row["agent_id_hash"] for row in children])
        return {}

    monkeypatch.setattr(native_returns, "completed_turns", unavailable)
    payload = _event(session_id=THREAD, turn_id=TURN, tool_name="list_agents", tool_response={"agents": []})
    for _ in range(3):
        assert lifecycle._collect_stopped_returns(root, ledger, payload, [], retry=True)
    assert all(len(batch) <= 16 for batch in calls)
    assert set().union(*calls) == {str(i) for i in range(33)}
    ledger["children"].append({**template, "agent_id_hash": "new"})
    assert lifecycle._collect_stopped_returns(root, ledger, payload, [], retry=True)
    assert calls[-1][0] == "new"
