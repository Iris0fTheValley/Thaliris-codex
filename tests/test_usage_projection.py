"""Native receipts change visibility, never task state or routing."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import shlex
import sqlite3
import sys
import uuid

import pytest

from thaliris import core
from thaliris_codex import cli, codex_adapter, lifecycle, usage_projection as usage
from thaliris_codex.response_usage import read_usage
from tests.test_codex_ledger_transaction import lock_events
from tests.test_evidence_continuity_adapter import (
    _event, _protected_evidence_bytes, _register_requirement, _selected_message, evidence_task,
)
from tests.test_task_authority import _model_selection, workspace

SESSION, CHILD, UNRELATED = (str(uuid.uuid4()) for _ in range(3))
MODEL = "gpt-6.3-astra"
START = "2026-01-02T00:00:00Z"


def receipt(thread, key, stamp=START, model=MODEL):
    return dict(type="token_usage_record", timestamp=stamp, ordinal=key,
                payload=dict(thread_id=thread, response_id=f"response-{key}", model=model,
                             usage=dict(input_tokens=100_000, cached_input_tokens=99_950,
                                        output_tokens=50, reasoning_output_tokens=30)))


def write(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


@pytest.fixture
def indexed(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_THREAD_ID", SESSION)
    db = sqlite3.connect(tmp_path / "state_5.sqlite")
    db.executescript("CREATE TABLE threads(id TEXT, rollout_path TEXT);"
                     "CREATE TABLE thread_spawn_edges(parent_thread_id TEXT, child_thread_id TEXT);")
    for thread in (SESSION, CHILD, UNRELATED):
        path = tmp_path / "sessions" / f"rollout-1-{thread}.jsonl"
        write(path, receipt(thread, 0, "2025-01-01T00:00:00Z"), receipt(thread, 1), receipt(thread, 2))
        if thread != SESSION:
            db.execute("INSERT INTO thread_spawn_edges VALUES(?,?)", (SESSION, thread))
        name = str(path)
        if os.name == "nt" and thread == SESSION:
            name = "\\\\?\\" + name
        db.execute("INSERT INTO threads VALUES(?,?)", (thread, name))
    db.commit()
    db.close()
    return dict(owner_session_id_hash=lifecycle._identity_hash(SESSION), children=[
        dict(agent_id_hash=lifecycle._identity_hash(CHILD), managed=True,
             handoff_bound=True, native_terminal_status="errored"),
        dict(agent_id_hash=lifecycle._identity_hash(UNRELATED), managed=True, handoff_bound=False)])


def test_scoped_receipts_and_trigger_only_on_relevant_reads(indexed, tmp_path, monkeypatch):
    state = {"created_at": START}
    detail = usage.task_usage(tmp_path, state, indexed, detail=True)
    assert detail["coverage"] == "observed" and detail["responses"] == 4
    assert detail["controller"]["responses"] == detail["failed_children"]["responses"] == 2
    assert detail["by_role"]["controller"]["responses"] == detail["by_role"]["unknown"]["responses"] == 2
    assert detail["by_model"][MODEL]["responses"] == 4
    assert detail["by_model"][MODEL]["standard_credits"] == pytest.approx(detail["standard_credits"])
    assert detail["standard_credits"] == pytest.approx(4 * (0.01 + 0.9995 + 0.05))
    assert all(x not in json.dumps(detail) for x in (SESSION, CHILD, str(tmp_path)))
    assert "4,998 new tokens" in usage.context_hint(tmp_path, SESSION)
    assert usage.context_hint(tmp_path, "invalid") == ""
    path = tmp_path / "sessions" / f"rollout-1-{SESSION}.jsonl"
    write(path, receipt(SESSION, 1), receipt(SESSION, 2), dict(type="event_msg", payload={
        "type": "thread_settings_applied", "thread_id": SESSION,
        "thread_settings": {"model": "gpt-6.1-terra"}}))
    assert usage.context_hint(tmp_path, SESSION) == ""
    cold = receipt(SESSION, 2)
    cold["payload"]["usage"]["cached_input_tokens"] = 0
    write(path, receipt(SESSION, 1), cold)
    assert usage.context_hint(tmp_path, SESSION) == ""
    path.unlink()
    assert usage.task_usage(tmp_path, state, indexed)["missing_threads"] == 1
    monkeypatch.setenv("CODEX_THREAD_ID", UNRELATED)
    assert usage.task_usage(tmp_path, state, indexed) == {"coverage": "unknown"}


def test_older_segment_and_bad_index_are_isolated(indexed, tmp_path):
    target = tmp_path / "sessions" / f"rollout-2-{SESSION}_{uuid.uuid4()}.jsonl"
    write(target, dict(type="session_meta", payload=dict(id=SESSION, history_base={
        "thread_id": SESSION, "end_ordinal_exclusive": 2})), receipt(SESSION, 3))
    previous = tmp_path / "sessions" / f"rollout-1-{SESSION}.jsonl"
    assert usage._predecessors(tmp_path, [(SESSION, None, target)]) == {SESSION: [previous]}
    outside = tmp_path / f"rollout-1-{CHILD}.jsonl"
    write(outside, receipt(CHILD, 3))
    db = sqlite3.connect(tmp_path / "state_5.sqlite")
    db.executemany("UPDATE threads SET rollout_path=? WHERE id=?", [(str(target), SESSION), (str(outside), CHILD)])
    db.commit()
    db.close()
    result = usage.task_usage(tmp_path, {"created_at": START}, indexed, detail=True)
    assert result["coverage"] == "partial" and result["missing_threads"] == 1
    assert result["responses"] == 2 and not result["sampled_threads"]
    (tmp_path / "sessions" / f"rollout-1-{SESSION}.jsonl").unlink()
    indexed["children"].clear()
    result = usage.task_usage(tmp_path, {"created_at": START}, indexed, detail=True)
    assert result["coverage"] == "partial" and result["sampled_threads"] == 1
    assert result["responses"] == 1 and not result["missing_threads"]


def test_missing_decoder_only_surfaces_in_detailed_usage(indexed, tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "compression", None)
    monkeypatch.setitem(sys.modules, "zstandard", None)
    owner = tmp_path / "sessions" / f"rollout-1-{SESSION}.jsonl"
    compressed = owner.with_suffix(".jsonl.zst")
    owner.unlink()
    compressed.write_bytes(bytes.fromhex("28b52ffd20031900007b7d0a"))  # Zstandard frame for b"{}\n"
    state = {"created_at": START}
    detail = usage.task_usage(tmp_path, state, indexed, detail=True)
    assert detail["coverage"] == "partial" and detail["responses"] == 2
    assert detail["totals"]["unreadable_files"] == 1
    assert "compression.zstd" in detail["diagnostic"] and "zstandard" in detail["diagnostic"]
    assert usage.usage_view(detail, roles=False)["diagnostic"] == detail["diagnostic"]
    view = usage.usage_view(detail, roles=True)
    assert view["coverage"] == "partial" and view["diagnostic"] == detail["diagnostic"]
    assert view["unreadable_files"] == view["missing_threads"] == 1
    assert "diagnostic" not in usage.task_usage(tmp_path, state, indexed)
    assert usage.context_hint(tmp_path, SESSION) == ""
    unknown = usage.task_usage(tmp_path, state, {**indexed, "children": []}, detail=True)
    assert unknown == {"coverage": "unknown", "diagnostic": detail["diagnostic"]}
    assert usage.usage_view(unknown, roles=True) == unknown
    compressed.write_bytes(b"broken")
    assert usage.task_usage(tmp_path, state, {**indexed, "children": []}, detail=True) == {"coverage": "unknown"}


def test_closing_uses_shared_io_and_does_not_discover_more_files(indexed, tmp_path, monkeypatch):
    path = tmp_path / "sessions" / f"rollout-1-{SESSION}.jsonl"
    monkeypatch.setattr(usage, "_CLOSE_BYTES", 2 * len(path.read_bytes().splitlines(keepends=True)[-1]))
    with monkeypatch.context() as patch:
        patch.setattr(usage, "_predecessors", lambda *a: pytest.fail("directory walk on close"))
        partial = usage.task_usage(tmp_path, {"created_at": START}, indexed)
    assert partial["coverage"] == "partial" and partial["sampled_threads"] == 2
    assert partial["responses"] == 2
    assert "by_role" not in partial
    full = usage.task_usage(tmp_path, {"created_at": START}, indexed, detail=True)
    assert full["coverage"] == "observed" and full["responses"] == 4
    assert full["children"]["responses"] == 2


def test_small_children_return_unused_budget_to_the_owner(indexed, tmp_path, monkeypatch):
    owner = tmp_path / "sessions" / f"rollout-1-{SESSION}.jsonl"
    child = tmp_path / "sessions" / f"rollout-1-{CHILD}.jsonl"
    write(child, receipt(CHILD, 1))
    budget = owner.stat().st_size + child.stat().st_size
    monkeypatch.setattr(usage, "_CLOSE_BYTES", budget)
    files = [(SESSION, None, owner, None), (CHILD, "key", child, None), ("missing", None, None, None)]
    assert usage._closing_limits(files) == usage._closing_limits(files[::-1])
    assert sum(usage._closing_limits(files).values()) == budget
    summary = usage.task_usage(tmp_path, {"created_at": START}, indexed)
    assert summary["coverage"] == "observed" and summary["responses"] == 3


def test_inherited_metadata_on_a_full_history_fork_and_explicit_model_fallback(tmp_path):
    parent = dict(type="session_meta", payload={"id": SESSION})
    inherited = dict(type="response_item", payload=dict(type="function_call", name="spawn_agent", call_id="p"))
    settings = dict(type="event_msg", payload=dict(type="thread_settings_applied",
                    thread_id=CHILD, thread_settings=dict(model=MODEL)))
    local = dict(type="response_item", payload=dict(type="function_call", name="send_message", call_id="c"))
    inconsistent = receipt(CHILD, 4)
    inconsistent["payload"]["usage"]["total_tokens"] = 1
    path = write(tmp_path / "sample", dict(type="session_meta", payload={"id": CHILD}), parent,
                 inherited, receipt(SESSION, 1), receipt(CHILD, 2), settings, receipt(CHILD, 3, model=None),
                 local, inconsistent)
    result = read_usage([path], thread_id=CHILD)
    assert result["responses"] == 2 and result["inferred_models"] == 1
    assert result["tool_calls"] == result["message_calls"] == result["invalid_records"] == 1
    assert not result["handoff_calls"]


def test_missing_or_unpriced_history_never_means_zero_spend(indexed, tmp_path):
    indexed["children"].clear()
    path = tmp_path / "sessions" / f"rollout-1-{SESSION}.jsonl"
    write(path, receipt(SESSION, 1, model="unknown"))
    out = usage.task_usage(tmp_path, {"created_at": START}, indexed)
    assert out["coverage"] == "partial" and out["standard_credits"] is None
    detail = usage.task_usage(tmp_path, {"created_at": START}, indexed, detail=True)
    view = usage.usage_view(detail, roles=True)
    assert view["standard_credits"] is view["cached_credits"] is None
    assert view["unpriced_responses"] == 1
    for section in (detail["by_model"]["unknown"], detail["totals"], detail["controller"],
                    view["by_role"]["controller"]):
        assert section["standard_credits"] is None and section["unpriced_responses"] == 1
    home = tmp_path / "empty"
    home.mkdir()
    assert usage.context_hint(home, SESSION) == ""
    assert not list(home.iterdir())
    assert usage.task_usage(home, {"created_at": START}, indexed) == {"coverage": "unknown"}


@pytest.mark.parametrize("mode", ["summary", "detail", "judge-roles"])
def test_admission_window_survives_rebinding_recovery_and_close(workspace, indexed, tmp_path, capsys, monkeypatch,
                                                               mode, lock_events):
    contract = workspace / "authority.json"
    contract.write_text(json.dumps(dict(human_instruction="Check usage", boundary="Test project",
                                       invariants="Keep ownership", acceptance="Read native receipts")))
    task = codex_adapter.task_start(workspace, "Check usage", None, None,
                                    authority_contract=str(contract), session_id=SESSION)["task_id"]
    assert "created_at" not in core._load_state(workspace)
    owner = indexed["owner_session_id_hash"]
    start = lifecycle._load_lifecycle(lifecycle._lifecycle_path(workspace, task), task)["usage_started_at"]
    stamp = datetime.fromisoformat(start)
    assert stamp.tzinfo == timezone.utc
    _register_requirement(workspace)
    spawn = _event(session_id=SESSION, tool_name="spawn_agent", tool_input=dict(
        agent_type="thaliris-investigator", fork_turns="none", message=_selected_message(),
        **_model_selection("investigator")))
    assert not lifecycle.handle_hook(workspace, "PreToolUse", spawn)
    lifecycle.handle_hook(workspace, "PostToolUse", {**spawn, "tool_response": {"agent_id": CHILD, "nickname": None}})
    assert lifecycle._record_subagent_start(workspace, _event(
        session_id=SESSION, agent_id=CHILD, agent_type="thaliris-investigator", turn_id="child-turn"))
    lifecycle.handle_hook(workspace, "PostToolUse", _event(session_id=SESSION, tool_name="list_agents",
                          tool_response={"agents": [{"agent_name": CHILD, "agent_status": {"completed": "Done"}}]}))
    lifecycle.record_task_start_owner(workspace, task, owner)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    for thread in (SESSION, CHILD, UNRELATED):
        write(tmp_path / "sessions" / f"rollout-1-{thread}.jsonl",
              receipt(thread, 0, (stamp - timedelta(microseconds=1)).isoformat()),
              receipt(thread, 1, start),
              receipt(thread, 2, (stamp + timedelta(days=1)).isoformat()))
    args = ["--root", str(workspace), "--task-id", task]
    before = _protected_evidence_bytes(workspace, task)
    assert cli.main([*args, "task-recovery", "--controller-session-id-hash", owner, "--usage"]) == 0
    result = json.loads(capsys.readouterr().out)
    detail = result["usage"]
    assert detail["coverage"] == "observed" and detail["start"] == start
    assert detail["controller"]["responses"] == detail["children"]["responses"] == 1
    assert "by_role" not in detail
    assert cli.main([*args, "task-recovery", "--usage", "roles", "--controller-session-id-hash", owner]) == 0
    view = json.loads(capsys.readouterr().out)["usage"]
    assert set(view["by_role"]) == {"controller", "investigator"}
    assert not {"controller", "children", "by_model", "failed_children", "totals"} & view.keys()
    for key in ("coverage", "start", "scope", "responses", "standard_credits", "cached_credits"):
        assert view[key] == detail[key]
    assert view["end"] >= detail["end"]
    assert _protected_evidence_bytes(workspace, task) == before
    revision = result["revision"]
    if mode == "summary":
        close_args = [*args, "task-close", "--base-revision", str(revision)]
    else:
        # Put the receipts outside the default closing budget.
        monkeypatch.setattr(usage, "_CLOSE_BYTES", 1)
        command = f"thaliris --root '{workspace}' --task-id {task} "
        if mode == "detail":
            command += f"task-close --base-revision {revision} --usage"
        else:
            from tests.test_judgment_groups import _observe, _page
            _observe(workspace, "observed")
            page = _page((workspace, task), capsys)
            assert "--close" in page["use"]
            revision = page["Task"]["revision"]
            decision = json.dumps({"groups": [[page["groups"][0]["key"], "unknown", "仍有缺口"]]}, ensure_ascii=False)
            command += f"task-judge --role controller --base-revision {revision} --json '{decision}' --close --usage roles"
        raw = lifecycle.handle_hook(workspace, "PreToolUse", _event(
            session_id=SESSION, tool_name="Bash", tool_input={"command": command, "shell": "powershell"}))
        updated = json.loads(raw)["hookSpecificOutput"]["updatedInput"]["command"]
        assert "--controller-session-id-hash " + owner in updated
        close_args = [token.strip("\"'") for token in shlex.split(updated, posix=False)][1:]

    reads, task_usage = [], usage.task_usage

    def traced(*args, detail=False):
        assert lock_events[-1] == "released"
        reads.append(detail)
        return task_usage(*args, detail=detail)

    monkeypatch.setattr(usage, "task_usage", traced)
    assert cli.main(close_args) == 0
    closed = json.loads(capsys.readouterr().out)
    assert reads == [mode != "summary"]
    report = closed["native_usage"]
    assert closed["status"] == "DONE" and report["responses"] == detail["responses"] == 2
    assert report["standard_credits"] == detail["standard_credits"] and report["coverage"] == "observed"
    assert ("totals" in report) == (mode == "detail")
    if mode == "judge-roles":
        assert report["by_role"] == view["by_role"]
        assert closed["revision"] == revision + 2 and closed["judgment"]["revision"] == revision + 1
        judgment, = closed["judgment"]["appended"]
        assert core.task_get(workspace, judgment)["object"]["outcome"] == "unknown"
        assert closed["evidence"]["unresolved_judgments_total"] == 1
    else:
        assert "by_role" not in report and "judgment" not in closed


def test_legacy_owner_rebinding_cannot_invent_a_window(evidence_task, monkeypatch):
    root, task = evidence_task
    path = lifecycle._lifecycle_path(root, task)
    ledger = lifecycle._load_lifecycle(path, task)
    ledger.pop("usage_started_at")
    lifecycle._write_capture(path, ledger)
    owner = ledger["owner_session_id_hash"]
    lifecycle.record_task_start_owner(root, task, owner)
    assert "usage_started_at" not in lifecycle._load_lifecycle(path, task)
    monkeypatch.setenv("CODEX_THREAD_ID", _event()["session_id"])
    monkeypatch.setattr(usage, "_files", lambda *args: pytest.fail("unbounded lookup"))
    result = codex_adapter.task_recovery(root, owner, usage=True)
    assert result["usage"] == {"coverage": "unknown"}
    for invalid in (None, "2025-01-01", "invalid"):
        assert usage.task_usage(root, core._load_state(root), {**ledger, "usage_started_at": invalid}) == {"coverage": "unknown"}
    assert codex_adapter.task_close(root, result["revision"])["native_usage"] == {"coverage": "unknown"}


def test_only_owner_can_read_detail_and_only_on_request(evidence_task, capsys, monkeypatch):
    root, task = evidence_task
    reads = []
    monkeypatch.setattr(usage, "task_usage", lambda *a, detail=False: reads.append(detail) or {"coverage": "unknown"})
    args = ["--root", str(root), "--task-id", task, "task-recovery", "--controller-session-id-hash"]
    owner = lifecycle._identity_hash(_event()["session_id"])
    assert cli.main([*args, hashlib.sha256(b"other").hexdigest(), "--usage"]) != 0
    capsys.readouterr()
    assert cli.main([*args, hashlib.sha256(b"other").hexdigest(), "--usage", "roles"]) != 0
    capsys.readouterr()
    assert cli.main([*args, owner, "--usage", "roles", "--predecessor"]) != 0
    capsys.readouterr()
    assert cli.main([*args, owner, "--usage", "bad"]) != 0
    capsys.readouterr()
    assert cli.main([*args, owner]) == 0
    capsys.readouterr()
    assert reads == []
    assert cli.main([*args, owner, "--usage"]) == 0
    assert json.loads(capsys.readouterr().out)["usage"]["coverage"] == "unknown"
    assert reads == [True]
    revision = str(core._load_state(root)["revision"])
    assert cli.main(["--root", str(root), "--task-id", task, "task-close", "--base-revision", revision]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "DONE" and result["native_usage"]["coverage"] == "unknown"
    assert reads == [True, False]


def test_usage_help_names_the_role_view(capsys):
    from tools import agent_tree_audit

    for main, args in ((cli.main, ["task-recovery"]), (cli.main, ["task-close"]),
                       (cli.main, ["task-judge"]), (agent_tree_audit.main, [])):
        with pytest.raises(SystemExit, match="0"):
            main([*args, "--help"])
        help_text = capsys.readouterr().out
        assert "--usage [roles]" in help_text and "--usage roles" in help_text


def test_entry_advice_does_not_repeat_after_compaction_or_go_to_child(evidence_task, monkeypatch):
    root, _ = evidence_task
    calls = []
    monkeypatch.setattr(usage, "context_hint", lambda home, session: calls.append(session) or "REPLAY COST")
    for source in ("compact", "startup", "clear", "resume"):
        payload = _event(source=source)
        raw = lifecycle.handle_hook(root, "SessionStart", payload)
        assert ("REPLAY COST" in raw) == (source == "resume")
        for extra in (dict(agent_id=CHILD), dict(fenced=True), dict(readonly=True)):
            assert "REPLAY COST" not in lifecycle.handle_hook(root, "SessionStart", {**payload, **extra})
    assert calls == [_event()["session_id"]]


def test_explicit_offline_audit_has_distinct_tree_scope(indexed, tmp_path, capsys):
    from tools import agent_tree_audit

    args = ["--root", SESSION, "--sessions-dir", str(tmp_path / "sessions"), "--from", START, "--usage"]
    assert agent_tree_audit.main(args) == 0
    raw = capsys.readouterr().out
    data = json.loads(raw)
    assert data["scope"] == "indexed native tree"
    assert data["responses"] == 6 and data["children"]["responses"] == 4
    assert "by_role" not in data
    assert agent_tree_audit.main([*args, "roles"]) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["by_role"]["unknown"]["responses"] == 4
    assert not {"controller", "children", "by_model", "failed_children", "totals"} & view.keys()
    for key in ("scope", "start", "end", "coverage", "responses", "standard_credits", "cached_credits",
                "missing_threads", "sampled_threads"):
        assert view[key] == data[key]
    for key in ("invalid_records", "unreadable_files", "unpriced_responses", "inferred_models", "duplicate_responses"):
        assert view[key] == data["totals"][key]
    with pytest.raises(SystemExit, match="2"):
        agent_tree_audit.main([*args, "bad"])
    capsys.readouterr()
    subtree = usage.indexed_usage(tmp_path, CHILD, START, None)
    assert set(subtree["by_role"]) == {"unknown"}
    assert subtree["controller"]["responses"] == 2
    assert data["failed_children"] is None
    assert not any(k in raw for k in (SESSION, CHILD, UNRELATED, str(tmp_path)))
    assert agent_tree_audit.main([*args, "--annotations", "unused"]) == 2
    assert "regular audit" in capsys.readouterr().err
    assert agent_tree_audit.main([*args, "--until", START]) == 2
    assert "later than" in capsys.readouterr().err


def test_role_view_reports_omissions_without_zero_pricing(indexed, tmp_path, capsys):
    from tools import agent_tree_audit

    sessions = tmp_path / "sessions"
    write(sessions / f"rollout-1-{SESSION}.jsonl", receipt(SESSION, 1),
          receipt(SESSION, 2, model=None), receipt(SESSION, 2), receipt(SESSION, 3, model="unknown"))
    write(sessions / f"rollout-1-{CHILD}.jsonl", dict(type="token_usage_record", payload=None),
          dict(type="response_item", timestamp=START, payload=dict(type="function_call", call_id="c")))
    (sessions / f"rollout-1-{UNRELATED}.jsonl").unlink()
    args = ["--root", SESSION, "--sessions-dir", str(sessions), "--from", START, "--usage=roles"]
    assert agent_tree_audit.main(args) == 0
    view = json.loads(capsys.readouterr().out)
    assert view["coverage"] == "partial" and view["missing_threads"] == 2
    assert view["invalid_records"] == view["unreadable_files"] == view["duplicate_responses"] == 1
    assert view["inferred_models"] == view["unpriced_responses"] == 1
    assert view["standard_credits"] == pytest.approx(2 * 1.0595)
    assert view["by_role"]["unknown"]["tool_calls"] == 1
    assert all(view["by_role"]["unknown"][key] is None for key in usage._CREDIT_FIELDS)


def test_role_totals_use_bound_roles_or_exact_native_profiles_once(indexed, tmp_path, monkeypatch):
    with sqlite3.connect(tmp_path / "state_5.sqlite") as db:
        db.execute("ALTER TABLE threads ADD COLUMN agent_role TEXT")
        db.executemany("UPDATE threads SET agent_role=? WHERE id=?", [
            (None, SESSION),
            ("thaliris-focused-implementer-xhigh", CHILD),
            ("thaliris-focused-implementer-astra-medium", UNRELATED),
        ])
    write(tmp_path / "sessions" / f"rollout-1-{CHILD}.jsonl", receipt(CHILD, 1),
          dict(type="response_item", timestamp=START, payload=dict(type="function_call", call_id="c")),
          receipt(CHILD, 2, model="unknown"))
    indexed["children"][0]["role"] = "implementer"
    reads = []

    def read_once(paths, **kwargs):
        reads.append(kwargs["thread_id"])
        return read_usage(paths, **kwargs)

    monkeypatch.setattr(usage, "read_usage", read_once)
    managed = usage.task_usage(tmp_path, {"created_at": START}, indexed, detail=True)
    assert sorted(reads) == sorted([SESSION, CHILD])
    assert set(managed["by_role"]) == {"controller", "implementer"}
    assert managed["by_role"]["implementer"] == dict(
        responses=2, tool_calls=1, unpriced_responses=1, uncached_credits=0.01,
        cached_credits=0.9995, output_credits=0.05, standard_credits=1.0595)
    reads.clear()
    offline = usage.indexed_usage(tmp_path, SESSION, START, None)
    assert sorted(reads) == sorted([SESSION, CHILD, UNRELATED])
    assert set(offline["by_role"]) == {"controller", "focused-implementer"}
    assert offline["by_role"]["focused-implementer"]["responses"] == 4
    subtree = usage.indexed_usage(tmp_path, CHILD, START, None)
    assert set(subtree["by_role"]) == {"focused-implementer"}
    assert subtree["controller"]["responses"] == 2
    for field, total in offline["by_role"]["controller"].items():
        assert sum(row[field] for row in offline["by_role"].values()) == pytest.approx(offline["totals"][field])

    with sqlite3.connect(tmp_path / "state_5.sqlite") as db:
        db.executemany("UPDATE threads SET agent_role=? WHERE id=?", [
            (CHILD, CHILD), ("controller", UNRELATED), ("thaliris-reviewer", SESSION)
        ])
    indexed["children"][0]["role"] = CHILD
    managed = usage.task_usage(tmp_path, {"created_at": START}, indexed, detail=True)
    offline = usage.indexed_usage(tmp_path, SESSION, START, None)
    assert set(managed["by_role"]) == {"controller", "unknown"}
    assert set(offline["by_role"]) == {"reviewer", "unknown"}
    for report in (managed, offline):
        assert report["controller"]["responses"] == 2
        assert CHILD not in json.dumps(report)
