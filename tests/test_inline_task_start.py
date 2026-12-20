"""A literal contract follows the same admission and navigation rules as a file."""
import json
import os
import shlex
import shutil
import subprocess

import pytest

from thaliris import core
from thaliris_codex import cli, lifecycle, task_authority
from tests.test_observation_shell_transport import _literal, _shell_entry
from tests.test_repository_association import cross_project_start, evidence_task
from tests.test_task_authority import workspace


INTENT = {
    "human_instruction": "Repair 雪's example: $(New-Item bad) %PATH% & apply_patch ; > output",
    "boundary": r"C:\AI PROJECT\Example",
    "invariants": 'Keep "quoted" text',
    "acceptance": "Focused checks pass",
}


def _start(root, runner="thaliris"):
    literal = _literal(json.dumps(INTENT, ensure_ascii=False), "powershell")
    command = f"{runner} --root '{root}' task-start 'Repair example' --authority-json {literal}"
    return {"session_id": "native-session", "tool_name": "exec_command", "cwd": str(root),
            "tool_input": {"cmd": command, "shell": "powershell", "workdir": str(root)}}


def _pre(root, request):
    return lifecycle.handle_hook(root, "PreToolUse", request, lifecycle.MANAGED_HOOK_ABI)


@pytest.fixture
def pinned(workspace, monkeypatch):
    runner, _ = _shell_entry(workspace, monkeypatch)
    return _start(workspace, f"& '{runner}'")


def _updated(root, request):
    result = json.loads(_pre(root, request))["hookSpecificOutput"]
    assert result["permissionDecision"] == "allow", result
    updated = result["updatedInput"]
    assert updated["workdir"] == request["tool_input"]["workdir"]
    command = updated["cmd"]
    assert "utf8-base64:" in command and "New-Item" not in command
    assert command.count("--session-id") == 1 and request["session_id"] in command
    return command


def _check_start(root, session, result):
    assert result["ok"] and result["task_authority"]["host_actor_assurance"] == "UNKNOWN"
    assert lifecycle._associated_task(root, {"session_id": session}) == result["task_id"]
    core.select_task(root, result["task_id"])
    anchor = task_authority.check(root)
    assert anchor["contract"] == {**INTENT, "execution_mode": "delegated"}
    assert anchor["origin_session_hash"] == lifecycle._identity_hash(session)
    assert lifecycle.active_controller_owner(root, result["task_id"]) == anchor["origin_session_hash"]


@pytest.mark.skipif(os.name != "nt" or not shutil.which("pwsh"), reason="Windows PowerShell and .cmd")
def test_powershell_start_preserves_literal_and_binds_current_session(workspace, pinned):
    request = pinned
    request["tool_input"]["cmd"] += "\r\n"
    command = _updated(workspace, request)
    result = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
                            cwd=workspace, capture_output=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    _check_start(workspace, request["session_id"], json.loads(result.stdout))
    assert not (workspace / "bad").exists() and not (workspace / "output").exists()


def test_inline_start_routes_to_exact_second_project(evidence_task, cross_project_start, capsys):
    root, _ = evidence_task
    target, _, original = cross_project_start
    previous = task_authority.check(root)
    request = _start(target, original["tool_input"]["cmd"].split(" --root ")[0])
    request.update(cwd=str(root), session_id=original["session_id"])
    command = _updated(root, request)
    assert cli.main(shlex.split(command)[2:]) == 0
    _check_start(target, request["session_id"], json.loads(capsys.readouterr().out))
    assert lifecycle._associated_repository_root(root, request) == target
    assert "ASSOCIATION_UNKNOWN" not in lifecycle.handle_hook(root, "PostToolUse", request)
    assert task_authority.check(root) == previous


def test_inline_start_keeps_existing_fence(evidence_task, cross_project_start):
    root, _ = evidence_task
    target, _, original = cross_project_start
    request = _start(target, original["tool_input"]["cmd"].split(" --root ")[0])
    request.update(cwd=str(root), session_id=original["session_id"])
    session = lifecycle._identity_hash(request["session_id"])
    task_authority.write(root, {**task_authority.read(root), "fenced_sessions": [session]})
    assert "ASSOCIATION_UNKNOWN" in _pre(root, request)
    assert task_authority.read(target) is None


def test_inline_start_never_invents_or_overrides_actor(workspace, pinned):
    request = pinned
    assert "deny" in _pre(workspace, _start(workspace))
    for actor in ({"agent_id": "child"}, {"agent_type": "thaliris-implementer"}, {"agentId": "child"},
                  {"readonly": True}, {"fenced": True}, {"session_id": None}, {"session_id": "x; echo bad"}):
        assert "deny" in _pre(workspace, {**request, **actor})
    assert "deny" in lifecycle.handle_hook(workspace, "PreToolUse", request, "wrong-abi")
    assert "deny" in _pre(workspace, {**request, "tool_input": {**request["tool_input"], "command": "other"}})
    assert "deny" in _pre(workspace, {**request, "tool_name": "unrelated_tool"})
    for selector in ("--session-id wrong", "--session-id native-session --session-id native-session",
                     "--task-id wrong"):
        cmd = request["tool_input"]["cmd"].replace("task-start", selector + " task-start")
        assert "deny" in _pre(workspace, {**request, "tool_input": {**request["tool_input"], "cmd": cmd}})


def test_inline_start_does_not_accept_compound_commands(workspace, pinned):
    request = pinned
    cmd = request["tool_input"]["cmd"]
    for unsafe in ("Set-Content a b; " + cmd, cmd + " > file", cmd + "; New-Item bad", cmd + " $(New-Item bad)",
                   cmd + "\nNew-Item bad", cmd + " | Set-Content bad", cmd + " --authority-contract other"):
        result = _pre(workspace, {**request, "tool_input": {**request["tool_input"], "cmd": unsafe}})
        assert "deny" in result and "updatedInput" not in result, (unsafe, result)


def test_inline_errors_point_to_the_contract_file_flag(workspace, pinned, capsys):
    tools = pinned["tool_input"]
    for invalid in ("'{bad}'", "'{\"quote\":\"’\"}'", "$contract"):
        command = tools["cmd"].partition(" --authority-json ")[0] + " --authority-json " + invalid
        result = _pre(workspace, {**pinned, "tool_input": {**tools, "cmd": command}})
        assert "deny" in result and "--authority-contract" in result
    assert cli.main(["--root", str(workspace), "--session-id", "current", "task-start",
                     "Repair", "--authority-json", "{bad}"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert "--authority-json" in result["error"] and "--authority-contract" in result["recovery"]


def test_inline_cli_rejects_invalid_or_ambiguous_intent_before_writes(workspace):
    base = ["--root", str(workspace), "--session-id", "current", "task-start", "Repair", "--authority-json"]
    for args in (["{}"], ["not-json"], ["[]"], [json.dumps({**INTENT, "execution_mode": "invented"})],
                 [json.dumps(INTENT), "--authority-contract", "other.json"]):
        assert cli.main([*base, *args]) == 2
    assert cli.main([*base[:2], *base[4:], json.dumps(INTENT)]) == 2
    assert task_authority.read(workspace) is None and not core._state_path(workspace).exists()
