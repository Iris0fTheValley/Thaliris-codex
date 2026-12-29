"""The first child request may precede the parent's named V2 callback."""
import json
from pathlib import Path

import pytest

from thaliris import core
from thaliris_codex import codex_adapter, codex_app_server, lifecycle, task_authority
from tests import test_parallel_dispatch as parallel
from tests.test_dispatch_by_work import register
from tests.test_evidence_continuity_adapter import _event, _opaque_request, _register_requirement
from tests.test_native_spawn_identity import CALL, CHILD, NAME, THREAD, TURN, NativeReader, activity, ledger
from tests.test_verification_first_adapter import _check, _declare
from tests.test_work_prompts import check_output, config, read


CHILD_TURN = "44444444-4444-4444-8444-444444444444"


@pytest.fixture
def launch(tmp_path, monkeypatch, managed_role_profile_home, simulated_codex_cli, capsys):
    root = tmp_path
    monkeypatch.setattr(task_authority, "directory", lambda: root.parent / (root.name + "-task-authority"))
    codex_adapter.init(root)
    task = core.task_start(root, "first child input", None, None)["task_id"]
    core.select_task(root, task)
    owner = lifecycle._identity_hash(THREAD)
    task_authority.establish(root, core._load_state(root), {
        "human_instruction": "Fixture", "boundary": "Private directory", "invariants": "Local",
        "acceptance": "Selected handoff only", "execution_mode": "delegated"}, owner)
    lifecycle.record_task_start_owner(root, task, owner)
    register(root, {"work": "implement"}, session=THREAD, requirements=[{"id": "R1", "workchain_ref": "private"}])
    assert _declare(root, task, capsys, {"checks": [_check("smoke")]})[0] == 0
    spawn = {**_opaque_request(task_name="contract_child"), "session_id": THREAD, "turn_id": TURN,
             "tool_use_id": CALL, "tool_name": "collaborationspawn_agent"}
    raw = lifecycle.handle_hook(root, "PreToolUse", spawn)
    assert json.loads(raw)["hookSpecificOutput"]["updatedInput"]["message"] == spawn["tool_input"]["message"]
    pending = ledger(root, task)["pending_authorized_spawn"]
    assert pending["task_name_hash"] is None and pending["requested_path_hash"] == lifecycle._identity_hash(NAME)
    assert all(value not in json.dumps(pending) for value in (NAME, CALL, THREAD, TURN))
    child = _event(session_id=THREAD, turn_id=CHILD_TURN, agent_id=CHILD, agent_type="thaliris-implementer")
    return root, task, {**spawn, "tool_response": {"task_name": NAME}}, child


@pytest.mark.parametrize("post_first", [False, True])
def test_both_orders_deliver_once_and_use_one_native_read(launch, config, monkeypatch, post_first):
    root, task, post, child = launch
    page = {"data": [activity(model="unexpected")]}
    if not post_first:
        page["data"].append({"turnId": CHILD_TURN, "item": {"id": "older"}})
        page["nextCursor"] = "older-history"
    reader = NativeReader([page])
    monkeypatch.setattr(codex_app_server, "_native_lifecycle_client", lambda home: reader)
    if post_first:
        lifecycle.handle_hook(root, "PostToolUse", post)
    raw = lifecycle.handle_hook(root, "SubagentStart", child)
    context = check_output(raw, "SubagentStart", "implement")["additionalContext"]
    assert json.loads(context.splitlines()[1])["optional_checks"] == ["smoke"]
    if not post_first:
        assert "[private/" not in lifecycle.handle_hook(root, "PostToolUse", post)
    state = ledger(root, task)
    record, = state["children"]
    assert state["pending_authorized_spawn"] is None and record["handoff_bound"]
    assert record["task_name_hash"] == lifecycle._identity_hash(NAME)
    assert record["native_identity_source"] == "app_server_subagent_activity"
    observation, = state["native_routing_observations"]
    assert observation["routing"]["model"]["status"] == "MISMATCH"
    assert not lifecycle.handle_hook(root, "PreToolUse", read(child))
    assert reader.calls == [{"threadId": THREAD, "limit": 64, "sortDirection": "desc",
                             **({"turnId": TURN} if post_first else {})}]


@pytest.mark.parametrize("page", [
    {"data": [activity(id="other")]}, {"data": [activity(agentPath="/root/other")]},
    {"data": [dict(activity(), turnId=CHILD_TURN)]}, {"data": [activity(agentThreadId=CHILD_TURN)]},
    {"data": [activity(), activity(agentThreadId=CHILD_TURN)]},
    {"data": [activity(), activity(id="other")]}, {"data": [activity()], "nextCursor": {}},
    {"data": [activity(kind="completed")]}, {"data": [None]}, {"data": []},
])
def test_uncertain_activity_leaves_original_post_and_late_delivery_intact(launch, config, monkeypatch, page):
    root, task, post, child = launch
    reader = NativeReader([page, {"data": [activity()]}])
    monkeypatch.setattr(codex_app_server, "_native_lifecycle_client", lambda home: reader)
    before = ledger(root, task)["pending_authorized_spawn"]
    assert not lifecycle.handle_hook(root, "SubagentStart", child)
    state = ledger(root, task)
    assert state["pending_authorized_spawn"] == before and not state["children"][0]["managed"]
    assert "native_routing_observations" not in state
    lifecycle.handle_hook(root, "PostToolUse", post)
    check_output(lifecycle.handle_hook(root, "PreToolUse", read(child)), "PreToolUse", "implement")
    assert not lifecycle.handle_hook(root, "PreToolUse", read(child))


