"""Platform preflight across a legitimate upgrade, an unrestarted Host, a Host
restart and genuine drift. The decision never changes; only diagnosis does."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess

import pytest

from thaliris_codex import host_preflight, lifecycle, runtime_identity
from tests.test_drift_recovery import _windows_hook

windows = pytest.mark.skipif(os.name != "nt", reason="Windows platform preflight")
RESTRICTED = {"PSExecutionPolicyPreference": "Restricted"}
WRITE_STATE = {"tool_name": "Bash", "tool_input": {"command": "Set-Content .context/state.json '{}'"}}
ORDINARY = {"tool_name": "Bash", "tool_input": {"command": "pytest tests/test_roles.py"}}


def _run(command, cwd, home, payload, **env):
    result = subprocess.run(command, shell=True, cwd=cwd, input=json.dumps(payload).encode(), capture_output=True,
                            timeout=60, env={**os.environ, "CODEX_HOME": str(home), **env})
    assert result.returncode == 0, result.stderr
    return result


def _context(result):
    assert b"SHOULD_NOT_EXECUTE" not in result.stdout
    return json.loads(result.stdout)["hookSpecificOutput"]


def test_frozen_054_renderings_keep_installed_bytes_recognizable():
    # Hosts upgraded from 0.5.4 still hold these exact bytes; ownership must
    # recognize them so codex-install replaces rather than refuses them.
    # Pin the source text: packed bytes also depend on the platform's zlib.
    digest = lambda text: hashlib.sha256(text.encode()).hexdigest()
    assert host_preflight._PREVIOUS_PREFLIGHT_SHA256 == "e8974be7983125d9c3d592df9e1121b07608623f87926302984f7c24b436c542"
    assert digest(host_preflight.entry_source(previous=True)) == (
        "853d0492f52ed932146c0bf821115d0ff9b00d8fa4c04b85ddb125dc3cf97756")
    assert digest(host_preflight.recovery_source(previous=True)) == (
        "8c8ad23b7e18afec8418cf361553d44d30ce52b0fb649290030b72c8fe4011e9")
    entry = 'powershell.exe -NoProfile -NonInteractive -Command "' + host_preflight.command_entry(previous=True) + '"'
    assert entry.encode() in lifecycle.host_hook_script_bytes(previous=True)
    assert entry.encode() in lifecycle.host_run_script_bytes(Path(r"C:\x\Scripts\thaliris.exe"), "a" * 64, previous=True)
    assert lifecycle.host_hook_script_bytes() != lifecycle.host_hook_script_bytes(previous=True)
    # Windows paths on every platform: the pinned payload text embeds them.
    home, exe = PureWindowsPath(r"C:\h"), PureWindowsPath(r"C:\x\Scripts\thaliris.exe")
    source = lifecycle._pinned_host_source(home / lifecycle.HOST_HOOK_SCRIPT_NAME, exe, "b" * 64, "a" * 64, "PreToolUse",
                                           v054=True)
    pin = hashlib.sha256(lifecycle.host_hook_script_bytes(previous=True)).hexdigest()
    assert f"$expected='{pin}';" in source  # hash of zlib-packed bytes, masked below
    assert digest(source.replace(pin, "PIN")) == "3c7c0f0ccee8b375897baea3eef3587c96cc0ddd332bfceac15715dfa666cd7c"
    old = 'powershell.exe -NoProfile -NonInteractive -Command "' + host_preflight.packed_literal_without_variables(source) + '"'
    assert lifecycle._pinned_host_payload(old)["runtime"] == "a" * 64
    assert "& $p;" not in host_preflight.entry_source()  # never a policy-gated script file


@pytest.mark.parametrize(("prior", "entry_sha", "pack"), [
    ("pre_scan", "4ba4c792b267abc1770d06b45550ff55999e168e1f9b9160264910e41dda2dba",
     host_preflight.packed_literal_without_variables),
    ("pre_parity", "2b6cd34c27f9b2696706273a013493ede50ec8acfaf989c75526a832b07266dd",
     host_preflight.packed_literal_without_variables),
    ("pre_parity", "2b6cd34c27f9b2696706273a013493ede50ec8acfaf989c75526a832b07266dd",
     host_preflight.packed_hook_literal),
])
def test_prior_generation_is_owned_but_not_current(tmp_path, pinned_test_thaliris, prior, entry_sha, pack):
    exe, sha = pinned_test_thaliris
    manifest = runtime_identity.manifest_bytes(exe)
    pin = runtime_identity.manifest_identity(manifest)
    assert hashlib.sha256(host_preflight.entry_source(prior=prior).encode()).hexdigest() == entry_sha
    recovery = host_preflight.recovery_source(pin=True, pre_parity=True)
    assert hashlib.sha256(recovery.encode()).hexdigest() == (
        "8693a7443f1915567db8b8192c942c1bd09c9bed81d45a7a1800e7a2d6f459d7")
    old_runner = lifecycle.host_run_script_bytes(exe, pin, prior=prior)
    assert lifecycle.installed_run_script_identity(old_runner) == (exe, pin)
    assert lifecycle.installed_run_script_identity(old_runner + b"rem user change") is None
    script = tmp_path / lifecycle.HOST_HOOK_SCRIPT_NAME
    script.write_bytes(lifecycle.host_hook_script_bytes())
    (tmp_path / host_preflight.NAME).write_bytes(host_preflight.script_bytes())
    (tmp_path / runtime_identity.MANIFEST_NAME).write_bytes(manifest)
    old = lifecycle._pinned_host_source(script, exe, sha, pin, "Stop", prior=prior)
    old_hook = lifecycle.host_hook_script_bytes(prior=prior)
    assert recovery in old
    assert host_preflight.command_entry(prior=prior).encode() in old_hook
    assert hashlib.sha256(old_hook).hexdigest() in old
    prefix = 'powershell.exe -NoProfile -NonInteractive -Command "'
    handler = {"type": "command", "timeout": 60,
               "command": prefix + pack(old) + '"'}
    assert lifecycle._host_hook_command_is_managed(handler, "Stop", tmp_path)
    assert not lifecycle._host_hook_command_is_managed(handler, "Stop", tmp_path, require_current_pin=True)
    handler["command"] = prefix + pack(old + ";echo changed") + '"'
    assert not lifecycle._host_hook_command_is_managed(handler, "Stop", tmp_path)


@pytest.mark.parametrize("path", [r"C:\Users\O'Brien\.codex", r"C:\h"])
def test_plain_payload_round_trips_exactly(path):
    home = Path(path)
    command = lifecycle._pinned_host_command(home / lifecycle.HOST_HOOK_SCRIPT_NAME, home / "thaliris.exe",
                                             "b" * 64, "a" * 64, "Stop")
    assert lifecycle._pinned_host_payload(command)["script"] == str(home / lifecycle.HOST_HOOK_SCRIPT_NAME)
    prefix = 'powershell.exe -NoProfile -NonInteractive -Command "'
    source = host_preflight.unpack_literal(command[len(prefix):-1])
    assert '"event":"Stop"' in source
    altered = prefix + host_preflight.packed_literal_without_variables(
        source.replace("throw 'script drift'", "Write-Output 'script drift'")) + '"'
    assert lifecycle._pinned_host_payload(altered) is None


def test_store_hook_commands_fit_windows_shell_with_full_wrapper():
    profile = PureWindowsPath(r"C:\Users\sample")
    home = profile / ".codex"
    exe = (profile / r"AppData\Local\Packages\Example.Codex_2p2nqsd0c76g0\LocalCache\Local\Thaliris"
           / r"runtimes\runtime-7b536fb62a5a442bb8d8633bb4ceda3f\Scripts\thaliris.exe")
    sha = hashlib.sha256(b"launcher").hexdigest()
    runtime = hashlib.sha256(b"runtime").hexdigest()
    hooks = lifecycle.host_hook_spec(home, exe, sha, runtime)["hooks"]
    prefix = 'powershell.exe -NoProfile -NonInteractive -Command "'
    for event in lifecycle.HOOK_EVENTS:
        command = hooks[event][0]["hooks"][0]["command"]
        # subprocess.run(shell=True) includes the full ComSpec path and quotes.
        shell_line = rf'C:\Windows\System32\cmd.exe /c "{command}"'
        assert len(shell_line) <= 8191, (event, len(shell_line))
        assert command.isascii() and "$" not in command
        assert host_preflight.unpack_literal(command[len(prefix):-1]) == lifecycle._pinned_host_source(
            home / lifecycle.HOST_HOOK_SCRIPT_NAME, exe, sha, runtime, event)
        assert lifecycle._pinned_host_payload(command, current_only=True)["event"] == event


def test_packed_hook_rejects_incomplete_trailing_and_oversized_data():
    prefix, suffix = host_preflight._HOOK_PREFIX, host_preflight._HOOK_SUFFIX
    literal = host_preflight.packed_hook_literal("Write-Output 'safe'")
    data = base64.b64decode(literal[len(prefix):-len(suffix)])
    for invalid in (data[:-1], data + b"trailing"):
        with pytest.raises(ValueError):
            host_preflight.unpack_literal(prefix + base64.b64encode(invalid).decode() + suffix)
    with pytest.raises(ValueError):
        host_preflight.unpack_literal(host_preflight.packed_hook_literal("X" * 65537))


@windows
def test_restricted_execution_policy_still_runs_the_pinned_preflight(tmp_path, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    command, home = _windows_hook(tmp_path, exe, drift=False)
    result = _run(command, tmp_path, home, ORDINARY, **RESTRICTED)
    assert b"SHOULD_NOT_EXECUTE" in result.stdout  # verified preflight passed; dispatch reached
    assert b"THALIRIS_RUNTIME_DRIFT" not in result.stdout


@windows
def test_genuine_drift_reports_its_cause_under_restricted_policy(tmp_path, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    command, home = _windows_hook(tmp_path, exe, drift=True)
    output = _context(_run(command, tmp_path, home, WRITE_STATE, **RESTRICTED))
    assert output["permissionDecision"] == "deny"
    context = output["additionalContext"]
    assert context.startswith("THALIRIS_RUNTIME_DRIFT: ") and context.endswith("assurance UNKNOWN.")
    assert "platform preflight unavailable" not in context and "thaliris_codex/cli.py" in context


@windows
@pytest.mark.parametrize("damage", ["runtime", "preflight", "trampoline", "non_git"])
def test_degraded_collaboration_matches_lifecycle(tmp_path, pinned_test_thaliris, damage):
    """Exercise both packed recovery entries and the on-disk preflight."""
    repo = tmp_path
    if damage == "non_git":
        repo = tmp_path / "nested"
        repo.mkdir()
        marker = tmp_path / lifecycle.PROJECT_ACTIVATION_MARKER
        marker.parent.mkdir()
        marker.write_text('{"format":"thaliris-project-activation-v1"}')
    command, home = _windows_hook(repo, pinned_test_thaliris[0])
    if damage == "preflight":
        (home / host_preflight.NAME).unlink()
    if damage == "trampoline":
        (home / lifecycle.HOST_HOOK_SCRIPT_NAME).unlink()
    digest = lifecycle._identity_hash
    task = "adf16584-f390-4bfe-9c1f-af7eec63a006"
    audit = tmp_path / ".context/audit"
    association = audit / f"session-tasks/{digest('owner')}.json"
    association.parent.mkdir(parents=True)
    association.write_text(json.dumps({"version": 1, "task_id": task}))
    ledger = audit / f"lifecycle/{digest(task)[:24]}.json"
    ledger.parent.mkdir()
    named = {"managed": True, "task_name_hash": digest("/root/one"), "agent_id_hash": digest("thread")}
    pending = {"task_name_hash": digest("/root/two")}
    parallel = {"task_name_hash": digest("/root/group/three"), "native_agent_id_hash": digest("reserved")}
    ordinary = {"managed": False, "task_name_hash": digest("/root/ordinary")}
    data = json.dumps({"task_id": task, "children": [named, ordinary], "pending_authorized_spawn": pending,
                       "pending_authorized_spawns": [parallel]})
    ledger.write_text(data)
    cases = [
        ("collaboration.followup_task", {"target": "one"}, {}),
        ("collaborationsend_message", {"target": "group/three"}, {}),
        ("followup_task", {"agent_id": "thread"}, {}),
        ("send_message", {"target": "ordinary"}, {}),
    ]
    if damage == "runtime":
        cases += [
            ("send_message", {"target": "two"}, {}),
            ("send_message", {"target": "/root/one"}, {"agent_id": "child"}),
            ("followup_task", {"target": "thread"}, {}),
            ("send_message", {"target": "thread"}, {}),
            ("send_message", {"target": "one"}, {"agent_id": "child"}),
            ("followup_task", {"target": "one"}, {"agent_type": "worker"}),
            ("followup_task", {"target": "unknown", "id": "thread"}, {}),
            ("followup_task", {"task_name": "two"}, {}),
            ("followup_task", {"task_id": "/root/two"}, {}),
            ("send_input", {"target": "one"}, {}),
            ("send_input", {}, {"input": {"id": "reserved"}}),
        ]
    for tool, arguments, extra in cases:
        payload = {"session_id": "owner", "tool_name": tool, "tool_input": arguments, **extra}
        expected = lifecycle._collaboration_targets([named, pending, parallel], payload)
        output = _context(_run(command, tmp_path, home, payload, THALIRIS_HANDOFF_ID="", **RESTRICTED))
        assert "THALIRIS_RUNTIME_DRIFT" in output["additionalContext"]
        assert output.get("permissionDecision") == ("deny" if expected else None), payload
    if damage == "non_git":
        payload = {"session_id": "owner", "tool_name": "followup_task", "tool_input": {"target": "one"}}
        for cwd in (repo, tmp_path):
            if cwd == tmp_path:
                marker.write_text("{}")
            output = _context(_run(command, repo, home, {**payload, "cwd": str(cwd)}, THALIRIS_HANDOFF_ID=""))
            assert "permissionDecision" not in output
    assert ledger.read_text() == data


def _upgrade(tmp_path, exe, monkeypatch, generation):
    """Host loaded hooks for generation G0; disk now holds committed G1."""
    real = lifecycle.host_hook_script_bytes
    earlier = real() + b"rem earlier committed generation\r\n"
    monkeypatch.setattr(lifecycle, "host_hook_script_bytes", lambda previous=False, *, prior=None: earlier)
    stale_command, home = _windows_hook(tmp_path, exe, drift=False)
    monkeypatch.setattr(lifecycle, "host_hook_script_bytes", real)
    hook = home / lifecycle.HOST_HOOK_SCRIPT_NAME
    hook.write_bytes(real())
    encode = lambda data: base64.b64encode(data).decode("ascii")
    record = {"format": "thaliris-host-transition-v1", "phase": "PREPARED" if generation == "uncommitted" else "COMMITTED",
              "before": {lifecycle.HOST_HOOK_SCRIPT_NAME: encode(b"unrelated" if generation == "unrelated" else earlier)},
              "after": {runtime_identity.MANIFEST_NAME: encode((home / runtime_identity.MANIFEST_NAME).read_bytes()),
                        lifecycle.HOST_HOOK_SCRIPT_NAME: encode(real()),
                        host_preflight.NAME: encode((home / host_preflight.NAME).read_bytes())}}
    if generation != "absent":
        archive = home / "thaliris-host-generations" / (hashlib.sha256(json.dumps(record).encode()).hexdigest() + ".json")
        archive.parent.mkdir()
        archive.write_text(json.dumps(record, sort_keys=True) + "\n")
    if generation == "damaged_current":
        (exe.parent.parent / "Lib/site-packages/thaliris_codex/cli.py").write_text("tampered runtime")
    if generation == "missing_file":
        (exe.parent.parent / "Lib/site-packages/thaliris_codex/cli.py").unlink()
    if generation == "extra_file":
        (exe.parent.parent / "Lib/site-packages/unlisted.py").write_text("unexpected runtime file")
    if generation == "foreign_hook":
        hook.write_bytes(real() + b"rem not the committed generation\r\n")
    if generation == "damaged_preflight":
        (home / host_preflight.NAME).write_bytes(host_preflight.script_bytes() + b"\n# damaged after upgrade\n")
    if generation == "missing_preflight":
        (home / host_preflight.NAME).unlink()
    return stale_command, home


@windows
@pytest.mark.parametrize("generation", ["committed", "absent", "uncommitted", "unrelated", "damaged_current",
                                        "missing_file", "extra_file",
                                        "foreign_hook", "damaged_preflight", "missing_preflight"])
def test_unrestarted_host_after_upgrade_is_distinguished_from_drift(tmp_path, pinned_test_thaliris, monkeypatch,
                                                                     generation):
    exe, _ = pinned_test_thaliris
    command, home = _upgrade(tmp_path, exe, monkeypatch, generation)
    for payload, denied in ((ORDINARY, False), (WRITE_STATE, True)):
        output = _context(_run(command, tmp_path, home, payload, **RESTRICTED))
        assert (output.get("permissionDecision") == "deny") == denied
        context = output["additionalContext"]
        assert context.endswith("assurance UNKNOWN.")
        if generation == "committed":
            assert context.startswith("THALIRIS_RUNTIME_STALE_HOST_LOAD: ")
            assert "Restart Codex once" in context and "delegated mode are kept" in context
        else:
            assert context.startswith("THALIRIS_RUNTIME_DRIFT: ") and "(script drift)" in context
            assert "STALE_HOST_LOAD" not in context


@windows
def test_restarted_host_dispatches_the_upgraded_generation(tmp_path, pinned_test_thaliris, monkeypatch):
    exe, _ = pinned_test_thaliris
    _stale, home = _upgrade(tmp_path, exe, monkeypatch, "committed")
    launcher = exe.parent / "dispatch.cmd"
    manifest = (home / runtime_identity.MANIFEST_NAME).read_bytes()
    # A restarted Host loads the registration for the files now on disk.
    command = lifecycle.host_hook_spec(home, launcher, hashlib.sha256(launcher.read_bytes()).hexdigest(),
                                       runtime_identity.manifest_identity(manifest))["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    for payload in (ORDINARY, WRITE_STATE):
        assert b"SHOULD_NOT_EXECUTE" in _run(command, tmp_path, home, payload, **RESTRICTED).stdout
