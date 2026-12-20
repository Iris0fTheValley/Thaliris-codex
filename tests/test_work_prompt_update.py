"""Run an owner-requested local preference merge through Hook and CLI."""
import hashlib
import json
import os
import re

import pytest

from thaliris import core
from thaliris_codex import cli, lifecycle, runtime_identity, task_authority, work_prompts
from tests.test_evidence_continuity_adapter import _event, _register_requirement, evidence_task


@pytest.fixture
def request_update(evidence_task, monkeypatch, capsys, pinned_test_thaliris):
    root, task_id = evidence_task
    exe, digest = pinned_test_thaliris
    contents = runtime_identity.manifest_bytes(exe)
    identity = runtime_identity.manifest_identity(contents)
    manifest = root / runtime_identity.MANIFEST_NAME
    manifest.write_bytes(contents)
    runner = root / lifecycle.HOST_RUN_SCRIPT_NAME
    runner.write_bytes(lifecycle.host_run_script_bytes(exe, identity))
    monkeypatch.setenv(lifecycle.THALIRIS_EXECUTABLE_ENV, str(exe))
    monkeypatch.setenv(lifecycle.THALIRIS_EXECUTABLE_SHA256_ENV, digest)
    monkeypatch.setenv(lifecycle.THALIRIS_RUNTIME_SHA256_ENV, identity)
    monkeypatch.setenv("THALIRIS_INSTALL_MANIFEST", str(manifest))
    revision = core._load_state(root)["revision"]
    source = work_prompts._home() / "private source.json"
    source.parent.mkdir()
    source.write_text('{"review":"private entry 雪"}', encoding="utf-8")
    prefix = "& " if os.name == "nt" else ""
    command = (f"{prefix}'{runner}' --root '{root}' work-prompts-update --base-revision {revision}"
               f" --input '{source}' --current-user-intent")
    args = ["--root", str(root), "work-prompts-update", "--base-revision", str(revision),
            "--input", str(source), "--current-user-intent"]

    def hook(line=command, *, abi=lifecycle.MANAGED_HOOK_ABI, **actor):
        event = _event(tool_name="exec_command", tool_input={"cmd": line}, **actor)
        raw = lifecycle.handle_hook(root, "PreToolUse", event, abi)
        assert "private entry" not in raw
        return json.loads(raw)["hookSpecificOutput"] if raw else {}

    def run(apply=None, *, expected=0, argv=None, admit=True):
        line = command if apply is None else command + " --apply " + apply
        if admit:
            decision = hook(line)
            assert decision.get("permissionDecision") == "allow", decision
            extra = decision["updatedInput"]["cmd"].removeprefix(line).split()
            assert extra[:3] == ["--task-id", task_id, "--prompt-ticket"]
            assert re.fullmatch("[0-9a-f]{64}", extra[3])
            run.extra = extra
        values = argv if argv is not None else args + ([] if apply is None else ["--apply", apply])
        status = cli.main(values + (run.extra if admit else []))
        raw = capsys.readouterr().out
        assert "private entry" not in raw
        assert status == expected, raw
        return json.loads(raw)

    run.command, run.hook, run.args = command, hook, args
    run.root, run.source, run.target = root, source, work_prompts._path()
    return run


