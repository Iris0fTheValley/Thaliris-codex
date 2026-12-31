"""The owning Controller can request two separate commits in one CLI call."""
import json
import shlex

import pytest

from thaliris import core
from thaliris_codex import cli, codex_adapter, lifecycle, project_identity, task_authority, usage_projection
from tests.test_evidence_continuity_adapter import _event, _identity, _invoke_hook_command, _spawn, evidence_task
from tests.test_verification_first_adapter import (
    OWNER_HASH, _check, _declare, _judge, _local_fact, _revision, _run, _state, typed_task,
)

OWNER = ("--controller-session-id-hash", OWNER_HASH)


def test_judge_gate_then_close_gate_have_independent_overrides(typed_task, capsys, monkeypatch):
    root, task = typed_task
    assert _declare(root, task, capsys, _check())[0] == 0
    observation = _local_fact(root)
    before = _revision(root)
    judge = (root, task, capsys, "J1", "R1", [observation], "--close", "--usage", *OWNER)
    monkeypatch.setattr(usage_projection, "task_usage", lambda *a, **kw: pytest.fail("premature usage read"))
    code, denied = _judge(*judge)
    assert code == 2 and denied["code"] == "VERIFICATION_WITHHELD" and "judgment" not in denied
    assert _revision(root) == before and _state(root)["status"] == "ACTIVE"
    code, blocked = _judge(*judge, "--override-reason", "judgment only")
    assert code == 2 and not blocked["ok"] and blocked["code"] == "VERIFICATION_WITHHELD"
    assert blocked["details"]["operation"] == "close" and "only task-close" in blocked["recovery"]
    assert blocked["judgment"]["appended"] == ["J1"] and blocked["judgment"]["revision"] == before + 1
    assert _revision(root) == before + 1 and _state(root)["status"] == "ACTIVE"
    assert core.task_get(root, "J1")["object"]["override_reason"] == "judgment only"
    assert task_authority.check(root)["status"] == "ACTIVE"
    assert "identity_offer" not in blocked and "native_usage" not in blocked
    code, green = _run(root, task, capsys, "task-verify", "--role", "controller", "--check", "C1", *OWNER)
    assert code == 0 and green["result"]["fresh"]
    monkeypatch.setattr(usage_projection, "task_usage", lambda *a, **kw: {"coverage": "unknown"})
    code, closed = _run(root, task, capsys, "task-close", "--base-revision", str(green["revision"]))
    assert code == 0 and closed["closure"]["gate"] == "clear"
    assert len(_state(root)["evidence_continuity"]["judgments"]) == 1


def test_open_native_work_still_blocks_closure(typed_task, capsys):
    root, task = typed_task
    _spawn(root, "investigator", "still-running")
    obs = _local_fact(root, requirement="R2")
    code, blocked = _judge(root, task, capsys, "J1", "R2", [obs], "--close", *OWNER)
    assert code == 2 and blocked["code"] == "TASK_NATIVE_EXECUTION_RISK"
    assert blocked["details"]["base_revision"] == blocked["judgment"]["revision"] == _revision(root)
    assert blocked["details"]["closed"] is False and "blockers" in blocked["recovery"]
    assert _state(root)["status"] == "ACTIVE"


def test_explicit_selection_and_owner_precede_either_write(typed_task, capsys, monkeypatch):
    root, task = typed_task
    obs = _local_fact(root, requirement="R2")
    rev = str(_revision(root))
    judge = ("task-judge", "--role", "controller", "--base-revision", rev, "--json", json.dumps({
        "id": "J1", "candidate": "C1", "requirement_ref": "R2", "observation_refs": [obs],
        "outcome": "satisfied", "reasoning": "reviewed"}))
    code, refused = _run(root, task, capsys, *judge, "--usage")
    assert code == 2 and "--close" in refused["error"]
    code, refused = _run(root, task, capsys, *judge, "--close", *OWNER, "--role", "investigator")
    assert code == 2 and "only Controller" in refused["error"]
    code, refused = _run(root, task, capsys, *judge, "--close", *OWNER, "--base-revision", "1")
    assert code == 2 and refused["code"] == "TASK_REVISION_CONFLICT" and "judgment" not in refused
    monkeypatch.setattr(lifecycle, "_associated_task", lambda *args: task)
    assert cli.main(["--root", str(root), "--session-id", "associated", *judge, "--close", *OWNER]) == 2
    assert "--task-id" in capsys.readouterr().out
    for command in [(*judge, "--close"), ("task-close", "--base-revision", rev, "--usage")]:
        for actor, error in [((), "IDENTITY_NOT_INJECTED"), ((OWNER[0], "0" * 64), "NOT_OWNER")]:
            code, refused = _run(root, task, capsys, *command, *actor)
            assert code == 2 and refused["code"] == "THALIRIS_CONTROLLER_" + error
    assert str(_revision(root)) == rev and _state(root)["status"] == "ACTIVE"
    for command in ("task-judge --role controller --close", "task-close --usage roles"):
        line = f"thaliris --root '{root}' --task-id {task} {command} --base-revision {rev}"
        for actor in (_identity("investigator", "unknown-child"), _event(readonly=True)):
            assert "deny" in _invoke_hook_command(root, actor, line)[0]