def test_concurrent_post_wins_and_no_duplicate_routing(launch, config, monkeypatch):
    root, task, post, child = launch
    original = codex_app_server.native_start_activity
    reader = NativeReader([{"data": [activity(model="old")]}, {"data": [activity(model="new")]}])
    monkeypatch.setattr(codex_app_server, "_native_lifecycle_client", lambda home: reader)

    def interleave(*args):
        result = original(*args)
        lifecycle.handle_hook(root, "PostToolUse", post)
        return result

    monkeypatch.setattr(codex_app_server, "native_start_activity", interleave)
    check_output(lifecycle.handle_hook(root, "SubagentStart", child), "SubagentStart", "implement")
    observation, = ledger(root, task)["native_routing_observations"]
    assert observation["routing"]["model"]["observed"] == "new"


def test_unconfirmed_home_never_reads_native_activity(monkeypatch):
    reader = NativeReader([], daemon_home_matches_requested="UNKNOWN")
    monkeypatch.setattr(codex_app_server, "_native_lifecycle_client", lambda home: reader)
    assert codex_app_server.native_start_activity(Path("unused"), THREAD, CHILD) is None
    assert not reader.calls


@pytest.mark.parametrize("last", [
    {"data": []}, {"data": [activity()]}, {"data": [activity(id="other")]},
    {"data": [dict(activity(), turnId=CHILD_TURN)]}, {"data": [], "nextCursor": "same-turn"},
])
def test_long_turn_uses_only_scoped_cursor_and_checks_the_last_page(monkeypatch, last):
    page = [activity(), *({"turnId": TURN, "item": {"id": str(i)}} for i in range(63))]
    reader = NativeReader([{"data": page, "nextCursor": "history"},
                           {"data": page, "nextCursor": "same-turn"}, last])
    monkeypatch.setattr(codex_app_server, "_native_lifecycle_client", lambda home: reader)
    result = codex_app_server.native_start_activity(Path("unused"), THREAD, CHILD)
    assert result == ((TURN, activity()["item"]) if last == {"data": []} else None)
    assert [call.get("turnId") for call in reader.calls] == [None, TURN, TURN]
    assert [call.get("cursor") for call in reader.calls] == [None, None, "same-turn"]
    assert 0 < reader.timeout_seconds <= 2


def test_long_turn_budget_is_shared_and_expired_proof_is_ignored(monkeypatch):
    reader = NativeReader([{"data": [activity()], "nextCursor": "history"},
                           {"data": [activity()], "nextCursor": "same-turn"}, {"data": []}])
    monkeypatch.setattr(codex_app_server, "_native_lifecycle_client", lambda home: reader)
    clock = iter([0, 0, 1, 1.5, 2.1])
    from types import SimpleNamespace
    monkeypatch.setattr(codex_app_server, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    assert codex_app_server.native_start_activity(Path("unused"), THREAD, CHILD) is None
    assert reader.timeout_seconds == 0.5


def test_same_profile_parallel_starts_join_only_their_own_call(tmp_path, monkeypatch, config):
    monkeypatch.setattr(parallel, "OWNER", lifecycle._identity_hash(THREAD))
    monkeypatch.setattr(parallel, "SESSION", THREAD)
    root = parallel._task(tmp_path, monkeypatch, {"enabled": True, "budget": 2,
                          "workstreams": [parallel._stream("ws-a"), parallel._stream("ws-b")]})
    _register_requirement(root)
    register(root, {"work": "implement", "candidate": "ws-b"}, session=THREAD)
    for stream, call, name in [("ws-b", CALL, "contract_child"), ("ws-a", "first", "other")]:
        spawn = parallel.request(workstream=stream, call=call, task_name=name, actor=parallel.event(turn_id=TURN))
        assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", spawn)
    reader = NativeReader([{"data": [activity(), activity(id="first", agentThreadId=CHILD_TURN, agentPath="/root/other")]}])
    monkeypatch.setattr(codex_app_server, "_native_lifecycle_client", lambda home: reader)
    child = parallel.event(turn_id=CHILD_TURN, agent_id=CHILD, agent_type="thaliris-implementer")
    raw = lifecycle.handle_hook(root, "SubagentStart", child)
    context = check_output(raw, "SubagentStart", "implement")["additionalContext"]
    assert json.loads(context.splitlines()[1])["candidate"] == "ws-b"
    state = ledger(root, core.selected_task(root))
    assert state["children"][0]["workstream_id"] == "ws-b"
    remaining, = lifecycle._pending_reservations(state)
    assert remaining["workstream_id"] == "ws-a" and remaining["task_name_hash"] is None
