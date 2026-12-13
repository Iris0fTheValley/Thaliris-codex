"""Selected audit failures replayed without executing the recorded commands."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from thaliris import core
from thaliris_codex import lifecycle, repository_association, write_detection
from tests.test_nested_scanner import active, event, spawn, start, state


_FIXTURE = Path(__file__).with_name("fixtures") / "session_audit_hook_20261124.json"
SAMPLES = {entry["id"]: entry for entry in json.loads(_FIXTURE.read_text(encoding="utf-8"))["samples"]}


def shell(command, actor=None):
    return {**(actor or event()), "tool_name": "Bash", "tool_input": {"command": command}}


def repository_unavailable(*args, **kwargs):
    raise ValueError("repository association unavailable")


def test_observation_source_does_not_need_video_repository_association(active, monkeypatch):
    sample = SAMPLES["video_execution_wait"]
    recorded_runner = sample["command"].split("'")[1]
    runner = active / "thaliris-run.cmd"
    runner.touch()
    monkeypatch.setattr(lifecycle, "_trusted_installed_runner", lambda trusted: runner)
    command = sample["command"].replace(recorded_runner, str(runner))
    actor = {"session_id": "unassociated", "agent_id": "reader", "agent_type": "thaliris-verifier"}
    call = shell(command, actor)
    assert lifecycle._context_operation(call) == "execution-wait"
    assert lifecycle._execution_wait_retrieval(call)
    assert lifecycle.handle_hook(active, "PreToolUse", call) == ""
    monkeypatch.setattr(repository_association, "resolve", repository_unavailable)
    assert lifecycle.handle_hook(active, "PreToolUse", call) == ""
    assert "FENCED_ACTOR" in lifecycle.handle_hook(active, "PreToolUse", {**call, "fenced": True})
    assert not lifecycle._execution_wait_retrieval(shell(command + " | Set-Content output.txt", actor))
    assert not lifecycle._execution_wait_retrieval(shell("thaliris execution-wait run", actor))


@pytest.mark.parametrize("sample_id", ["reviewer_search", "verifier_search"])
def test_recorded_search_is_readonly_even_with_unknown_association(active, monkeypatch, sample_id):
    sample = SAMPLES[sample_id]
    actor = start(active, role=sample["agent_type"].removeprefix("thaliris-"), agent=sample_id)
    call = shell(sample["command"], actor)
    assert lifecycle.handle_hook(active, "PreToolUse", call) == ""
    monkeypatch.setattr(repository_association, "resolve", repository_unavailable)
    assert lifecycle.handle_hook(active, "PreToolUse", call) == ""
    managed = spawn(actor)
    assert "REPOSITORY_ASSOCIATION_UNKNOWN" in lifecycle.handle_hook(active, "PreToolUse", managed)


@pytest.mark.parametrize("command", [
    "grep -E 'writeFile|mkdir' file",
    "git status -- mkdir",
    "git diff -- mkdir",
    "git log --grep='writeFile|mkdir'",
    "git log --grep='mkdir' 2>&1",
    "git show HEAD:mkdir",
    "git grep -e -- --name-only -- src/thaliris_codex/write_detection.py",
    "git grep -e pattern -- --open-files-in-pager=some-filter",
    "git grep -f patterns -- --textconv",
    ["rg", "-n", "writeFile|mkdir", "file"],
    "rg 'text > mkdir' file",
    "rg -n -e '--pre' -- file",
    "rg -ne '--hostname-bin' -- file",
    "rg -n -- --pre file",
    "rg --line-number -- '--hostname-bin' file",
    "rg -n 'thaliris task-verify' notes.txt",
])
def test_readonly_search_arguments_are_data(active, command):
    assert lifecycle.handle_hook(active, "PreToolUse", shell(command, {"readonly": True})) == ""


@pytest.mark.parametrize("command", [
    "rg 'mkdir' file | Set-Content output.txt",
    "rg 'mkdir' file; mkdir output",
    "rg 'mkdir' file | Add-Content output.txt",
    "rg 'mkdir' file 2>&1 | Add-Content output.txt",
    "rg 'mkdir' file > output.txt",
    "rg --pre=some-filter 'mkdir' file",
    "rg --hostname-bin=some-filter 'mkdir' file",
    "rg -n -e '--' --pre some-filter file",
    "rg -ne '--' --hostname-bin some-filter file",
    "rg -n --regexp '--' --pre=some-filter file",
    ["rg", "-n", "-e", "--", "--pre", "some-filter", "file"],
    "rg -nz compressed file.gz",
    "git diff --output=output.txt",
    "git diff --ext-diff",
    "git grep --open-files-in-pager=some-filter text",
    "git grep -e -- -Osome-filter text",
    "git grep -e -- --open-files-in-pager=some-filter text",
    "git grep -e -- --textconv text",
    "git grep -f -- -Osome-filter text",
    "git grep -f -- --open-files-in-pager=some-filter text",
    "git grep -f -- --textconv text",
    "git -c diff.external=some-filter diff",
])
def test_real_writes_and_execution_options_remain_visible(active, command):
    assert "READONLY_ACTOR" in lifecycle.handle_hook(active, "PreToolUse", shell(command, {"readonly": True}))


@pytest.mark.parametrize(("args", "expected"), [
    (["grep", "-e", "--", "--open-files-in-pager=some-filter", "text"], True),
    (["grep", "-f", "--", "--open-files-in-pager=some-filter", "text"], True),
    (["grep", "-e", "--", "-Osome-filter", "text"], True),
    (["grep", "-f", "--", "-Osome-filter", "text"], True),
    (["grep", "-e", "--", "--textconv", "text"], True),
    (["grep", "-f", "--", "--textconv", "text"], True),
    (["grep", "-e", "--", "--name-only", "--", "src/file"], False),
    (["grep", "-e", "pattern", "--", "--open-files-in-pager=some-filter"], False),
    (["grep", "-f", "patterns", "--", "--textconv"], False),
])
def test_git_grep_value_operands_keep_the_real_option_boundary(args, expected):
    assert write_detection.read_command_may_write("git", args) is expected
    assert write_detection.broad_write(["git", *args]) is expected


def test_powershell_smart_quotes_cannot_grant_reader_or_runner_exemptions(active, monkeypatch):
    def powershell(command, actor=None):
        call = shell(command, actor)
        call["tool_input"]["shell"] = "pwsh"
        return call

    protected = active / ".context" / "state.json"
    write = f'rg "needle\u201d file; rm -LiteralPath \'{protected}\' #"'
    assert "READONLY_ACTOR" in lifecycle.handle_hook(active, "PreToolUse", powershell(write, {"readonly": True}))
    assert "CONTROL_STATE_DIRECT_WRITE" in lifecycle.handle_hook(active, "PreToolUse", powershell(write))
    for quote in map(chr, range(0x2018, 0x2020)):
        observe = powershell(f'thaliris task-verify --check "C1{quote}; Get-Date #"')
        assert lifecycle._context_operation(observe) is None
        assert "CONTROLLER_IDENTITY_NOT_INJECTED" in lifecycle.handle_hook(active, "PreToolUse", observe)
        retrieval = powershell(f'thaliris --root "somewhere{quote}; Get-Date #" execution-wait --tool-source')
        assert not lifecycle._execution_wait_retrieval(retrieval)
    verifier = start(active, role="verifier", agent="smart-quote-verifier")
    command = 'thaliris task-verify --check "C1\u201d; rm out.txt #"'
    assert "READONLY_ACTOR" in lifecycle.handle_hook(active, "PreToolUse", powershell(command, verifier))
    monkeypatch.setattr(repository_association, "resolve", repository_unavailable)
    assert "REPOSITORY_ASSOCIATION_UNKNOWN" in lifecycle.handle_hook(active, "PreToolUse", observe)


def test_real_powershell_parser_recognizes_mixed_quote_statement_boundary():
    pwsh = shutil.which("pwsh")
    if pwsh is None:
        pytest.skip("PowerShell parser unavailable")
    parser = (
        "$ast = [System.Management.Automation.Language.Parser]::ParseInput("
        "$env:THALIRIS_TEST_SHELL_TEXT, [ref]$null, [ref]$null); "
        "$ast.FindAll({param($x) $x -is [System.Management.Automation.Language.CommandAst]}, $true) "
        "| ForEach-Object GetCommandName"
    )
    result = subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-Command", parser],
                            env={**os.environ, "THALIRIS_TEST_SHELL_TEXT": 'rg "needle\u201d file; Get-Date #"'},
                            capture_output=True, text=True, check=True)
    assert result.stdout.splitlines() == ["rg", "Get-Date"]


@pytest.mark.parametrize("prefix", ["", "Write-Output diagnostic; "])
def test_visible_verification_wrapper_is_managed_when_navigation_is_unknown(active, monkeypatch, prefix):
    verifier = start(active, role="verifier", agent="wrapper-verifier")
    task_id = core.selected_task(active)
    command = f"{prefix}pwsh -NoProfile -Command '& ''C:/Runner Path/thaliris-run.cmd'' task-verify --role controller --task-id {task_id} --check C1'"
    request = shell(command, {**verifier, "readonly": True})
    assert "THALIRIS_ROLE_SESSION_CONTROL_STATE_MUTATION" in lifecycle.handle_hook(active, "PreToolUse", request)
    monkeypatch.setattr(repository_association, "resolve", repository_unavailable)
    assert "REPOSITORY_ASSOCIATION_UNKNOWN" in lifecycle.handle_hook(active, "PreToolUse", request)


def test_unknown_navigation_keeps_native_wait_without_bypassing_managed_wait(active, monkeypatch):
    parent = start(active, role="implementer", agent="managed-parent")
    native = event(agent_id="ordinary-explorer", agent_type="explorer")

    def wait(actor, targets=None):
        options = {"targets": targets} if targets is not None else {"timeout_ms": 120_000}
        return lifecycle.handle_hook(active, "PreToolUse", {
            **actor, "tool_name": "wait_agent", "tool_input": options})

    assert wait(native) == ""
    assert wait(event()) == ""
    monkeypatch.setattr(repository_association, "resolve", repository_unavailable)
    assert wait(native) == ""
    assert wait(native, ["other-native-actor"]) == ""
    assert "REPOSITORY_ASSOCIATION_UNKNOWN" in wait(event())
    assert "REPOSITORY_ASSOCIATION_UNKNOWN" in wait(parent)
    assert "REPOSITORY_ASSOCIATION_UNKNOWN" in wait(native, [parent["agent_id"]])


def test_protected_reads_can_feed_the_recorded_temp_export(active, monkeypatch):
    sample = SAMPLES["temp_export"]
    recorded_runner = sample["command"].split("'")[1]
    host = Path(recorded_runner).parent
    command = sample["command"]
    if host == Path("."):
        host = Path("/fixture-host")
        command = command.replace(recorded_runner, str(host / "thaliris-run.cmd"))
    monkeypatch.setattr(lifecycle, "_host_home_path", lambda: host)
    assert lifecycle._control_state_target(shell(command), active) is not None
    assert lifecycle.handle_hook(active, "PreToolUse", shell(command)) == ""
    relative_state = Path(".context") / "state.json"
    protected = active / relative_state
    plain_tmp = active / "export.json"
    read = f"Get-Content {relative_state}"
    temp_write = f"{read} | Set-Content -LiteralPath '{plain_tmp}'"
    assert lifecycle.handle_hook(active, "PreToolUse", shell(temp_write)) == ""
    assert lifecycle.handle_hook(active, "PreToolUse", shell(f"{read} > '{plain_tmp}'")) == ""
    for write in (f"{read} | Set-Content -LiteralPath '{protected}'",
                  f"{read} > '{protected}'",
                  f"{temp_write}; Set-Content '{protected}' -Value changed",
                  f"$p='{relative_state}'; Set-Content -LiteralPath $p -Value changed",
                  f"rg --pre some-filter result {relative_state}"):
        assert "CONTROL_STATE_DIRECT_WRITE" in lifecycle.handle_hook(active, "PreToolUse", shell(write))
    for write in ("Remove-Item -LiteralPath .context/recovery -Recurse -Force",
                  "Move-Item -LiteralPath .context/recovery -Destination recovery-export"):
        request = shell(write)
        assert lifecycle._control_state_write_target(request, active) == ".context/recovery"
        assert "CONTROL_STATE_DIRECT_WRITE" in lifecycle.handle_hook(active, "PreToolUse", request)
    relative_write = shell("Set-Content -LiteralPath state.json -Value changed")
    relative_write["tool_input"]["workdir"] = str(protected.parent)
    assert "CONTROL_STATE_DIRECT_WRITE" in lifecycle.handle_hook(active, "PreToolUse", relative_write)


def test_bound_child_can_report_to_recorded_parent_with_readonly_flag(active):
    sample = SAMPLES["parent_message"]
    child = start(active, role=sample["agent_type"].removeprefix("thaliris-"))
    payload = {**child, "readonly": True, "tool_name": sample["tool_name"],
               "tool_input": {**sample["tool_input"], "message": "selected result"}}
    assert lifecycle.handle_hook(active, "PreToolUse", payload) == ""
    assert "deny" in lifecycle.handle_hook(active, "PreToolUse", {**payload, "turn_id": "wrong-turn"})
    assert "deny" in lifecycle.handle_hook(active, "PreToolUse", {**payload,
        "tool_input": {**payload["tool_input"], "target": "/root/sibling"}})
    assert "deny" in lifecycle.handle_hook(active, "PreToolUse", {**payload, "fenced": True})
    assert "READONLY_ACTOR" in lifecycle.handle_hook(active, "PreToolUse", {**spawn(child), "readonly": True})


@pytest.mark.parametrize("operation", ["task-observe", "task-verify"])
def test_role_can_read_standalone_evidence_help_without_identity_injection(active, monkeypatch, operation):
    child = {**start(active, role="verifier"), "readonly": True}
    runner = active / "runner with spaces" / "thaliris-run.cmd"
    runner.parent.mkdir()
    runner.touch()
    monkeypatch.setattr(lifecycle, "_trusted_installed_runner", lambda trusted: runner)
    before = core._load_state(active)
    for dialect, prefix, flag in (
        ("powershell", f"& '{runner}' --root '{active}' ", "--help"),
        ("bash", "thaliris ", "-h"),
    ):
        command = f"{prefix}{operation} {flag}"
        for ending in ("", "\r\n"):
            call = {**child, "tool_name": "exec_command",
                    "tool_input": {"cmd": command + ending, "shell": dialect}}
            assert lifecycle.handle_hook(active, "PreToolUse", call) == ""
            assert "FENCED_ACTOR" in lifecycle.handle_hook(active, "PreToolUse", {**call, "fenced": True})
    assert core._load_state(active) == before


def test_evidence_help_cannot_hide_other_actions(active):
    child = start(active, role="implementer")
    for command in (
        "git status; thaliris task-observe --help",
        "thaliris task-verify --help; thaliris task-observe --input data.json",
        "thaliris task-observe --help > output.txt",
        "thaliris task-verify --help | cat",
        "thaliris task-observe --text '--help'",
        "thaliris task-verify --check C1 --help",
        "thaliris task-observe --help $(Get-Date)",
        "thaliris task-verify --help\nGet-Date",
    ):
        decision = lifecycle.handle_hook(active, "PreToolUse", shell(command, child))
        assert '"deny"' in decision and "updatedInput" not in decision, command


@pytest.mark.parametrize("operation", ["task-observe", "task-verify"])
def test_compound_evidence_help_points_to_a_working_standalone_call(active, operation):
    child = start(active, role="implementer")
    command = f"thaliris {operation} --help"
    decision = lifecycle.handle_hook(active, "PreToolUse", shell("git status; " + command, child))
    assert "separate tool call" in decision and f"{operation} --help" in decision
    assert "updatedInput" not in decision
    assert lifecycle.handle_hook(active, "PreToolUse", shell(command, child)) == ""


def test_verification_defaults_follow_exact_hook_producer(active):
    task_id = core.selected_task(active)
    command = "thaliris task-verify --check C1"
    hash_flag = "--controller-session-id-hash"
    request = shell(command)
    updated = json.loads(lifecycle.handle_hook(active, "PreToolUse", request))["hookSpecificOutput"]["updatedInput"]["command"]
    assert f"--task-id {task_id}" in updated
    assert f"{hash_flag} {lifecycle._session_id_hash(request)}" in updated
    child = start(active, role="verifier", agent="verifier")
    updated = json.loads(lifecycle.handle_hook(active, "PreToolUse", shell(command, child)))["hookSpecificOutput"]["updatedInput"]["command"]
    assert "--role verifier" in updated
    assert "--handoff-id " in updated and "--agent-id-hash " in updated
    assert hash_flag not in updated
    for malformed in ("--role implementer", "--role reviewer --role verifier", "--agent-id-hash bad"):
        assert "EVIDENCE_PRODUCER_CONFLICT" in lifecycle.handle_hook(active, "PreToolUse", shell(f"{command} {malformed}", child))
    incomplete = {key: value for key, value in child.items() if key != "turn_id"}
    assert "EVIDENCE_IDENTITY_UNKNOWN" in lifecycle.handle_hook(active, "PreToolUse", shell(command, incomplete))
    compound = shell(command + " | Out-Null")
    assert "CONTROLLER_IDENTITY_NOT_INJECTED" in lifecycle.handle_hook(active, "PreToolUse", compound)


def test_recorded_invalid_v2_input_does_not_strand_a_reservation(active):
    sample = SAMPLES["unbound_reservation"]
    valid = event(tool_name=sample["tool_name"], tool_use_id="retry", tool_input={
        **sample["tool_input"], "message": "selected work"})
    malformed = {**valid, "tool_use_id": "malformed", "tool_input": {
        **valid["tool_input"], **sample["malformed_argument"]}}
    before = state(active)
    assert "INVALID_SPAWN_INPUT" in lifecycle.handle_hook(active, "PreToolUse", malformed)
    assert state(active) == before
    assert lifecycle.handle_hook(active, "PreToolUse", valid) == ""
    assert len(lifecycle._pending_reservations(state(active))) == 1


@pytest.mark.parametrize("status,clears", [("shutdown", True), ("running", False), ("not_found", False), (None, False)])
def test_stale_reservation_reconciles_only_exact_native_terminal_evidence(active, status, clears):
    native_name = "/root/candidate"
    request = {**spawn(role="implementer"), "tool_use_id": "spawn-one"}
    assert lifecycle.handle_hook(active, "PreToolUse", request) == ""
    lifecycle.handle_hook(active, "PostToolUse", {**request, "tool_response": {"task_name": native_name}})
    ledger = state(active)
    old = dict(ledger["pending_authorized_spawn"])
    # Simulate a retained pending copy alongside its previously observed
    # native record. The recorded terminal case uses the normal Hook reducer.
    call = event(tool_name="list_agents", tool_use_id="exact-list", tool_input={})
    assert lifecycle.handle_hook(active, "PreToolUse", call) == ""
    lifecycle.handle_hook(active, "PostToolUse", {**call, "tool_response": {
        "agents": [{"agent_name": native_name, "agent_status": "shutdown"}]}})
    ledger = state(active)
    assert ledger["pending_authorized_spawn"] is None
    ledger["pending_authorized_spawn"] = old
    ledger["children"][0]["native_terminal_status"] = status
    path = lifecycle._lifecycle_path(active, core.selected_task(active))
    lifecycle._write_capture(path, ledger)
    decision = lifecycle.handle_hook(active, "PreToolUse", {**spawn(role="reviewer"), "tool_use_id": "spawn-two"})
    if clears:
        assert decision == ""
        assert state(active)["pending_authorized_spawn"]["handoff_id"] != old["handoff_id"]
    else:
        assert "UNBOUND_DISPATCH_PENDING" in decision
        assert state(active)["pending_authorized_spawn"]["handoff_id"] == old["handoff_id"]