@pytest.mark.parametrize("change, error", [("revision", "TASK_REVISION_CONFLICT"),
                                           ("selection", "TASK_IDENTITY_CONFLICT"),
                                           ("authority", None),
                                           ("owner", "THALIRIS_CONTROLLER_NOT_OWNER")])
def test_close_rechecks_owner_and_exact_judgment_revision(typed_task, capsys, monkeypatch, change, error):
    root, task = typed_task
    obs = _local_fact(root, requirement="R2")
    before, close = _revision(root), codex_adapter.task_close

    def race(*args, **kwargs):
        if change == "revision":
            _local_fact(root, "late", "R2")
        elif change == "selection":
            core.select_task(root, None)
        elif change == "authority":
            # An authority error may precede task_close's own identity check.
            core.select_task(root, None)
            raise ValueError("TASK_AUTHORITY_STATE_CHANGED")
        else:
            monkeypatch.setattr(lifecycle, "_session_fenced", lambda *_: True)
        return close(*args, **kwargs)

    monkeypatch.setattr(codex_adapter, "task_close", race)
    code, blocked = _judge(root, task, capsys, "J1", "R2", [obs], "--close", *OWNER)
    core.select_task(root, task)
    assert code == 2 and blocked.get("code") == error and blocked["judgment"]["revision"] == before + 1
    assert _state(root)["status"] == "ACTIVE" and "only task-close" in blocked["recovery"]
    if change == "revision":
        assert "changes_since" in blocked["details"] and _revision(root) == before + 2
    elif change in {"selection", "authority"}:
        assert not {"evidence", "Verification", "Claims"}.intersection(blocked)


def test_failed_checkpoint_preserves_judgment_receipt_and_prevents_close(typed_task, capsys, monkeypatch):
    root, task = typed_task
    obs = _local_fact(root, requirement="R2")
    before = _revision(root)

    def unavailable(root):
        raise OSError("checkpoint unavailable")

    monkeypatch.setattr(task_authority, "checkpoint", unavailable)
    monkeypatch.setattr(codex_adapter, "task_close", lambda *a, **kw: pytest.fail("close after failed checkpoint"))
    code, blocked = _judge(root, task, capsys, "J1", "R2", [obs], "--close", *OWNER)
    assert code == 2 and blocked["error"] == "checkpoint unavailable"
    assert blocked["code"] == "TASK_AUTHORITY_CHECKPOINT_FAILED" and "reconcile authority" in blocked["recovery"]
    assert "retry" not in blocked["recovery"].lower()
    assert blocked["judgment"]["revision"] == _revision(root) == before + 1 and _state(root)["status"] == "ACTIVE"


@pytest.mark.parametrize("combined", [False, True])
def test_failed_close_checkpoint_retains_done_and_forbids_replay(typed_task, capsys, monkeypatch, combined):
    root, task = typed_task
    obs = _local_fact(root, requirement="R2")
    before, checkpoint = _revision(root), task_authority.checkpoint

    def fail_after_close(root):
        if core.task_state(root)["status"] == "DONE":
            raise OSError("close checkpoint unavailable")
        checkpoint(root)

    monkeypatch.setattr(task_authority, "checkpoint", fail_after_close)
    monkeypatch.setattr(usage_projection, "task_usage", lambda *a, **kw: pytest.fail("unpublished close"))
    if combined:
        code, result = _judge(root, task, capsys, "J1", "R2", [obs], "--close", "--usage", *OWNER)
        assert result["judgment"]["revision"] == before + 1 and result["judgment"]["appended"] == ["J1"]
    else:
        code, result = _run(root, task, capsys, "task-close", "--base-revision", str(before))
        assert "judgment" not in result
    assert code == 2 and not result["ok"] and result["code"] == "TASK_AUTHORITY_CHECKPOINT_FAILED"
    assert result["status"] == _state(root)["status"] == "DONE" and result["task_id"] == task
    assert result["revision"] == _revision(root) == before + 1 + combined
    assert "status" in result["changed"] and result["surfaced"]
    assert "reconcile authority" in result["recovery"] and "retry" not in result["recovery"].lower()
    assert task_authority.read(root)["status"] == "ACTIVE"
    with pytest.raises(ValueError, match="TASK_AUTHORITY_STATE_CHANGED"):
        task_authority.check(root)