def test_preview_apply_backup_and_repeat(request_update):
    run = request_update
    target = run.target
    target.parent.mkdir()
    prior = b'\xef\xbb\xbf{"implement":"old","review":"before"}\r\n'
    target.write_bytes(prior)
    plan = run()
    assert plan["status"] == "PREVIEW" and plan["changed"] == ["review"]
    assert plan["append_to_command"] == "--apply " + plan["plan_sha256"]
    assert plan["prior_sha256"] == hashlib.sha256(prior).hexdigest() and target.read_bytes() == prior
    receipt = run(plan["plan_sha256"])
    assert receipt["status"] == "APPLIED" and (target.parent / receipt["backup"]).read_bytes() == prior
    assert receipt["result_sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert work_prompts.context(run.root, "review").endswith("private entry 雪")
    assert work_prompts.context(run.root, "implement").endswith("old")
    assert run(run()["plan_sha256"])["status"] == "UNCHANGED"
    assert not any(b"private entry" in path.read_bytes() for path in (run.root / ".context").rglob("*") if path.is_file())
    assert task_authority.check(run.root)


def test_preview_with_explicit_current_session_and_task(request_update):
    run = request_update
    task = core.selected_task(run.root)
    session = _event()["session_id"]
    selectors = ["--session-id", session, "--task-id", task]
    line = run.command.replace(" work-prompts-update", " " + " ".join(selectors) + " work-prompts-update")
    assert run.hook(line.replace(session, "another-session"))["permissionDecision"] == "deny"
    assert run.hook(line.replace("--session-id", f"--session-id {session} --session-id"))["permissionDecision"] == "deny"
    decision = run.hook(line)
    assert decision["permissionDecision"] == "allow"
    extra = decision["updatedInput"]["cmd"].removeprefix(line).split()
    assert extra[0] == "--prompt-ticket"
    result = run(argv=selectors + run.args + extra, admit=False)
    assert result["status"] == "PREVIEW" and not run.target.exists()


def test_new_target_and_ticket_binding(request_update):
    run = request_update
    assert "TICKET_REQUIRED" in str(run(argv=run.args, admit=False, expected=2))
    plan = run()
    assert plan["prior_sha256"] == "ABSENT" and not run.target.parent.exists()
    assert "TICKET_REQUIRED" in str(run(argv=run.args + run.extra, admit=False, expected=2))
    assert "TICKET_REQUIRED" in str(run(argv=run.args + ["--apply", plan["plan_sha256"]], expected=2))
    assert not run.target.exists()
    assert run(plan["plan_sha256"])["status"] == "APPLIED"
    assert "STALE_PLAN" in str(run(plan["plan_sha256"], expected=2))


def test_only_direct_pinned_current_owner_and_explicit_request(request_update, monkeypatch):
    run = request_update
    for actor in ({"agent_id": "child", "agent_type": "thaliris-implementer"}, {"readonly": True},
                  {"fenced": True}, {"session_id": None}, {"session_id": "other"}, {"abi": None}):
        assert run.hook(**actor).get("permissionDecision") == "deny", actor
    for line in (run.command + " --prompt-ticket forged", run.command + " --input extra",
                 run.command + " --current-user-intent", run.command + " --task-id other",
                 run.command.replace("--current-user-intent", ""), run.command + " ; echo more",
                 "thaliris work-prompts-update --current-user-intent"):
        assert run.hook(line).get("permissionDecision") == "deny", line
    monkeypatch.setenv("THALIRIS_FOREIGN_CHILD", "1")
    assert run.hook().get("permissionDecision") == "deny"
    assert "foreign" in str(run(admit=False, expected=2)).lower()
    assert not run.target.exists()


def test_stale_revision_and_expired_admission(request_update, monkeypatch):
    run = request_update
    with monkeypatch.context() as patch:
        from thaliris_codex import xhost
        patch.setattr(xhost, "TICKET_LIFETIME_NS", -1)
        assert "TICKET_REQUIRED" in str(run(expected=2))
    _register_requirement(run.root)
    assert run.hook().get("permissionDecision") == "deny"
    assert not run.target.exists()


@pytest.mark.parametrize("side", ["source", "target"])
def test_stale_malformed_or_linked_inputs_are_never_replaced(request_update, side):
    run = request_update
    run.target.parent.mkdir()
    run.target.write_bytes(b"{}")
    selected = getattr(run, side)
    plan = run()["plan_sha256"]
    selected.write_bytes(selected.read_bytes() + b" ")
    assert "STALE_PLAN" in str(run(plan, expected=2))
    damaged = b'{"review":"private entry","review":"duplicate","design":"valid"}'
    selected.write_bytes(damaged)
    for apply in (None, plan):
        error = str(run(apply, expected=2))
        assert f"invalid work prompt {side} entry 2, duplicate work key" in error
        assert selected.read_bytes() == damaged
    selected.write_bytes(b'{"review":"private entry","secret-name":"private entry"}')
    error = str(run(expected=2))
    assert f"invalid work prompt {side} entry 2, unknown work key" in error
    assert "secret-name" not in error
    selected.write_bytes(b'{"review":"private entry"}')
    os.link(selected, selected.with_suffix(".linked"))
    assert "unsafe work prompt" in str(run(expected=2))
    assert selected.read_bytes() == b'{"review":"private entry"}'


def test_stale_during_backup_preserves_external_edit(request_update, monkeypatch):
    run = request_update
    run.target.parent.mkdir()
    run.target.write_bytes(b"{}")
    plan = run()["plan_sha256"]
    write = core._atomic_write

    def concurrent_write(path, data):
        write(path, data)
        if path.name.startswith("work-prompts.json.backup-"):
            run.target.write_bytes(b'{"verify":"external"}')

    monkeypatch.setattr(core, "_atomic_write", concurrent_write)
    assert "STALE_PLAN" in str(run(plan, expected=2))
    assert run.target.read_bytes() == b'{"verify":"external"}'


def test_backup_conflict_and_direct_writes_refused(request_update):
    run = request_update
    run.target.parent.mkdir()
    run.target.write_bytes(b"{}")
    plan = run()
    backup = run.target.with_suffix(".json.backup-" + plan["prior_sha256"])
    backup.write_bytes(b"occupied")
    assert "backup conflict" in str(run(plan["plan_sha256"], expected=2))
    for path in (run.target, backup):
        assert run.hook(f"Set-Content '{path}' forged").get("permissionDecision") == "deny"
    assert run.target.read_bytes() == b"{}" and backup.read_bytes() == b"occupied"


def test_damaged_authority_cannot_issue_admission(request_update):
    run = request_update
    path = lifecycle._lifecycle_path(run.root, core.selected_task(run.root))
    path.write_bytes(path.read_bytes() + b" ")
    assert run.hook().get("permissionDecision") == "deny"
    assert not run.target.exists()
