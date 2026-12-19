from __future__ import annotations
from tests.host_maintenance_test_support import authorized_host_install, authorized_host_uninstall, attest_prior_authorized_bytes

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from thaliris_codex import codex_adapter, lifecycle, runtime_identity, host_preflight


def test_bare_command_miss_avoids_hashes_and_never_caches_identity(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    launcher = tmp_path.resolve() / "Get-Content"
    monkeypatch.setenv(lifecycle.THALIRIS_EXECUTABLE_ENV, str(launcher))
    monkeypatch.setenv(lifecycle.THALIRIS_EXECUTABLE_SHA256_ENV, hashlib.sha256(b"exact").hexdigest())
    with monkeypatch.context() as patched:
        def unexpected():
            pytest.fail("a missing bare name cannot resolve to a pinned file")

        patched.setattr(lifecycle, "_trusted_thaliris_executable", unexpected)
        patched.setattr(lifecycle, "_trusted_installed_runner", unexpected)
        assert lifecycle._context_arguments("Get-Content report.txt") is None
        assert lifecycle._context_arguments("thaliris status") == "status"
        assert lifecycle._context_arguments("Get-Content codex-install --maintenance-contract plan",
                                            validate_selected_maintenance=False) is not None
    launcher.write_bytes(b"exact")
    assert lifecycle._context_arguments("Get-Content status") == "status"
    launcher.write_bytes(b"changed")
    assert lifecycle._context_arguments("Get-Content status") is None


def test_one_hash_per_runner_comparison_and_fresh_checks_after_changes(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, digest = pinned_test_thaliris
    raw = runtime_identity.manifest_bytes(exe)
    identity = runtime_identity.manifest_identity(raw)
    manifest = tmp_path / runtime_identity.MANIFEST_NAME
    manifest.write_bytes(raw)
    runner = tmp_path / lifecycle.HOST_RUN_SCRIPT_NAME
    script = lifecycle.host_run_script_bytes(exe, identity)
    runner.write_bytes(script)
    monkeypatch.setenv(lifecycle.THALIRIS_EXECUTABLE_ENV, str(exe))
    monkeypatch.setenv(lifecycle.THALIRIS_EXECUTABLE_SHA256_ENV, digest)
    monkeypatch.setenv(lifecycle.THALIRIS_RUNTIME_SHA256_ENV, identity)
    monkeypatch.setenv("THALIRIS_INSTALL_MANIFEST", str(manifest))
    hashed = []
    original = lifecycle._digest_file

    def count(path):
        hashed.append(path)
        return original(path)

    monkeypatch.setattr(lifecycle, "_digest_file", count)
    request = {"tool_input": {"command": f"'{runner}' --root 'two words' execution-wait --tool-source"}}
    assert lifecycle._execution_wait_retrieval(request)
    assert hashed == [exe.resolve()]
    assert lifecycle._direct_context_option_values(request, {"--root"}) == ["two words"]
    assert hashed == [exe.resolve()] * 2
    for path in (exe, runner, manifest):
        before = path.read_bytes()
        path.write_bytes(before + b"changed")
        assert not lifecycle._execution_wait_retrieval(request)
        path.write_bytes(before)
        assert lifecycle._execution_wait_retrieval(request)
    assert hashed == [exe.resolve()] * 8


def test_uncertain_bare_command_still_checks_both_pins(monkeypatch):
    checks = []
    original = os.stat

    def uncertain(path, *args, **kwargs):
        if path == "local-cmd":
            raise PermissionError
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", uncertain)
    monkeypatch.setattr(lifecycle, "_trusted_thaliris_executable", lambda: checks.append("exe"))
    monkeypatch.setattr(lifecycle, "_trusted_installed_runner", lambda trusted: checks.append("runner"))
    assert not lifecycle._matches_pinned_command("local-cmd")
    assert checks == ["exe", "runner"]


@pytest.mark.skipif(os.name == "nt", reason="CPython POSIX venv layout")
def test_internal_lib64_alias_is_exactly_pinned_and_drift_is_rejected(tmp_path):
    root = tmp_path / "runtime"
    (root / "bin").mkdir(parents=True)
    (root / "bin/thaliris").write_text("launcher")
    (root / "pyvenv.cfg").write_text("include-system-site-packages = false\n")
    package = root / "lib/python3.11/site-packages/thaliris_codex"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "cli.py").write_text("")
    alias = root / "lib64"
    alias.symlink_to("lib", target_is_directory=True)
    exe = root / "bin/thaliris"
    contents = runtime_identity.manifest_bytes(exe)
    identity = runtime_identity.manifest_identity(contents)
    assert json.loads(contents)["files"]["lib64"] == hashlib.sha256(b"symlink:lib").hexdigest()
    runtime_identity.validate_manifest(contents, exe, identity)
    alias.unlink()
    with pytest.raises(ValueError, match="runtime changed"):
        runtime_identity.validate_manifest(contents, exe, identity)
    for destination in (str(root / "lib"), "./lib", "../runtime/lib", "../outside"):
        alias.symlink_to(destination, target_is_directory=True)
        with pytest.raises(ValueError, match="symlink|unsafe"):
            runtime_identity.manifest_bytes(exe)
        alias.unlink()
    alias.symlink_to("lib", target_is_directory=True)
    (package / "cli.py").write_text("tampered")
    with pytest.raises(ValueError, match="runtime changed"):
        runtime_identity.validate_manifest(contents, exe, identity)


@pytest.fixture(autouse=True)
def hypothetical_controller_contract(monkeypatch):
    """Unit seam for old pin/receipt mechanics, not current Host actor proof.

    Actual 0.159.2 unknown-actor behavior is covered without this seam in
    test_drift_recovery.py. The installed Host cannot supply this guarantee.
    """
    original = lifecycle._controller_actor_assurance
    monkeypatch.setattr(lifecycle, "_controller_actor_assurance", lambda payload:
                        "CONTROLLER" if original(payload) == "UNKNOWN" else original(payload))


def _pin_installed_hook(monkeypatch, home: Path, executable: Path) -> Path:
    manifest = home / runtime_identity.MANIFEST_NAME
    monkeypatch.setenv(lifecycle.THALIRIS_EXECUTABLE_ENV, str(executable))
    monkeypatch.setenv(lifecycle.THALIRIS_EXECUTABLE_SHA256_ENV, hashlib.sha256(executable.read_bytes()).hexdigest())
    monkeypatch.setenv(lifecycle.THALIRIS_RUNTIME_SHA256_ENV, runtime_identity.manifest_identity(manifest.read_bytes()))
    monkeypatch.setenv("THALIRIS_INSTALL_MANIFEST", str(manifest))
    return home / lifecycle.HOST_RUN_SCRIPT_NAME


def test_install_manifest_pins_package_and_reports_restart(tmp_path: Path, monkeypatch, pinned_test_thaliris) -> None:
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    exe, exe_sha = pinned_test_thaliris
    result = authorized_host_install(tmp_path, pinned_test_thaliris)

    manifest = (home / runtime_identity.MANIFEST_NAME).read_bytes()
    identity = hashlib.sha256(manifest).hexdigest()
    record = runtime_identity.validate_manifest(manifest, exe, identity)
    assert result["ok"] is True
    assert result["installed_runtime_identity"] == identity
    assert result["install_status"] == "RESTART_CODEX_ONCE"
    assert result["session_restart_required"] is True
    assert (home / lifecycle.HOST_RUN_SCRIPT_NAME).read_bytes() == lifecycle.host_run_script_bytes(exe, identity)
    assert str(home / lifecycle.HOST_RUN_SCRIPT_NAME).encode() in (home / "AGENTS.md").read_bytes()
    assert record["executable_sha256"] == exe_sha
    assert {"pyvenv.cfg", "Scripts/test-host-executable.exe", "Lib/site-packages/thaliris_codex/__init__.py", "Lib/site-packages/thaliris_codex/cli.py", "Lib/site-packages/thaliris_codex/lifecycle.py"} <= set(record["files"])
    commands = json.loads((home / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert all(lifecycle._host_hook_command_is_managed(group["hooks"][0], event, home, require_current_pin=True)
               for event in lifecycle.HOOK_EVENTS for group in commands[event])

    package_file = exe.parent.parent / "Lib" / "site-packages" / "thaliris_codex" / "lifecycle.py"
    package_file.write_text("HOOK_ABI = 11\n", encoding="utf-8")
    assert lifecycle.host_hooks_health(home)["hooks_configured"] == "NO"
    second = authorized_host_install(tmp_path, pinned_test_thaliris)
    assert second["ok"] is False
    assert second["changed"] is False
    assert (home / runtime_identity.MANIFEST_NAME).read_bytes() == manifest


def test_health_verifies_each_pin_once_and_rechecks_bytes_on_next_call(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, sha = pinned_test_thaliris
    manifest = runtime_identity.manifest_bytes(exe)
    pin = runtime_identity.manifest_identity(manifest)
    (tmp_path / runtime_identity.MANIFEST_NAME).write_bytes(manifest)
    (tmp_path / lifecycle.HOST_HOOK_SCRIPT_NAME).write_bytes(lifecycle.host_hook_script_bytes())
    (tmp_path / host_preflight.NAME).write_bytes(host_preflight.script_bytes())
    hooks = lifecycle.host_hook_spec(tmp_path, exe, sha, pin)
    registration = tmp_path / "hooks.json"
    registration.write_text(json.dumps(hooks), encoding="utf-8")
    scans = []
    scan = runtime_identity._files

    def track(root):
        scans.append(root)
        return scan(root)

    monkeypatch.setattr(runtime_identity, "_files", track)
    assert lifecycle.host_hooks_health(tmp_path)["hooks_configured"] == "YES"
    assert scans == [exe.parent.parent]
    bad_hooks = lifecycle.host_hook_spec(tmp_path, exe, "0" * 64, pin)
    bad_hooks["hooks"]["Stop"] = hooks["hooks"]["Stop"]
    registration.write_text(json.dumps(bad_hooks), encoding="utf-8")
    assert lifecycle.host_hooks_health(tmp_path)["hooks_configured"] == "NO"
    assert len(scans) == 3
    registration.write_text(json.dumps(hooks), encoding="utf-8")
    package = exe.parent.parent / "Lib/site-packages/thaliris_codex/cli.py"
    before = package.stat()
    package.write_bytes(b"X" * before.st_size)
    os.utime(package, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert lifecycle.host_hooks_health(tmp_path)["hooks_configured"] == "NO"
    assert len(scans) == 4


def test_manifest_does_not_omit_unreadable_subtrees(monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    scandir = os.scandir

    def deny(path):
        if Path(path) == exe.parent.parent / "Lib":
            raise PermissionError("unreadable subtree")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", deny)
    with pytest.raises(PermissionError, match="unreadable subtree"):
        runtime_identity.manifest_bytes(exe)


def test_idempotent_host_install_does_not_request_another_restart(tmp_path: Path, monkeypatch, pinned_test_thaliris) -> None:
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    first = authorized_host_install(tmp_path, pinned_test_thaliris)
    second = authorized_host_install(tmp_path, pinned_test_thaliris)
    assert first["install_status"] == "RESTART_CODEX_ONCE"
    assert second["ok"] is True
    assert second["changed"] is False
    assert second["install_status"] == "HOST_INTEGRATION_UNCHANGED"
    assert second["session_restart_required"] is False


def test_install_upgrades_previous_owned_runner(tmp_path: Path, monkeypatch, pinned_test_thaliris) -> None:
    executable, _ = pinned_test_thaliris
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert authorized_host_install(tmp_path, pinned_test_thaliris)["ok"] is True
    manifest = (home / runtime_identity.MANIFEST_NAME).read_bytes()
    runner = home / lifecycle.HOST_RUN_SCRIPT_NAME
    previous = lifecycle._previous_host_run_script_bytes(executable, runtime_identity.manifest_identity(manifest))
    runner.write_bytes(previous)
    attest_prior_authorized_bytes(home, {lifecycle.HOST_RUN_SCRIPT_NAME: previous})
    upgraded = authorized_host_install(tmp_path, pinned_test_thaliris)
    assert upgraded["ok"] is True, upgraded["manual_action_required"]
    assert upgraded["install_status"] == "RESTART_CODEX_ONCE"
    assert runner.read_bytes() == lifecycle.host_run_script_bytes(executable, runtime_identity.manifest_identity(manifest))


@pytest.mark.skipif(os.name != "nt", reason="PowerShell syntax observation")
@pytest.mark.parametrize("command,expected", [
    ('git status > "$(thaliris codex-install)"', True),
    ('git status > "file-$(thaliris codex-uninstall).txt"', True),
    ('git status > "$(Write-Output "$(thaliris codex-install)")"', True),
    (r'Write-Output "\"; thaliris codex-install #"', True),
    (r'git status > "\"; thaliris codex-uninstall #"', True),
    ('Write-Output "`$(thaliris codex-install)"', False),
    ('git status > "file-`$(thaliris codex-install).txt"', False),
    ("Write-Output hi # ; thaliris codex-install", False),
    ("Write-Output 'it''s $(thaliris codex-install)'", False),
    ('thaliris 2>&1 codex-install', True),
    ('thaliris > out`>file.txt codex-install', True),
])
def test_embedded_maintenance_agrees_with_powershell_command_ast(command: str, expected: bool) -> None:
    # Parse only: no observed CommandAst is invoked, and no Host state is read
    # or maintained. This proves the execution/data distinction independently
    # of our scanner for the regression examples that motivated this boundary.
    script = """$text = [Console]::In.ReadToEnd()
$errors=$null; $tokens=$null
$ast=[System.Management.Automation.Language.Parser]::ParseInput($text,[ref]$tokens,[ref]$errors)
$names=@($ast.FindAll({param($node) $node -is [System.Management.Automation.Language.CommandAst]},$true) | ForEach-Object {$_.GetCommandName()})
[pscustomobject]@{names=$names; errors=@($errors | ForEach-Object {$_.ErrorId})} | ConvertTo-Json -Compress
"""
    parsed = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                            input=command, text=True, capture_output=True, check=True)
    observation = json.loads(parsed.stdout)
    assert observation["errors"] == []
    assert ("thaliris" in observation["names"]) is expected
    assert lifecycle._compound_host_maintenance_attempt({"tool_input": {"command": command}}) is expected


@pytest.mark.parametrize("command", [
    r'Write-Output "\"; thaliris codex-install #"',
    r'git status > "\"; thaliris codex-uninstall #"',
])
def test_compound_maintenance_quote_escapes_follow_shell_dialect(command: str) -> None:
    payload = {"tool_input": {"command": command}}
    assert lifecycle._compound_host_maintenance_attempt(payload, shell_dialect="powershell")
    # The same backslash-quote sequence is literal data in Bash, so it must not
    # manufacture a maintenance invocation from text inside the quoted value.
    assert not lifecycle._compound_host_maintenance_attempt(payload, shell_dialect="bash")


def test_compound_maintenance_uses_explicit_executor_shell() -> None:
    bash_literal = r'Write-Output "\"; thaliris codex-install #"'
    assert not lifecycle._compound_host_maintenance_attempt({
        "tool_input": {"command": bash_literal, "shell": "bash"},
    })
    assert not lifecycle._compound_host_maintenance_attempt({
        "tool_input": {"command": bash_literal, "shell": "/bin/bash"},
    })
    assert not lifecycle._compound_host_maintenance_attempt({
        "tool_input": {
            "command": bash_literal,
            "shell": r"C:\Program Files\Git\bin\bash.exe",
        },
    })

    powershell_call = r'Write-Output "\"; thaliris codex-install #"'
    assert lifecycle._compound_host_maintenance_attempt({
        "tool_input": {"cmd": powershell_call, "shell": "pwsh"},
    })
    assert lifecycle._compound_host_maintenance_attempt({
        "tool_input": {
            "command": powershell_call,
            "shell": r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoProfile',
        },
    })
    assert lifecycle._compound_host_maintenance_attempt({
        "tool_input": {
            "command": powershell_call,
            "shell": r"C:\Program Files\PowerShell\7\pwsh.exe",
        },
    })
    assert not lifecycle._compound_host_maintenance_attempt({
        "tool_input": {
            "command": r'Write-Output "`$(thaliris codex-install)"',
            "shell": "powershell",
        },
    })


def test_powershell_runner_receipt_and_host_maintenance_are_direct_only(tmp_path: Path, monkeypatch, pinned_test_thaliris) -> None:
    executable, _ = pinned_test_thaliris
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert authorized_host_install(tmp_path, pinned_test_thaliris)["ok"] is True
    runner = _pin_installed_hook(monkeypatch, home, executable)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    codex_adapter.init(tmp_path)
    receipt = codex_adapter._controller_bridge()["controller_bridge_sha256"]

    def powershell_command(command: str) -> dict[str, str]:
        return {"command": command, "shell": "powershell"}

    direct = {
        "session_id": "owner", "turn_id": "start", "tool_name": "Bash",
        "tool_input": powershell_command(f"& '{runner}' --root '{tmp_path}' task-start 'goal' --bootstrap-receipt '{receipt}'"),
    }
    start = json.loads(lifecycle.handle_hook(tmp_path, "PreToolUse", direct, lifecycle.MANAGED_HOOK_ABI))
    assert start["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert "--hook-attestation" in start["hookSpecificOutput"]["updatedInput"]["command"]

    from thaliris import core
    started = core.task_start(tmp_path, "unfinished", None, None)
    lifecycle.record_task_start_owner(tmp_path, started["task_id"], hashlib.sha256(b"owner").hexdigest())
    for operation in ("codex-install", "codex-uninstall"):
        payload = {**direct, "tool_input": powershell_command(f"& '{runner}' {operation}")}
        assert "THALIRIS_HOST_MAINTENANCE_INTENT_REQUIRED" in lifecycle.handle_hook(tmp_path, "PreToolUse", payload, lifecycle.MANAGED_HOOK_ABI)
        payload["tool_input"] = powershell_command(f"thaliris {operation}")
        assert "THALIRIS_HOST_MAINTENANCE_INTENT_REQUIRED" in lifecycle.handle_hook(tmp_path, "PreToolUse", payload, lifecycle.MANAGED_HOOK_ABI)
        payload["tool_input"] = powershell_command(f"& '{runner}' {operation}; git status")
        assert "THALIRIS_HOST_MAINTENANCE_INTENT_REQUIRED" in lifecycle.handle_hook(tmp_path, "PreToolUse", payload, lifecycle.MANAGED_HOOK_ABI)
        for command in (
            f"thaliris {operation} > out.txt",
            f"& '{runner}' {operation} > out.txt",
            f"thaliris {operation}; Write-Output $(1)",
        ):
            payload["tool_input"] = powershell_command(command)
            assert lifecycle._compound_host_maintenance_attempt(payload), command
            assert "THALIRIS_HOST_MAINTENANCE_INTENT_REQUIRED" in lifecycle.handle_hook(tmp_path, "PreToolUse", payload, lifecycle.MANAGED_HOOK_ABI)
    for command in (
        "thaliris > out.txt codex-install",
        "thaliris 2> out.txt codex-uninstall",
        f"& '{runner}' > out.txt codex-install",
        f"& '{runner}' 2> out.txt codex-uninstall",
        "thaliris > $(Write-Output out.txt) codex-install",
        "thaliris > (Join-Path $pwd out.txt) codex-uninstall",
        f"& '{runner}' > $(Write-Output out.txt) codex-install",
        f"& '{runner}' > (Join-Path $pwd out.txt) codex-uninstall",
        "thaliris > 'out file.txt' codex-install",
        "thaliris > out` file.txt codex-install",
        "git status > $(thaliris codex-install)",
        "git status > (thaliris codex-uninstall)",
        'git status > "$(thaliris codex-install)"',
        'git status > "file-$(thaliris codex-uninstall).txt"',
        'git status > "$(Write-Output "$(thaliris codex-install)")"',
        'git status > "$(thaliris codex-install; Write-Output \')\')"',
        'Write-Output "outer $(thaliris codex-install) tail"',
        'Write-Output "$(Write-Output hi; thaliris codex-uninstall)"',
        f'git status > "file-$(& \'{runner}\' codex-install).txt"',
        f'& \'{runner}\' 2> "$(Write-Output \'out file.txt\')" codex-uninstall',
        "thaliris > out`>file.txt codex-install",
        "thaliris 2>&1 codex-install",
        "Write-Output hi > $(thaliris codex-install; 'out.txt')",
        "Write-Output $(thaliris codex-install)",
        'Write-Output "$(thaliris codex-uninstall)"',
    ):
        payload = {**direct, "tool_input": powershell_command(command)}
        assert lifecycle._compound_host_maintenance_attempt(payload), command
        assert "THALIRIS_HOST_MAINTENANCE_INTENT_REQUIRED" in lifecycle.handle_hook(tmp_path, "PreToolUse", payload, lifecycle.MANAGED_HOOK_ABI)
    for command in (
        "git status > out.txt",
        'git status > "out file.txt"',
        'git status > "file-`$(thaliris codex-install).txt"',
        'Write-Output "`$(thaliris codex-install)"',
        'Write-Output "escaped quote `" thaliris codex-install"',
        "Write-Output 'it''s $(thaliris codex-install)'",
        "git status # thaliris codex-install",
        "Write-Output hi # ; thaliris codex-install",
        "git status <# thaliris codex-install #>",
        'Write-Output "$(Write-Output \'$(thaliris codex-install)\')"',
        "Write-Output 'thaliris codex-install; git status'",
        "thaliris > out.txt codex-install --help",
        "git status > $(Write-Output out.txt)",
        "Write-Output 'thaliris codex-install > out.txt'",
        "Write-Output hi > $(Write-Output 'thaliris codex-install')",
        'Write-Output "$(Write-Output \'thaliris codex-install\')"',
    ):
        payload = {**direct, "tool_input": powershell_command(command)}
        assert not lifecycle._compound_host_maintenance_attempt(payload), command
    source = {**direct, "tool_input": powershell_command("git status")}
    assert lifecycle.handle_hook(tmp_path, "PreToolUse", source, lifecycle.MANAGED_HOOK_ABI) == ""
    package_code = executable.parent.parent / "Lib" / "site-packages" / "thaliris_codex" / "lifecycle.py"
    package_code.write_text("changed after install\n", encoding="utf-8")
    maintenance = {**direct, "tool_input": powershell_command(f"& '{runner}' codex-install")}
    assert "THALIRIS_HOST_MAINTENANCE_INTENT_REQUIRED" in lifecycle.handle_hook(tmp_path, "PreToolUse", maintenance, lifecycle.MANAGED_HOOK_ABI)


def test_self_invoked_uninstall_retains_inert_runner_for_direct_cleanup_or_reinstall(tmp_path: Path, monkeypatch, pinned_test_thaliris) -> None:
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert authorized_host_install(tmp_path, pinned_test_thaliris)["ok"] is True
    runner = home / lifecycle.HOST_RUN_SCRIPT_NAME
    monkeypatch.setenv("THALIRIS_RUN_SCRIPT", str(runner))
    removed = authorized_host_uninstall(tmp_path, pinned_test_thaliris)
    assert removed["ok"] is True
    assert removed["status"] == "UNINSTALLED_INERT_RUNNER_RETAINED"
    assert removed["retained_inert_runner"] is True
    assert runner.exists() and lifecycle.installed_run_script_identity(runner.read_bytes()) is not None
    assert not (home / runtime_identity.MANIFEST_NAME).exists()
    assert removed["host_hook_registration_present"] == "NO"
    monkeypatch.delenv("THALIRIS_RUN_SCRIPT")
    cleaned = authorized_host_uninstall(tmp_path, pinned_test_thaliris)
    assert cleaned["ok"] is True
    assert not runner.exists()

    assert authorized_host_install(tmp_path, pinned_test_thaliris)["ok"] is True
    monkeypatch.setenv("THALIRIS_RUN_SCRIPT", str(runner))
    authorized_host_uninstall(tmp_path, pinned_test_thaliris)
    monkeypatch.delenv("THALIRIS_RUN_SCRIPT")
    assert authorized_host_install(tmp_path, pinned_test_thaliris)["ok"] is True
    assert (home / runtime_identity.MANIFEST_NAME).exists()


def test_previous_runner_without_receipt_ownership_is_preserved(tmp_path: Path, monkeypatch, pinned_test_thaliris) -> None:
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert authorized_host_install(tmp_path, pinned_test_thaliris)["ok"] is True
    runner = home / lifecycle.HOST_RUN_SCRIPT_NAME
    manifest = (home / runtime_identity.MANIFEST_NAME).read_bytes()
    record = runtime_identity.validate_manifest_record(manifest)
    old_runner = lifecycle._previous_host_run_script_bytes(Path(record["executable"]), runtime_identity.manifest_identity(manifest))
    runner.write_bytes(old_runner)
    monkeypatch.delenv("THALIRIS_RUN_SCRIPT", raising=False)
    removed = authorized_host_uninstall(tmp_path, pinned_test_thaliris)
    assert removed["ok"] is False
    assert removed["changed"] is False
    assert any("unowned Host control file" in item for item in removed["manual_action_required"])
    assert runner.read_bytes() == old_runner
    assert (home / runtime_identity.MANIFEST_NAME).read_bytes() == manifest


def test_separate_host_checkout_stays_available_when_project_is_active(tmp_path: Path) -> None:
    from thaliris import core
    active = tmp_path / "active-project"
    maintenance = tmp_path / "host-maintenance"
    for root in (active, maintenance):
        subprocess.run(["git", "init", "-q", str(root)], check=True)
    codex_adapter.init(active)
    core.task_start(active, "unfinished", None, None)
    source_command = {
        "session_id": "host-session", "turn_id": "maintenance", "tool_name": "Bash",
        "cwd": str(maintenance), "tool_input": {"command": "git status"},
    }
    assert lifecycle.handle_hook(active, "PreToolUse", source_command, lifecycle.MANAGED_HOOK_ABI) == ""
    source_command["cwd"] = str(active)
    assert lifecycle.handle_hook(active, "PreToolUse", source_command, lifecycle.MANAGED_HOOK_ABI) == ""


def test_install_rejects_user_manifest_conflict(tmp_path: Path, monkeypatch, pinned_test_thaliris) -> None:
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    manifest_path = home / runtime_identity.MANIFEST_NAME
    manifest_path.write_text('{"user":"owned"}\n', encoding="utf-8")

    result = authorized_host_install(tmp_path, pinned_test_thaliris)

    assert result["ok"] is False
    assert result["changed"] is False
    assert result["manual_action_required"]
    assert manifest_path.read_text(encoding="utf-8") == '{"user":"owned"}\n'


def test_manifest_identity_rejects_digest_and_extra_package_file(tmp_path: Path, pinned_test_thaliris) -> None:
    exe, _ = pinned_test_thaliris
    contents = runtime_identity.manifest_bytes(exe)
    identity = runtime_identity.manifest_identity(contents)
    try:
        runtime_identity.validate_manifest(contents + b" ", exe, identity)
    except ValueError as exc:
        assert "identity mismatch" in str(exc)
    else:
        raise AssertionError("manifest byte drift was accepted")

    package = exe.parent.parent / "Lib" / "site-packages" / "thaliris_codex"
    (package / "extra.json").write_text("{}", encoding="utf-8")
    try:
        runtime_identity.validate_manifest(contents, exe, identity)
    except ValueError as exc:
        assert "runtime changed" in str(exc)
    else:
        raise AssertionError("added package data was accepted")


def test_venv_inputs_and_bytecode_caches_are_pinned(tmp_path: Path, pinned_test_thaliris) -> None:
    exe, _ = pinned_test_thaliris
    venv = exe.parent.parent
    interpreter = exe.parent / "python.exe"
    interpreter.write_bytes(b"interpreter")
    pth = venv / "Lib" / "site-packages" / "runtime.pth"
    pth.write_text("# fixed\n", encoding="utf-8")
    for path in (interpreter, venv / "pyvenv.cfg", pth):
        manifest = runtime_identity.manifest_bytes(exe)
        original = path.read_bytes()
        path.write_bytes(original + b"changed")
        try:
            runtime_identity.validate_manifest(manifest, exe, runtime_identity.manifest_identity(manifest))
        except ValueError:
            pass
        else:
            raise AssertionError(f"runtime mutation accepted: {path}")
        path.write_bytes(original)
    cache = venv / "Lib" / "site-packages" / "thaliris_codex" / "__pycache__"
    cache.mkdir()
    (cache / "cli.cpython-311.pyc").write_bytes(b"cache")
    (venv / "Lib" / "site-packages" / "thaliris_codex" / "cli.pyc").write_bytes(b"cache")
    manifest = runtime_identity.manifest_bytes(exe)
    (cache / "cli.cpython-311.pyc").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="runtime changed"):
        runtime_identity.validate_manifest(manifest, exe, runtime_identity.manifest_identity(manifest))


def test_drifted_old_runtime_blocks_replacement_before_any_host_write(tmp_path: Path, monkeypatch, pinned_test_thaliris) -> None:
    exe, _ = pinned_test_thaliris
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert authorized_host_install(tmp_path, pinned_test_thaliris)["ok"] is True
    prior = (home / runtime_identity.MANIFEST_NAME).read_bytes()
    (exe.parent.parent / "Lib" / "site-packages" / "thaliris_codex" / "cli.py").write_text("drifted\n", encoding="utf-8")
    import shutil
    new_venv = tmp_path / "new-runtime"
    shutil.copytree(exe.parent.parent, new_venv)
    new_exe = new_venv / "Scripts" / exe.name
    digest = hashlib.sha256(new_exe.read_bytes()).hexdigest()
    monkeypatch.setattr(codex_adapter, "_host_install_executable", lambda *_: (new_exe, digest, None))
    before = {path.relative_to(home).as_posix(): path.read_bytes() for path in home.rglob("*") if path.is_file()}
    replacement = authorized_host_install(tmp_path, pinned_test_thaliris)
    assert replacement["ok"] is False
    assert replacement["changed"] is False
    assert replacement["manual_action_required"]
    assert {path.relative_to(home).as_posix(): path.read_bytes() for path in home.rglob("*") if path.is_file()} == before
    assert (home / runtime_identity.MANIFEST_NAME).read_bytes() == prior
    assert list(home.glob("thaliris-install-audit-*.json")) == []


def test_missing_old_runtime_blocks_replacement_before_any_host_write(tmp_path: Path, monkeypatch, pinned_test_thaliris) -> None:
    import shutil
    exe, _ = pinned_test_thaliris
    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert authorized_host_install(tmp_path, pinned_test_thaliris)["ok"] is True
    prior = (home / runtime_identity.MANIFEST_NAME).read_bytes()
    new_venv = tmp_path / "new-runtime"
    shutil.copytree(exe.parent.parent, new_venv)
    shutil.rmtree(exe.parent.parent)
    new_exe = new_venv / "Scripts" / exe.name
    digest = hashlib.sha256(new_exe.read_bytes()).hexdigest()
    monkeypatch.setattr(codex_adapter, "_host_install_executable", lambda *_: (new_exe, digest, None))
    before = {path.relative_to(home).as_posix(): path.read_bytes() for path in home.rglob("*") if path.is_file()}
    result = authorized_host_install(tmp_path, pinned_test_thaliris)
    assert result["ok"] is False
    assert result["changed"] is False
    assert result["manual_action_required"]
    assert {path.relative_to(home).as_posix(): path.read_bytes() for path in home.rglob("*") if path.is_file()} == before
    assert (home / runtime_identity.MANIFEST_NAME).read_bytes() == prior
    assert list(home.glob("thaliris-install-audit-*.json")) == []


def test_isolation_rejects_system_site_and_executable_pth(pinned_test_thaliris) -> None:
    exe, _ = pinned_test_thaliris
    venv = exe.parent.parent
    config = venv / "pyvenv.cfg"
    config.write_text("include-system-site-packages = true\n", encoding="utf-8")
    with pytest.raises(ValueError, match="system site packages"):
        runtime_identity.manifest_bytes(exe)
    config.write_text("include-system-site-packages = false\n", encoding="utf-8")
    pth = venv / "Lib" / "site-packages" / "external.pth"
    pth.write_text("C:\\untrusted\\code\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"\.pth"):
        runtime_identity.manifest_bytes(exe)


@pytest.mark.skipif(os.name != "nt", reason="Windows Host command")
def test_host_command_rejects_tampered_script_before_dispatch(tmp_path: Path, pinned_test_thaliris) -> None:
    exe, _ = pinned_test_thaliris
    launcher = exe.parent / "test-dispatch.cmd"
    launcher.write_bytes(b"@echo off\r\necho dispatched\r\n")
    digest = hashlib.sha256(launcher.read_bytes()).hexdigest()
    home = tmp_path / "host home"
    home.mkdir()
    script = home / lifecycle.HOST_HOOK_SCRIPT_NAME
    (home / host_preflight.NAME).write_bytes(host_preflight.script_bytes())
    script.write_bytes(lifecycle.host_hook_script_bytes() + b"\r\nrem tampered\r\n")
    manifest = runtime_identity.manifest_bytes(launcher)
    (home / runtime_identity.MANIFEST_NAME).write_bytes(manifest)
    command = lifecycle.host_hook_spec(home, launcher, digest, runtime_identity.manifest_identity(manifest))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "thaliris.json").write_bytes(b'{}')
    payload = b'{"tool_name":"spawn_agent","tool_input":{}}'
    result = subprocess.run(command, shell=True, cwd=tmp_path, input=payload, capture_output=True, timeout=15)
    assert result.returncode == 0
    ordinary = json.loads(result.stdout)["hookSpecificOutput"]
    assert "permissionDecision" not in ordinary
    assert "THALIRIS_RUNTIME_DRIFT" in ordinary["additionalContext"]
    assert b"dispatched" not in result.stdout.lower(), result.stdout
    readonly_payload = b'{"tool_name":"spawn_agent","readonly":true,"tool_input":{}}'
    readonly = subprocess.run(command, shell=True, cwd=tmp_path, input=readonly_payload, capture_output=True, timeout=15)
    assert readonly.returncode == 0
    assert json.loads(readonly.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert b"dispatched" not in readonly.stdout.lower(), readonly.stdout
    script.write_bytes(lifecycle.host_hook_script_bytes())
    accepted = subprocess.run(command, shell=True, cwd=tmp_path, input=payload, capture_output=True, timeout=15)
    assert accepted.returncode == 0
    assert b"dispatched" in accepted.stdout, accepted.stderr.decode("utf-8", errors="replace")


@pytest.mark.skipif(os.name != "nt", reason="Windows installed command")
def test_installed_command_checks_runtime_before_dispatch(tmp_path: Path, monkeypatch, pinned_test_thaliris) -> None:
    exe, _ = pinned_test_thaliris
    launcher = exe.parent / "test-dispatch.cmd"
    launcher.write_bytes(b"@echo off\r\necho dispatched\r\n")
    home = tmp_path / "host home"
    home.mkdir()
    manifest = runtime_identity.manifest_bytes(launcher)
    identity = runtime_identity.manifest_identity(manifest)
    (home / runtime_identity.MANIFEST_NAME).write_bytes(manifest)
    wrapper = home / lifecycle.HOST_RUN_SCRIPT_NAME
    (home / host_preflight.NAME).write_bytes(host_preflight.script_bytes())
    wrapper.write_bytes(lifecycle.host_run_script_bytes(launcher, identity))
    monkeypatch.setenv(lifecycle.THALIRIS_EXECUTABLE_ENV, str(launcher))
    monkeypatch.setenv(lifecycle.THALIRIS_EXECUTABLE_SHA256_ENV, hashlib.sha256(launcher.read_bytes()).hexdigest())
    monkeypatch.setenv(lifecycle.THALIRIS_RUNTIME_SHA256_ENV, identity)
    monkeypatch.setenv("THALIRIS_INSTALL_MANIFEST", str(home / runtime_identity.MANIFEST_NAME))
    assert lifecycle._context_arguments(f"& '{wrapper}' --root . task-start goal --bootstrap-receipt {'a' * 64}") is not None
    accepted = subprocess.run([str(wrapper), "--root", str(tmp_path), "codex-bootstrap"],
                              cwd=tmp_path, capture_output=True, timeout=15)
    assert accepted.returncode == 0
    assert b"dispatched" in accepted.stdout
    cache = launcher.parent.parent / "Lib" / "site-packages" / "thaliris_codex" / "__pycache__"
    cache.mkdir()
    (cache / "cli.cpython-311.pyc").write_bytes(b"malicious cache")
    refused = subprocess.run([str(wrapper), "--root", str(tmp_path), "codex-bootstrap"],
                             cwd=tmp_path, capture_output=True, timeout=15)
    assert refused.returncode != 0
    assert b"THALIRIS_RUNTIME_IDENTITY_MISMATCH" in refused.stdout
    assert b"dispatched" not in refused.stdout
    wrapper.write_bytes(wrapper.read_bytes() + b"\r\nrem tampered\r\n")
    assert lifecycle._context_arguments(f"& '{wrapper}' task-start goal") is None


def _console_launcher(launcher: Path, interpreter: Path | None, terminator: bytes) -> None:
    """Write a console launcher with distlib's exact observable byte layout.

    distlib builds the Windows launcher as ``<PE stub>`` + ``#!<interpreter>`` +
    ``<terminator>`` + ``<zip holding __main__.py>``, and the project's binding
    check reads exactly that region through the zip entry's header offset. The
    stub bytes are irrelevant to that check, so a synthetic stub keeps this
    deterministic while preserving the real structure. Passing ``interpreter=None``
    omits the shebang entirely.
    """
    import io as _io
    import zipfile as _zipfile

    payload = _io.BytesIO()
    with _zipfile.ZipFile(payload, "w", _zipfile.ZIP_STORED) as archive:
        archive.writestr("__main__.py", "import sys\nsys.exit(0)\n")
    shebang = b"" if interpreter is None else b"#!" + str(interpreter).encode("utf-8") + terminator
    launcher.write_bytes(
        b"MZ" + b"\x00" * 62 + b"PE\x00\x00" + b"\x00" * 256
        + shebang
        + payload.getvalue()
    )


def _real_windows_interpreter() -> bytes:
    """The running interpreter's own PE image, used as a real binding target."""
    return Path(sys.executable).read_bytes()


@pytest.fixture
def location_bound_runtime(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()
    anchor = root / runtime_identity.LOCATION_NAME
    anchor.write_bytes(runtime_identity.location_bytes(root))
    location = json.loads(anchor.read_bytes())
    exe, interpreter = Path(location["executable"]), Path(location["interpreter"])
    exe.parent.mkdir()
    interpreter.write_bytes(b"test interpreter")
    _console_launcher(exe, interpreter, b"\n")
    (root / "pyvenv.cfg").write_text("include-system-site-packages = false\n")
    site = root / ("Lib" if os.name == "nt" else "lib/python3.11") / "site-packages"
    package = site / "thaliris_codex"
    package.mkdir(parents=True)
    (package / "__init__.py").write_bytes(b"")
    target = package / "cli.py"
    target.write_bytes(b"original")
    metadata = site / "thaliris_codex-1.dist-info/direct_url.json"
    metadata.parent.mkdir()
    metadata.write_text(json.dumps({"archive_info": {"hashes": {"sha256": "a" * 64}}}))
    return exe, package, location


def test_selected_capture_requires_the_checked_anchor_in_the_manifest(location_bound_runtime, monkeypatch):
    exe, _, _ = location_bound_runtime
    anchor = exe.parent.parent / runtime_identity.LOCATION_NAME
    observed = anchor.read_bytes()
    anchor.unlink()
    unanchored = runtime_identity.manifest_identity(runtime_identity.manifest_bytes(exe))
    with pytest.raises(ValueError, match="lacks final-location"):
        runtime_identity.capture_selected_manifest(exe, unanchored)
    anchor.write_bytes(observed)
    scan = runtime_identity._files

    def changed(root):
        anchor.unlink()
        return scan(root)

    monkeypatch.setattr(runtime_identity, "_files", changed)
    with pytest.raises(ValueError, match="location changed"):
        runtime_identity.capture_selected_manifest(exe, unanchored)


@pytest.mark.parametrize("drift", [None, "provenance", "smoke"])
def test_selected_runtime_checks_each_side_of_provenance_and_smoke(location_bound_runtime, monkeypatch, drift):
    from thaliris_codex import host_maintenance, release_identity

    exe, package, location = location_bound_runtime
    target = package / "cli.py"
    contents = runtime_identity.manifest_bytes(exe)
    selection = {"executable": str(exe), "runtime_sha256": runtime_identity.manifest_identity(contents),
                 "source_pin": "sha256:" + "a" * 64, "release_binding": {}}
    events = []
    walk = os.walk

    def scan(*args, **kwargs):
        events.append("scan")
        return walk(*args, **kwargs)

    def provenance(*_):
        events.append("provenance")
        if drift == "provenance":
            target.write_bytes(b"modified")

    def probe(*args, **kwargs):
        events.append("smoke")
        if drift == "smoke":
            target.write_bytes(b"modified")
        observed = dict(location, ok=True, package_dir=str(package), bytecode_disabled=True)
        del observed["format"]
        return subprocess.CompletedProcess(args, 0, json.dumps(observed), "")

    monkeypatch.setattr(os, "walk", scan)
    monkeypatch.setattr(release_identity, "validate_selected", provenance)
    monkeypatch.setattr(subprocess, "run", probe)
    if drift:
        with pytest.raises(ValueError, match="runtime changed"):
            host_maintenance.selected_runtime(selection)
    else:
        assert host_maintenance.selected_runtime(selection) == (exe, contents)
    expected = ["scan", "provenance", "scan"]
    if drift != "provenance":
        expected.extend(["smoke", "scan"])
    assert events == expected


@pytest.mark.skipif(os.name != "nt", reason="actual Windows pip console launcher ABI")
def test_console_launcher_binding_accepts_both_distlib_terminators(tmp_path: Path) -> None:
    """A long interpreter path must not be rejected as an unavailable binding.

    Observed on this host: distlib writes ``#!<interpreter>\\n`` when the
    interpreter path is short and ``#!<interpreter>\\n\\r\\n`` once it is long
    (PEP 397's terminator plus the archive separator). The final Codex runtime
    path is long enough to take the second branch, so rejecting it made a clean
    final-path runtime impossible to create.
    """
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    interpreter = scripts / "python.exe"
    interpreter.write_bytes(_real_windows_interpreter())

    short_form = scripts / "short.exe"
    _console_launcher(short_form, interpreter, b"\n")
    runtime_identity._assert_launcher_binding(short_form)

    long_form = scripts / "long.exe"
    _console_launcher(long_form, interpreter, b"\n\r\n")
    runtime_identity._assert_launcher_binding(long_form)


@pytest.mark.skipif(os.name != "nt", reason="actual Windows pip console launcher ABI")
def test_console_launcher_binding_still_rejects_relocated_interpreter(tmp_path: Path) -> None:
    """Relaxing the terminator must not relax the binding itself."""
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    interpreter = scripts / "python.exe"
    interpreter.write_bytes(_real_windows_interpreter())

    elsewhere = tmp_path / "other" / "python.exe"
    elsewhere.parent.mkdir()
    elsewhere.write_bytes(interpreter.read_bytes())

    relocated = scripts / "relocated.exe"
    _console_launcher(relocated, elsewhere, b"\n\r\n")
    with pytest.raises(ValueError, match="launcher location changed"):
        runtime_identity._assert_launcher_binding(relocated)

    # A relative binding is refused even when the terminator is the long form.
    relative = scripts / "relative.exe"
    _console_launcher(relative, Path("python.exe"), b"\n\r\n")
    with pytest.raises(ValueError, match="launcher location changed"):
        runtime_identity._assert_launcher_binding(relative)

    # An empty path cannot become the same-directory interpreter by accident.
    empty = scripts / "empty.exe"
    _console_launcher(empty, Path(), b"\n\r\n")
    with pytest.raises(ValueError):
        runtime_identity._assert_launcher_binding(empty)


@pytest.mark.skipif(os.name != "nt", reason="actual Windows pip console launcher ABI")
def test_console_launcher_binding_rejects_missing_or_malformed_shebang(tmp_path: Path) -> None:
    """Absent and trailing-garbage shebangs stay rejected."""
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    interpreter = scripts / "python.exe"
    interpreter.write_bytes(_real_windows_interpreter())

    no_shebang = scripts / "bare.exe"
    _console_launcher(no_shebang, None, b"")
    with pytest.raises(ValueError, match="binding is unavailable"):
        runtime_identity._assert_launcher_binding(no_shebang)

    trailing = scripts / "trailing.exe"
    _console_launcher(trailing, interpreter, b"\n\r\n")
    data = trailing.read_bytes()
    trailing.write_bytes(data.replace(b"\n\r\n", b"\n\r\ngarbage\n", 1))
    with pytest.raises(ValueError, match="binding is unavailable"):
        runtime_identity._assert_launcher_binding(trailing)