def test_reporting_failures_preserve_published_receipts(typed_task, capsys, monkeypatch):
    root, task = typed_task
    obs = _local_fact(root, requirement="R2")
    before, load = _revision(root), lifecycle._load_lifecycle

    def snapshot(*args, **kwargs):
        if core.task_state(root)["status"] == "DONE":
            raise OSError("post-commit lifecycle unavailable")
        return load(*args, **kwargs)

    def unavailable(*args, **kwargs):
        raise OSError("optional reporting unavailable")

    def offer(*args):
        monkeypatch.setattr(core, "evidence_summary", unavailable)
        raise OSError("identity offer unavailable")

    monkeypatch.setattr(lifecycle, "_load_lifecycle", snapshot)
    monkeypatch.setattr(project_identity, "offer", offer)
    monkeypatch.setattr(usage_projection, "task_usage", unavailable)
    code, result = _judge(root, task, capsys, "J1", "R2", [obs], "--close", "--usage", *OWNER)
    assert code == 0 and result["status"] == task_authority.read(root)["status"] == "DONE"
    assert result["revision"] == before + 2 and result["judgment"]["revision"] == before + 1
    assert result["native_usage"] == {"coverage": "unknown"} and result["identity_offer_status"] == "UNKNOWN"
    assert result["evidence"] == {"status": "UNKNOWN"}
    assert "recovery" not in result


def test_close_flags_are_exact_and_compound_forms_never_receive_identity(typed_task, capsys):
    root, task = typed_task
    obs = _local_fact(root, requirement="R2")
    before = _revision(root)
    judge = ("task-judge", "--role", "controller", "--base-revision", str(before), "--json", json.dumps({
        "id": "J1", "candidate": "C1", "requirement_ref": "R2", "observation_refs": [obs],
        "outcome": "satisfied", "reasoning": "reviewed"}))
    close = ("task-close", "--base-revision", str(before))
    for args in [(*judge, "--cl", *OWNER), (*judge, "--close", "--us", *OWNER), (*close, "--us=roles", *OWNER),
                 (*close, "--usage", "--controller-session-id", OWNER_HASH)]:
        code, result = _run(root, task, capsys, *args)
        assert code == 2 and "unrecognized arguments" in result["error"]
    assert _revision(root) == before
    # Exact option handling is scoped to the two closing subparsers.
    parser = cli._parser()
    assert parser.parse_args(["task-recovery", "--us", "roles"]).usage == "roles"
    assert parser.parse_args(["task-update", "--rol", "controller", "--base", "1", "--js", "{}"]).json == "{}"
    for args, flag in [(judge, "--close"), (close, "--usage=roles")]:
        command = shlex.join(["thaliris", "--root", str(root), "--task-id", task, *args])
        assert not _invoke_hook_command(root, _event(), command + "; echo ok")[0]
        with_hash = f"{command} {flag} {OWNER[0]} {OWNER_HASH}"
        assert "NOT_OWNER" in _invoke_hook_command(root, _event(session_id="other"), with_hash)[0]
        for hidden in [f"echo ok; {with_hash}", f"{with_hash} > out", f"{command} '{flag}' | cat"]:
            denied = _invoke_hook_command(root, _event(), hidden)[0]
            assert "CONTROLLER_IDENTITY_NOT_INJECTED" in denied and "updatedInput" not in denied
    raw = _invoke_hook_command(root, _event(), command + " '--usage=roles'")[0]
    updated = json.loads(raw)["hookSpecificOutput"]["updatedInput"]["command"]
    assert shlex.split(updated)[-2:] == list(OWNER)
    assert cli.main(shlex.split(updated)[1:]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "DONE"


def test_missing_usage_does_not_block_close_or_hide_identity_offer(typed_task, capsys, monkeypatch):
    root, task = typed_task
    obs = _local_fact(root, requirement="R2")
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.setattr(project_identity, "offer", lambda root, key: "offer" if key == OWNER_HASH else None)
    code, closed = _judge(root, task, capsys, "J1", "R2", [obs], "--close", "--usage", *OWNER)
    assert code == 0 and closed["identity_offer"] == "offer" and closed["status"] == "DONE"
    assert closed["native_usage"] == {"coverage": "unknown"}
    surfaced = {item["requirement"]: item for item in closed["surfaced"]}
    assert surfaced["R1"]["reason"] == "no-declared-check" and surfaced["R2"]["latest_judgment"]["id"] == "J1"
    assert closed["judgment"]["appended"] == ["J1"] and closed["task_id"] == task
