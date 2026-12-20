import hashlib
import json
from pathlib import Path

import pytest

from thaliris_codex import codex_adapter, codex_bootstrap as bootstrap, controller_instructions, lifecycle, runtime_identity
from thaliris import core
from thaliris_codex import cli
from tests.test_evidence_continuity_adapter import evidence_task, _event


@pytest.fixture(autouse=True)
def hypothetical_controller_contract(monkeypatch):
    """Synthetic receipt unit contract; never evidence about the live Host."""
    original = lifecycle._controller_actor_assurance
    monkeypatch.setattr(lifecycle, "_controller_actor_assurance", lambda payload:
                        "CONTROLLER" if original(payload) == "UNKNOWN" else original(payload))
    # The read-only catalog freshness report would otherwise describe whichever
    # Host this test runs on; it is covered by tests/test_catalog_refresh.py.
    from thaliris_codex import catalog_refresh
    monkeypatch.setattr(catalog_refresh, "state", lambda _home: {"ok": True, "status": catalog_refresh.NOT_MANAGED})


def test_zero_state_rejects_obsolete_executable_protocol_signal(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["thaliris"])
    calls = []

    def invoke(executable, root, command):
        calls.append(command)
        if command == "bootstrap-check":
            return {"ok": True, "project_definition_present": "NO"}
        return {"ok": True, "project_definition_present": "YES", "session_restart_required": True, "manual_action_required": []}

    monkeypatch.setattr(bootstrap, "_invoke", invoke)
    result = bootstrap.bootstrap(tmp_path)
    assert result["status"] == "EXECUTABLE_PROTOCOL_SKEW"
    assert result["session_restart_required"] is False
    assert calls == ["bootstrap-check", "init"]


def test_manual_action_is_terminal_without_retry(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["thaliris"])
    calls = []

    def invoke(executable, root, command):
        calls.append(command)
        if command == "bootstrap-check":
            return {"ok": True, "project_definition_present": "NO"}
        return {"ok": True, "project_definition_present": "NO", "manual_action_required": [".codex/hooks.json"]}

    monkeypatch.setattr(bootstrap, "_invoke", invoke)
    result = bootstrap.bootstrap(tmp_path)
    assert result["status"] == "MANUAL_ACTION_REQUIRED"
    assert calls == ["bootstrap-check", "init"]


def test_bootstrap_forwards_exact_managed_definition_recovery_action(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["thaliris"])
    digest = "a" * 64
    calls = []

    def invoke(executable, root, command):
        calls.append(command)
        payload = {
            "ok": True,
            "project_definition_present": "NO",
            "instruction_definition_present": "NO",
            "definition_recovery_status": "EXPLICIT_CONFIRMATION_REQUIRED",
            "managed_instruction_state": "USER",
            "managed_instruction_sha256": digest,
            "managed_instruction_recovery_action": f"thaliris init --accept-managed-instruction-sha256 {digest}",
        }
        if command == "init":
            payload["manual_action_required"] = ["AGENTS.md"]
            payload["changed"] = False
        return payload

    monkeypatch.setattr(bootstrap, "_invoke", invoke)
    result = bootstrap.bootstrap(tmp_path)
    assert result["status"] == "MANUAL_ACTION_REQUIRED"
    assert result["definition_recovery_status"] == "EXPLICIT_CONFIRMATION_REQUIRED"
    assert result["managed_instruction_recovery_action"] == f"thaliris init --accept-managed-instruction-sha256 {digest}"
    assert calls == ["bootstrap-check", "init"]


def test_manual_action_does_not_hide_executable_protocol_skew(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["thaliris"])
    calls = []

    def invoke(executable, root, command):
        calls.append(command)
        if command == "bootstrap-check":
            return {"ok": True, "project_definition_present": "NO"}
        return {
            "ok": True,
            "project_definition_present": "YES",
            "session_restart_required": True,
            "manual_action_required": ["docs/thaliris-role-packs.md"],
        }

    monkeypatch.setattr(bootstrap, "_invoke", invoke)
    result = bootstrap.bootstrap(tmp_path)
    assert result["status"] == "EXECUTABLE_PROTOCOL_SKEW"
    assert result["session_restart_required"] is False

    # An obsolete restart field means executable protocol skew; bootstrap does
    # not claim to fence a later CLI invocation or an old Root process.
    monkeypatch.setattr(
        bootstrap,
        "_invoke",
        lambda executable, root, command: {"ok": True, "project_definition_present": "YES"},
    )
    later = bootstrap.bootstrap(tmp_path)
    assert later["status"] == "READY"
    assert later["init_invoked"] is False
    assert later["session_restart_required"] is False
    assert calls == ["bootstrap-check", "init"]


def test_initialized_workspace_does_not_init(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["thaliris"])
    calls = []
    monkeypatch.setattr(bootstrap, "_invoke", lambda executable, root, command: calls.append(command) or {"ok": True, "project_definition_present": "YES"})
    result = bootstrap.bootstrap(tmp_path)
    assert result == {"ok": True, "status": "READY", "project_definition_present": "YES", "init_invoked": False, "session_restart_required": False,
                      "controller_actor_assurance": "CONTROLLER", "ordinary_workspace_work_allowed": True,
                      **bootstrap.controller_guidance_fields(),
                      "preserved_manual_followup": []}
    assert calls == ["bootstrap-check"]


def test_zero_state_init_does_not_claim_or_create_host_role_catalog(tmp_path: Path):
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    result = codex_adapter.init(tmp_path)
    assert result["project_definition_present"] == "YES"
    assert result["role_catalog_changed"] is False
    assert result["new_role_profile_files"] == []
    assert result["host_role_catalog_status"] == "HOST_ROLE_CATALOG_UNKNOWN"
    assert not (tmp_path / ".codex" / "agents").exists()


def test_probe_failure_calibrates_restart_boolean(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["thaliris"])
    monkeypatch.setattr(
        bootstrap,
        "_invoke",
        lambda executable, root, command: {
            "ok": False,
            "error": "probe failed",
            "session_restart_required": "not-a-boolean",
        },
    )
    result = bootstrap.bootstrap(tmp_path)
    assert result["status"] == "BOOTSTRAP_UNAVAILABLE"
    assert result["session_restart_required"] is False


def test_nonzero_native_response_preserves_restart_signal(monkeypatch, tmp_path: Path):
    native = {
        "ok": False,
        "error": "restart required",
        "session_restart_required": True,
    }

    class Completed:
        returncode = 7
        stdout = json.dumps(native)
        stderr = ""

    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *args, **kwargs: Completed())
    result = bootstrap._invoke(["thaliris"], tmp_path, "bootstrap-check")

    assert result["session_restart_required"] is True
    assert result["response"] == native

    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["thaliris"])
    outer = bootstrap.bootstrap(tmp_path)
    assert outer["status"] == "BOOTSTRAP_UNAVAILABLE"
    assert outer["session_restart_required"] is False


def test_nonzero_native_response_normalizes_false_or_missing_restart(monkeypatch, tmp_path: Path):
    class Completed:
        returncode = 7
        stderr = ""

    for native in ({"session_restart_required": False}, {}):
        Completed.stdout = json.dumps(native)
        monkeypatch.setattr(bootstrap.subprocess, "run", lambda *args, **kwargs: Completed())
        result = bootstrap._invoke(["thaliris"], tmp_path, "bootstrap-check")
        assert result["session_restart_required"] is False


def test_invoke_exception_always_includes_false_restart(monkeypatch, tmp_path: Path):
    def raise_os_error(*args, **kwargs):
        raise OSError("unable to execute")

    monkeypatch.setattr(bootstrap.subprocess, "run", raise_os_error)
    result = bootstrap._invoke(["thaliris"], tmp_path, "bootstrap-check")
    assert result == {
        "ok": False,
        "error": "unable to execute",
        "session_restart_required": False,
    }


def test_invoke_malformed_json_always_includes_false_restart(monkeypatch, tmp_path: Path):
    class Completed:
        returncode = 0
        stdout = "not json"
        stderr = "diagnostic"

    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *args, **kwargs: Completed())
    result = bootstrap._invoke(["thaliris"], tmp_path, "bootstrap-check")
    assert result["session_restart_required"] is False
    assert result["error"] == "trusted executable returned non-JSON output"


def test_invoke_non_object_json_always_includes_false_restart(monkeypatch, tmp_path: Path):
    class Completed:
        returncode = 0
        stdout = "[]"
        stderr = ""

    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *args, **kwargs: Completed())
    result = bootstrap._invoke(["thaliris"], tmp_path, "bootstrap-check")
    assert result == {
        "ok": False,
        "error": "trusted executable returned a non-object JSON value",
        "session_restart_required": False,
    }


def test_invoke_success_normalizes_restart_to_strict_boolean(monkeypatch, tmp_path: Path):
    class Completed:
        returncode = 0
        stderr = ""

    current = {
        "managed_hook_abi": lifecycle.MANAGED_HOOK_ABI,
        "executable_adapter_protocol_version": lifecycle.CODEX_ADAPTER_PROTOCOL_VERSION,
        "controller_bridge_content": "managed text",
        "controller_bridge_sha256": hashlib.sha256(b"managed text").hexdigest(),
    }
    for native in (True, False, None, "true", 1):
        Completed.stdout = json.dumps({"ok": True, "session_restart_required": native, **current})
        monkeypatch.setattr(bootstrap.subprocess, "run", lambda *args, **kwargs: Completed())
        result = bootstrap._invoke(["thaliris"], tmp_path, "bootstrap-check")
        assert result["session_restart_required"] is False
        if native is True:
            assert result["status"] == "EXECUTABLE_PROTOCOL_SKEW"
        assert type(result["session_restart_required"]) is bool

    Completed.stdout = json.dumps({"ok": True, **current})
    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *args, **kwargs: Completed())
    result = bootstrap._invoke(["thaliris"], tmp_path, "bootstrap-check")
    assert result["session_restart_required"] is False
    assert type(result["session_restart_required"]) is bool


def test_bootstrap_protocol_expectations_follow_lifecycle_authority():
    assert bootstrap.EXPECTED_MANAGED_HOOK_ABI == lifecycle.MANAGED_HOOK_ABI
    assert bootstrap.EXPECTED_ADAPTER_PROTOCOL_VERSION == lifecycle.CODEX_ADAPTER_PROTOCOL_VERSION


def test_invoke_rejects_old_executable_protocol(monkeypatch, tmp_path: Path):
    class Completed:
        returncode = 0
        stdout = json.dumps({"ok": True, "project_definition_present": "YES"})
        stderr = ""

    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *args, **kwargs: Completed())
    result = bootstrap._invoke(["thaliris"], tmp_path, "bootstrap-check")
    assert result["status"] == "EXECUTABLE_PROTOCOL_SKEW"
    assert result["session_restart_required"] is False


def test_malformed_probe_manual_action_rejects_executable_protocol_skew(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["thaliris"])
    monkeypatch.setattr(
        bootstrap,
        "_invoke",
        lambda executable, root, command: {
            "ok": True,
            "project_definition_present": "YES",
            "manual_action_required": "malformed",
            "session_restart_required": True,
        },
    )
    result = bootstrap.bootstrap(tmp_path)
    assert result["status"] == "EXECUTABLE_PROTOCOL_SKEW"
    assert result["session_restart_required"] is False


def test_invalid_probe_definition_rejects_executable_protocol_skew(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["thaliris"])
    monkeypatch.setattr(
        bootstrap,
        "_invoke",
        lambda executable, root, command: {
            "ok": True,
            "project_definition_present": "INVALID",
            "manual_action_required": [],
            "session_restart_required": True,
        },
    )
    result = bootstrap.bootstrap(tmp_path)
    assert result["status"] == "EXECUTABLE_PROTOCOL_SKEW"
    assert result["session_restart_required"] is False


def test_no_restart_init_ready_calibrates_false(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["thaliris"])

    def invoke(executable, root, command):
        if command == "bootstrap-check":
            return {"ok": True, "project_definition_present": "NO"}
        return {"ok": True, "project_definition_present": "YES", "manual_action_required": [], "session_restart_required": False}

    monkeypatch.setattr(bootstrap, "_invoke", invoke)
    result = bootstrap.bootstrap(tmp_path)
    assert result == {"ok": True, "status": "READY", "init_invoked": True, "session_restart_required": False,
                      "controller_actor_assurance": "CONTROLLER", "ordinary_workspace_work_allowed": True,
                      **bootstrap.controller_guidance_fields(),
                      "preserved_manual_followup": []}


def test_untrusted_executable_stops_before_probe(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: None)
    result = bootstrap.bootstrap(tmp_path)
    assert result["status"] == "BOOTSTRAP_UNAVAILABLE"
    assert result["manual_action_required"] == ["canonical_executable_unavailable"]
    assert result["session_restart_required"] is False


def test_cli_non_directory_root_returns_structured_bootstrap_failure(tmp_path: Path, capsys):
    root = tmp_path / "file.txt"
    root.write_text("user bytes", encoding="utf-8")
    exit_code = cli.main(["--root", str(root), "codex-bootstrap"])

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.err == ""
    assert captured.out.count("\n") == 1
    assert json.loads(captured.out) == {
        "error": "--root must be an existing directory",
        "ok": False,
        "status": "BOOTSTRAP_UNAVAILABLE",
        "session_restart_required": False,
        **bootstrap.controller_guidance_fields(),
    }


def test_cli_dispatch_exception_has_explicit_restart_boolean(monkeypatch, tmp_path: Path, capsys):
    monkeypatch.setattr(
        cli.codex_bootstrap,
        "bootstrap",
        lambda root: (_ for _ in ()).throw(RuntimeError("not a Git workspace")),
    )
    exit_code = cli.main(["--root", str(tmp_path), "codex-bootstrap"])

    captured = capsys.readouterr()
    assert exit_code == 3
    assert json.loads(captured.out) == {
        "error": "not a Git workspace",
        "ok": False,
        "status": "BOOTSTRAP_UNAVAILABLE",
        "session_restart_required": False,
        **bootstrap.controller_guidance_fields(),
    }


def test_cli_malformed_bootstrap_invocation_has_explicit_restart_boolean(capsys):
    exit_code = cli.main(["codex-bootstrap", "--invalid"])

    captured = capsys.readouterr()
    assert exit_code == 2
    result = json.loads(captured.out)
    assert result["ok"] is False
    assert result["session_restart_required"] is False
    assert type(result["session_restart_required"]) is bool


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        # Values beginning with a dash still follow argparse's root-value
        # grammar when they are valid values, while an option-like value does
        # not resolve a command.
        (["--root", "-1", "codex-bootstrap", "--invalid"], "codex-bootstrap"),
        (["--root", "-", "codex-bootstrap", "--invalid"], "codex-bootstrap"),
        (["--root=-x", "codex-bootstrap", "--invalid"], "codex-bootstrap"),
        # Global abbreviations are parsed by the same grammar as _parser().
        (["--roo", "some-root", "codex-bootstrap", "--invalid"], "codex-bootstrap"),
        (["--pre", "codex-bootstrap", "--invalid"], "codex-bootstrap"),
        (["-h", "codex-bootstrap", "--invalid"], "codex-bootstrap"),
        (["--help", "codex-bootstrap", "--invalid"], "codex-bootstrap"),
        # The probe recognizes the command after an end marker even where the
        # real subparser's execution behavior differs by Python version.
        (["--", "codex-bootstrap", "--invalid"], "codex-bootstrap"),
        # Unknown options are left to parse_known_args while the first
        # positional command remains observable.
        (["--unknown", "codex-bootstrap", "--invalid"], "codex-bootstrap"),
        (["codex-bootstrap", "--root", "--pretty"], "codex-bootstrap"),
        # These must not turn a root value, unresolved root, or another
        # command into a bootstrap request.
        (["--root", "codex-bootstrap"], None),
        (["--root", "-x", "codex-bootstrap"], None),
        (["--root", "--", "codex-bootstrap"], None),
        (["version", "codex-bootstrap", "--invalid"], "version"),
    ],
)
def test_requested_command_uses_shared_argparse_grammar(argv, expected):
    assert cli._requested_command(argv) == expected


@pytest.mark.parametrize(
    "argv",
    [
        ["--root", "-1", "codex-bootstrap", "--invalid"],
        ["--root", "-", "codex-bootstrap", "--invalid"],
        ["--root=-x", "codex-bootstrap", "--invalid"],
        ["--roo", "some-root", "codex-bootstrap", "--invalid"],
        ["--pre", "codex-bootstrap", "--invalid"],
        ["--", "codex-bootstrap", "--invalid"],
        ["--unknown", "codex-bootstrap", "--invalid"],
        ["codex-bootstrap", "--root", "--pretty"],
    ],
)
def test_cli_probe_strict_schema_covers_malformed_bootstrap_matrix(argv, capsys):
    exit_code = cli.main(argv)

    captured = capsys.readouterr()
    assert exit_code == 2
    result = json.loads(captured.out)
    assert result["ok"] is False
    assert result["session_restart_required"] is False
    assert type(result["session_restart_required"]) is bool


@pytest.mark.parametrize(
    "argv",
    [
        ["--root", "codex-bootstrap"],
        ["--root", "-x", "codex-bootstrap"],
        ["--root", "--", "codex-bootstrap"],
        ["version", "codex-bootstrap", "--invalid"],
        ["version", "--pretty", "codex-bootstrap"],
    ],
)
def test_cli_probe_generic_schema_covers_false_positive_matrix(argv, capsys):
    exit_code = cli.main(argv)

    captured = capsys.readouterr()
    assert exit_code == 2
    result = json.loads(captured.out)
    assert result["ok"] is False
    assert "session_restart_required" not in result


@pytest.mark.parametrize(
    "argv",
    [
        ["version", "codex-bootstrap"],
        ["--root", "codex-bootstrap"],
    ],
)
def test_cli_unrelated_malformed_invocations_keep_normal_error_schema(argv, capsys):
    exit_code = cli.main(argv)

    captured = capsys.readouterr()
    assert exit_code == 2
    result = json.loads(captured.out)
    assert result["ok"] is False
    assert "session_restart_required" not in result


@pytest.mark.parametrize(
    "argv",
    [
        ["--root"],
        ["--root", "--pretty", "codex-bootstrap"],
        ["--root", "-x", "codex-bootstrap"],
        ["--pretty", "--root", "--pretty", "codex-bootstrap"],
        ["--root", "--root=some-root", "codex-bootstrap"],
    ],
)
def test_cli_unresolved_root_does_not_leak_bootstrap_schema(argv, capsys):
    assert cli._requested_command(argv) is None

    exit_code = cli.main(argv)

    captured = capsys.readouterr()
    assert exit_code == 2
    result = json.loads(captured.out)
    assert result["ok"] is False
    assert "session_restart_required" not in result


@pytest.mark.parametrize(
    "argv",
    [
        ["--root", "some-root", "codex-bootstrap", "--invalid"],
        ["--root=some-root", "codex-bootstrap", "--invalid"],
        ["--pretty", "codex-bootstrap", "--invalid"],
        ["--root", "some-root", "--pretty", "codex-bootstrap", "--invalid"],
        ["codex-bootstrap", "--root", "some-root", "--invalid"],
    ],
)
def test_cli_malformed_bootstrap_command_is_scoped_across_global_option_placements(argv, capsys):
    exit_code = cli.main(argv)

    captured = capsys.readouterr()
    assert exit_code == 2
    result = json.loads(captured.out)
    assert result["ok"] is False
    assert result["session_restart_required"] is False
    assert type(result["session_restart_required"]) is bool


@pytest.mark.parametrize("exception", [OSError, RuntimeError])
def test_cli_root_resolution_exception_has_bootstrap_restart_boolean(monkeypatch, tmp_path: Path, capsys, exception):
    original_resolve = Path.resolve

    def fail_for_root(self, *args, **kwargs):
        if self == tmp_path:
            raise exception("root resolution failed")
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", fail_for_root)
    exit_code = cli.main(["--root", str(tmp_path), "codex-bootstrap"])

    captured = capsys.readouterr()
    assert exit_code == 2
    result = json.loads(captured.out)
    assert result == {
        "error": "root resolution failed",
        "ok": False,
        "status": "BOOTSTRAP_UNAVAILABLE",
        "session_restart_required": False,
        **bootstrap.controller_guidance_fields(),
    }
    assert result["session_restart_required"] is False
    assert type(result["session_restart_required"]) is bool


def test_module_entrypoint_exception_has_explicit_restart_boolean(monkeypatch, tmp_path: Path, capsys):
    monkeypatch.setattr(
        bootstrap,
        "bootstrap",
        lambda root: (_ for _ in ()).throw(RuntimeError("not a Git workspace")),
    )
    exit_code = bootstrap.main(["--root", str(tmp_path)])

    captured = capsys.readouterr()
    assert exit_code == 3
    assert json.loads(captured.out) == {
        "error": "not a Git workspace",
        "ok": False,
        "status": "BOOTSTRAP_UNAVAILABLE",
        "session_restart_required": False,
        **bootstrap.controller_guidance_fields(),
    }


def test_module_entrypoint_parse_error_has_explicit_restart_boolean(capsys):
    exit_code = bootstrap.main(["--invalid"])

    captured = capsys.readouterr()
    assert exit_code == 3
    result = json.loads(captured.out)
    assert result["ok"] is False
    assert result["session_restart_required"] is False
    assert type(result["session_restart_required"]) is bool


def test_native_bootstrap_check_has_explicit_restart_boolean(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(core, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(
        codex_adapter,
        "_project_definition_facts",
        lambda root, codex_home=None: {"project_definition_present": "YES"},
    )
    result = codex_adapter.bootstrap_check(tmp_path)
    assert result["session_restart_required"] is False
    assert type(result["session_restart_required"]) is bool


def test_bootstrap_uses_full_installed_runtime_manifest(tmp_path: Path, monkeypatch, pinned_test_thaliris):
    executable, _ = pinned_test_thaliris
    home = tmp_path / "codex-home"
    home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("THALIRIS_EXECUTABLE", str(executable))
    (home / runtime_identity.MANIFEST_NAME).write_bytes(runtime_identity.manifest_bytes(executable))
    assert bootstrap._trusted_executable() == [str(executable)]

    package = executable.parent.parent / "Lib" / "site-packages" / "thaliris_codex" / "cli.py"
    package.write_text("changed\n", encoding="utf-8")
    assert bootstrap._trusted_executable() is None
    assert (home / runtime_identity.MANIFEST_NAME).is_file()


def test_active_task_yields_exact_recovery_without_probe_or_init(tmp_path: Path, monkeypatch):
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    codex_adapter.init(tmp_path)
    started = core.task_start(tmp_path, "unfinished", None, None)
    owner = hashlib.sha256(b"owning-session").hexdigest()
    lifecycle.record_task_start_owner(tmp_path, started["task_id"], owner)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["installed"])
    monkeypatch.setattr(bootstrap, "_invoke", lambda *args: (_ for _ in ()).throw(AssertionError("no project probe")))

    result = bootstrap.bootstrap(tmp_path)
    state = core._state_path(tmp_path).read_bytes()
    ledger = lifecycle._lifecycle_path(tmp_path, started["task_id"]).read_bytes()
    assert result["status"] == "UNKNOWN"
    assert result["init_invoked"] is False
    assert result["recovery"] == {
        "status": "ACTIVE", "task_id": started["task_id"], "revision": started["revision"],
        "state_sha256": hashlib.sha256(state).hexdigest(),
        "lifecycle_sha256": hashlib.sha256(ledger).hexdigest(),
        "owner_session_id_hash": owner, "owner_provenance": "TASK_START",
        "current_session_owner_match": "UNKNOWN",
    }


def test_unselected_invalid_legacy_state_does_not_become_current_task(tmp_path: Path, monkeypatch):
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    state = tmp_path / ".context" / "state.json"
    state.parent.mkdir()
    state.write_text('{"status":"ACTIVE"}', encoding="utf-8")
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["installed"])
    monkeypatch.setattr(bootstrap, "_invoke", lambda *args: {
        "ok": True, "project_definition_present": "YES",
        "controller_bridge_content": "managed text", "controller_bridge_sha256": hashlib.sha256(b"managed text").hexdigest(),
    })
    result = bootstrap.bootstrap(tmp_path)
    assert result["status"] == "READY"
    assert result["init_invoked"] is False
    assert state.read_text(encoding="utf-8") == '{"status":"ACTIVE"}'


def test_ready_exposes_single_receipt_and_global_instruction_is_one_command(tmp_path: Path, monkeypatch):
    digest = hashlib.sha256(b"managed text").hexdigest()
    monkeypatch.setattr(bootstrap, "_repo_root", lambda path: tmp_path)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["installed"])
    monkeypatch.setattr(bootstrap, "_invoke", lambda *args: {
        "ok": True, "project_definition_present": "YES",
        "controller_bridge_content": "managed text", "controller_bridge_sha256": digest,
    })
    result = bootstrap.bootstrap(tmp_path)
    assert result["task_start_receipt"] == digest
    assert "controller_bridge_sha256" not in result
    assert "controller_bridge_content" not in result
    rendered = codex_adapter._global_agents_block(Path("C:/installed/thaliris.exe"), digest).decode("utf-8")
    assert rendered.count("--root <repo> controller-instructions") == 1
    assert rendered.count("--root <repo> codex-bootstrap") == 1
    assert "bootstrap-check" not in rendered and "Get-FileHash" not in rendered


def test_global_renderer_carries_shared_working_principles_inside_owned_span():
    from thaliris_codex import dispatch

    digest = hashlib.sha256(b"managed text").hexdigest()
    rendered = codex_adapter._global_agents_block(Path("C:/installed/thaliris.exe"), digest)
    # The whole render is the installer-synchronized managed span; no manual
    # edit of the protected global block is needed or permitted.
    assert codex_adapter._global_agents_span(rendered) == (0, len(rendered))
    before, owner = rendered.decode().split("### Owning Controller only")
    routing, shared = owner.split("### Shared work")
    assert "Managed children" in before and "selected handoff" in before
    assert "next_dispatch" not in before + shared
    assert "next_dispatch.work" in routing and "`role`" in routing
    for work in dispatch.WORK_ROLES:
        assert routing.count(f"`{work}`") == 1
    assert "gpt-" not in routing
    cues = " ".join(routing.lower().split())
    for cue in ("compaction", "persistent mode", "without bootstrap or `next_dispatch`",
                "deliverable", "open decisions", "role descriptions", "generic agents", "do not carry over"):
        assert cue in cues


def test_explicit_non_git_project_bootstraps_without_git_init(tmp_path: Path, monkeypatch):
    from thaliris_codex import host_transition

    project = tmp_path / "new-project"
    project.mkdir()
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    (unrelated / "user-notes.txt").write_text("keep\n", encoding="utf-8")
    monkeypatch.setattr(host_transition, "pending", lambda *_args: False)

    calls = []

    def invoke(executable, root, command):
        calls.append((Path(root), command))
        if command == "bootstrap-check":
            return {"ok": True, "project_definition_present": "NO"}
        return {"ok": True, "project_definition_present": "YES", "manual_action_required": []}

    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["installed"])
    monkeypatch.setattr(bootstrap, "_invoke", invoke)
    result = bootstrap.bootstrap(project)

    assert result["status"] == "READY" and result["init_invoked"] is True
    assert calls == [(project.resolve(), "bootstrap-check"), (project.resolve(), "init")]
    assert not (project / ".git").exists()
    assert not (unrelated / ".git").exists()
    assert [item.name for item in unrelated.iterdir()] == ["user-notes.txt"]


@pytest.mark.parametrize("status", ["READY", "CURRENT_CONTINUATION", "MANUAL_ACTION_REQUIRED", "UNKNOWN", "INVALID_STATE"])
def test_required_bootstrap_starts_guidance_delivery_without_granting_authority(tmp_path, monkeypatch, status):
    from thaliris_codex import host_transition
    monkeypatch.setattr(host_transition, "pending", lambda *_args: False)
    monkeypatch.setattr(lifecycle, "_controller_actor_assurance", lambda _payload: "UNKNOWN")
    calls = []
    original = {"ok": status in {"READY", "CURRENT_CONTINUATION"}, "status": status,
                "task_start_receipt": "a" * 64, "init_invoked": False, "session_restart_required": False}
    monkeypatch.setattr(bootstrap, "_bootstrap", lambda root, attestation: calls.append((root, attestation)) or dict(original))
    result = bootstrap.bootstrap(tmp_path)
    assert calls == [(tmp_path, None)]
    assert result["task_start_receipt"] == original["task_start_receipt"]
    assert result["controller_actor_assurance"] == "UNKNOWN"
    assert result["managed_control_authority"] == "EXPLICIT_CONTROLLER_ASSERTION_REQUIRED"
    guidance = result["controller_guidance"]
    assert result["controller_guidance_delivery"] == "INCLUDED"
    assert result["controller_guidance_delivery_complete"] is True
    assert result["controller_guidance_complete_acknowledgement"] is False
    assert result["controller_guidance_offset"] == 0
    assert result["controller_guidance_end_offset"] == len(guidance)
    assert result["controller_guidance_next_offset"] is None
    assert result["controller_guidance_next_command"] is None
    assert "controller_guidance_delivery_instructions" not in result
    assert guidance == bootstrap.controller_guidance()
    if status == "READY":
        assert result["status"] == "READY"
        assert result["managed_control_authority"] == "EXPLICIT_CONTROLLER_ASSERTION_REQUIRED"
    assert "--maintenance-contract" not in codex_adapter._global_agents_block().decode()


def test_bootstrap_deduplicates_only_an_explicit_exact_guidance_digest_across_roots(tmp_path, monkeypatch, capsys):
    import subprocess

    from thaliris_codex import host_transition

    monkeypatch.setattr(host_transition, "pending", lambda *_args: False)
    monkeypatch.setattr(lifecycle, "_controller_actor_assurance", lambda _payload: "UNKNOWN")
    roots = [tmp_path / "first", tmp_path / "second"]
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "host"))
    for root in roots:
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / "AGENTS.md").write_text("local rules", encoding="utf-8")
    entry = roots[1] / "AGENTS.override.md"
    entry.write_text("project-private instructions", encoding="utf-8")
    monkeypatch.chdir(roots[0])
    calls = []
    monkeypatch.setattr(
        bootstrap,
        "_bootstrap",
        lambda root, attestation: calls.append((root, attestation)) or {
            "ok": True, "status": "READY", "init_invoked": False,
        },
    )

    first = bootstrap.bootstrap(roots[0])
    assert "target_project" not in first
    body = first["controller_guidance"]
    assert first["controller_guidance_delivery"] == "INCLUDED"
    assert body == bootstrap.controller_guidance()
    assert first["controller_guidance_delivery_complete"] is True
    assert first["controller_guidance_next_command"] is None

    # Recovery returns exactly the same frame as normal delivery.
    assert cli.main(["controller-instructions", "--resident"]) == 0
    complete = json.loads(capsys.readouterr().out)
    assert f"sha256={complete['controller_guidance_sha256']}" in complete["content"]
    digest = complete["controller_guidance_sha256"]
    assert digest == first["controller_guidance_sha256"]

    second = bootstrap.bootstrap(roots[1], controller_guidance_sha256=digest)
    assert second["target_project"]["entry"] == str(entry.resolve())
    assert "AGENTS.md" in second["target_project"]["guidance"]
    assert "project-private instructions" not in json.dumps(second)
    assert second["controller_guidance_delivery"] == "OMITTED_ACKNOWLEDGED"
    assert second["controller_guidance_sha256"] == digest
    assert second["controller_guidance_utf8_bytes"] == first["controller_guidance_utf8_bytes"]
    assert "controller_guidance" not in second
    assert calls == [(roots[0], None), (roots[1], None)]

    # A fresh context supplies no prior digest and receives the whole frame again.
    fresh = bootstrap.bootstrap(roots[1])
    assert fresh["controller_guidance_delivery"] == "INCLUDED"
    assert fresh["controller_guidance"] == body

    # A stale or malformed acknowledgement cannot suppress changed guidance.
    changed_resident = controller_instructions.resident
    monkeypatch.setattr(
        controller_instructions,
        "resident",
        lambda runner: changed_resident(runner) + "\nChanged instructions.\n",
    )
    changed = bootstrap.bootstrap(roots[1], controller_guidance_sha256=digest)
    assert changed["controller_guidance_delivery"] == "INCLUDED"
    assert changed["controller_guidance_delivery_reason"] == "GUIDANCE_CHANGED"
    assert changed["controller_guidance_sha256"] != digest
    invalid = bootstrap.bootstrap(roots[1], controller_guidance_sha256="not-a-digest")
    assert invalid["controller_guidance_delivery"] == "INCLUDED"
    assert invalid["controller_guidance_delivery_reason"] == "INVALID_DIGEST"
    assert invalid["controller_guidance"] == changed["controller_guidance"]
    assert calls == [(roots[0], None), (roots[1], None), (roots[1], None), (roots[1], None), (roots[1], None)]


def test_target_workdir_still_shows_entry_to_external_owner_after_start(evidence_task):
    root, _ = evidence_task
    entry = root / "AGENTS.md"
    request = _event(cwd=str(root.parent), tool_name="exec_command", tool_input={
        "workdir": str(root),
        "cmd": f"thaliris --root '{root}' --session-id 'evidence-controller-session' "
               f"task-start 'Repair' --authority-contract '{root / 'authority.json'}'",
    })

    def post_tool(event):
        return lifecycle.handle_hook(root.parent, "PostToolUse", event)

    context = json.loads(post_tool(request))["hookSpecificOutput"]["additionalContext"]
    assert json.dumps(str(entry), ensure_ascii=False) in context
    assert "scope and design" in context and "Thaliris shared boundaries" not in context
    for change in ({"cwd": str(root)}, {"session_id": "unrelated"}, {"agent_id": "child"},
                   {"readonly": True}, {"fenced": True}, {"tool_input": {"cmd": request["tool_input"]["cmd"]}}):
        assert "Target entry" not in post_tool({**request, **change})


def test_compound_start_denial_explains_standalone_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(lifecycle, "_controller_actor_assurance", lambda _payload: "UNKNOWN")
    runner = tmp_path / "thaliris-run.cmd"
    runner.touch()
    monkeypatch.setattr(lifecycle, "_trusted_installed_runner", lambda _: runner)
    contract = tmp_path / "authority.json"
    start = (f"& '{runner}' --root '{tmp_path}' --session-id 'native-thread' "
             f"task-start 'Repair' --authority-contract '{contract}'")

    def pre_tool(command):
        payload = {"tool_name": "exec_command", "cwd": str(tmp_path), "session_id": "native-thread",
                   "tool_input": {"cmd": command, "shell": "powershell"}}
        return lifecycle._pre_tool_output(payload, tmp_path, lifecycle.MANAGED_HOOK_ABI)

    denial = json.loads(pre_tool(f"Set-Content '{contract}' '{{}}'; {start}"))["hookSpecificOutput"]
    assert denial["permissionDecision"] == "deny"
    reason = denial["permissionDecisionReason"]
    assert "THALIRIS_CONTROLLER_ACTOR_UNKNOWN" in reason
    assert "separate tool call" in reason and "pinned runner alone" in reason
    assert "--session-id <current native thread ID>" in reason and "--authority-contract" in reason
    assert pre_tool(start) == ""
    assert "native thread ID" not in pre_tool("thaliris task-close")


def test_bootstrap_acknowledgement_still_reads_current_workspace_state(tmp_path, monkeypatch, capsys):
    from thaliris_codex import host_transition

    monkeypatch.setattr(host_transition, "pending", lambda *_args: False)
    monkeypatch.setattr(lifecycle, "_controller_actor_assurance", lambda _payload: "UNKNOWN")
    assert cli.main(["controller-instructions", "--resident"]) == 0
    complete = json.loads(capsys.readouterr().out)
    states = iter(("READY", "INVALID_STATE"))
    calls = []

    def inspect_workspace(root, attestation):
        calls.append((root, attestation))
        status = next(states)
        return {"ok": status == "READY", "status": status, "init_invoked": False}

    monkeypatch.setattr(bootstrap, "_bootstrap", inspect_workspace)
    first = bootstrap.bootstrap(tmp_path)
    second = bootstrap.bootstrap(tmp_path, controller_guidance_sha256=complete["controller_guidance_sha256"])
    assert first["controller_guidance_sha256"] == complete["controller_guidance_sha256"]
    assert first["status"] == "READY"
    assert second["status"] == "INVALID_STATE"
    assert second["controller_guidance_delivery"] == "OMITTED_ACKNOWLEDGED"
    assert "controller_guidance" not in second
    assert calls == [(tmp_path, None), (tmp_path, None)]


def test_truncated_guidance_has_no_complete_receipt_and_resident_retrieval_recovers_it(tmp_path, capsys):
    complete = bootstrap.controller_guidance()
    truncated = complete[: complete.rfind("<!-- THALIRIS CONTROLLER GUIDANCE END")]
    assert "<!-- THALIRIS CONTROLLER GUIDANCE BEGIN -->" in truncated
    assert "<!-- THALIRIS CONTROLLER GUIDANCE END" not in truncated

    assert cli.main(["controller-instructions", "--resident"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is True
    assert result["content"].endswith("-->\n")
    assert "<!-- THALIRIS CONTROLLER GUIDANCE END sha256=" in result["content"]
    assert result["controller_guidance_sha256"] in result["content"]
    assert result["controller_guidance_utf8_bytes"] > 0


def test_bootstrap_sha256_option_is_passed_through_cli(tmp_path, monkeypatch, capsys):
    from thaliris_codex import host_transition

    monkeypatch.setattr(host_transition, "pending", lambda *_args: False)
    monkeypatch.setattr(lifecycle, "_controller_actor_assurance", lambda _payload: "UNKNOWN")
    seen = []

    def fake_bootstrap(root, attestation, *, controller_guidance_sha256=None):
        seen.append((root, attestation, controller_guidance_sha256))
        return {
            "ok": True,
            "status": "READY",
            **bootstrap.controller_guidance_fields(controller_guidance_sha256),
            "controller_actor_assurance": "UNKNOWN",
            "ordinary_workspace_work_allowed": True,
            "managed_control_authority": "EXPLICIT_CONTROLLER_ASSERTION_REQUIRED",
        }

    monkeypatch.setattr(bootstrap, "bootstrap", fake_bootstrap)
    digest = "a" * 64
    assert cli.main([
        "--root", str(tmp_path), "codex-bootstrap", "--controller-guidance-sha256", digest,
    ]) == 0
    result = json.loads(capsys.readouterr().out)
    assert seen == [(tmp_path.resolve(), None, digest)]
    assert result["controller_guidance_delivery"] == "INCLUDED"
    assert result["status"] == "READY"
    assert list(result).index("status") < list(result).index("controller_guidance_delivery")
    assert list(result).index("controller_guidance_delivery") < list(result).index("controller_guidance")


def test_bootstrap_serialization_leaves_status_diagnostic_before_truncatable_guidance(tmp_path, monkeypatch, capsys):
    from thaliris_codex import host_transition

    monkeypatch.setattr(host_transition, "pending", lambda *_args: False)
    monkeypatch.setattr(lifecycle, "_controller_actor_assurance", lambda _payload: "UNKNOWN")

    def fake_bootstrap(_root, _attestation=None, *, controller_guidance_sha256=None):
        return {
            "ok": False,
            "status": "INVALID_STATE",
            "init_invoked": False,
            "recovery": {"status": "INVALID_STATE", "detail": "diagnostic retained"},
            **bootstrap.controller_guidance_fields(controller_guidance_sha256),
        }

    monkeypatch.setattr(bootstrap, "bootstrap", fake_bootstrap)
    exit_code = cli.main(["--root", str(tmp_path), "codex-bootstrap"])
    response = capsys.readouterr().out
    assert exit_code == 3
    body_start = response.index('"controller_guidance":"')
    diagnostic_prefix = response[:body_start]
    truncated = response[:body_start + 120]
    assert response.index('"status":"INVALID_STATE"') < body_start
    assert response.index('"recovery":{"status":"INVALID_STATE"') < body_start
    assert '"controller_guidance_delivery":"INCLUDED"' in diagnostic_prefix
    assert '"controller_guidance_sha256":"' in diagnostic_prefix
    assert '"controller_guidance":"' in truncated
    assert "THALIRIS CONTROLLER GUIDANCE END" not in truncated


def test_bootstrap_bounded_default_survives_head_tail_truncation_case(monkeypatch):
    original = controller_instructions.resident
    monkeypatch.setattr(controller_instructions, "resident", lambda runner: original(runner) * 4)
    full = bootstrap.controller_guidance()
    clipped = full[:4500] + full[-1200:]
    assert "<!-- THALIRIS CONTROLLER GUIDANCE END sha256=" in clipped
    assert clipped != full

    fields = bootstrap.controller_guidance_fields()
    assert fields["controller_guidance_delivery"] == "INCLUDED_INCOMPLETE"
    assert fields["controller_guidance_delivery_complete"] is False
    assert fields["controller_guidance_complete_acknowledgement"] is False
    assert "<!-- THALIRIS CONTROLLER GUIDANCE END" not in fields["controller_guidance"]
    assert fields["controller_guidance_next_command"].endswith(
        f"--expected-sha256 {fields['controller_guidance_sha256']}"
    )
    assert fields["controller_guidance_end_offset"] == len(fields["controller_guidance"])
    assert fields["controller_guidance_next_offset"] == fields["controller_guidance_end_offset"]
    ready = bootstrap.ordered_response({"ok": True, "status": "READY", **fields})
    assert len(json.dumps(ready, ensure_ascii=False, separators=(",", ":")).encode()) <= 4500


@pytest.mark.parametrize("copies", [1, 4])
def test_bootstrap_cli_chunk_chain_roundtrips_exact_render(tmp_path, monkeypatch, capsys, copies):
    original = controller_instructions.resident
    monkeypatch.setattr(controller_instructions, "resident", lambda runner: original(runner) * copies)
    from thaliris_codex import host_transition

    monkeypatch.setattr(host_transition, "pending", lambda *_args: False)
    monkeypatch.setattr(lifecycle, "_controller_actor_assurance", lambda _payload: "UNKNOWN")
    monkeypatch.setattr(
        bootstrap, "_bootstrap",
        lambda _root, _attestation: {"ok": True, "status": "READY", "init_invoked": False},
    )

    assert cli.main(["--root", str(tmp_path), "codex-bootstrap"]) == 0
    output = capsys.readouterr().out
    assert len(output.encode()) <= 4500
    first = json.loads(output)
    assert first["controller_guidance_delivery"] == ("INCLUDED" if copies == 1 else "INCLUDED_INCOMPLETE")
    assert first["controller_guidance_delivery_complete"] is (copies == 1)
    assert first["controller_guidance_complete_acknowledgement"] is False
    assert first["controller_guidance_offset"] == 0
    digest = first["controller_guidance_sha256"]
    expected_body_bytes = first["controller_guidance_utf8_bytes"]
    expected_delivery_sha = first["controller_guidance_delivery_sha256"]
    expected_delivery_bytes = first["controller_guidance_delivery_utf8_bytes"]
    expected_code_points = first["controller_guidance_delivery_code_points"]
    rows = [first]
    chunks = [first["controller_guidance"]]
    prior_end = len(chunks[0])
    assert first["controller_guidance_end_offset"] == prior_end
    command = first["controller_guidance_next_command"]
    runner = bootstrap._controller_guidance_runner()
    assert first["controller_guidance_next_offset"] == (None if copies == 1 else prior_end)

    while command is not None:
        assert command == (
            f"{runner} controller-instructions --resident --offset {prior_end} --expected-sha256 {digest}"
        )
        assert cli.main(command.removeprefix(f"{runner} ").split()) == 0
        output = capsys.readouterr().out
        assert len(output.encode()) <= 4500
        row = json.loads(output)
        assert row["offset"] == prior_end
        assert row["controller_guidance_sha256"] == digest
        assert row["controller_guidance_utf8_bytes"] == expected_body_bytes
        assert row["delivery_sha256"] == expected_delivery_sha
        assert row["delivery_utf8_bytes"] == expected_delivery_bytes
        assert row["delivery_code_points"] == expected_code_points
        assert row["complete_acknowledgement"] is False
        assert row["end_offset"] - row["offset"] == len(row["content"])
        rows.append(row)
        chunks.append(row["content"])
        prior_end = row["end_offset"]
        command = row["next_command"]
        assert row["next_offset"] == (None if command is None else prior_end)

    assert (len(chunks) == 1) is (copies == 1)
    rebuilt = "".join(chunks)
    assert controller_instructions.verify_resident_chunks(rows) == rebuilt
    assert cli.main(["controller-instructions", "--resident"]) == 0
    full = json.loads(capsys.readouterr().out)
    assert rebuilt == full["content"] == controller_instructions.delivered_resident(runner)
    assert hashlib.sha256(rebuilt.encode("utf-8")).hexdigest() == expected_delivery_sha
    assert len(rebuilt.encode("utf-8")) == expected_delivery_bytes
    assert len(rebuilt) == expected_code_points
    begin = "<!-- THALIRIS CONTROLLER GUIDANCE BEGIN -->\n"
    end = f"\n<!-- THALIRIS CONTROLLER GUIDANCE END sha256={digest} utf8_bytes={expected_body_bytes} -->\n"
    assert rebuilt.startswith(begin) and rebuilt.endswith(end)
    body = rebuilt.removeprefix(begin).removesuffix(end).encode()
    assert hashlib.sha256(body).hexdigest() == digest
    assert len(body) == expected_body_bytes
    for name in controller_instructions.RESIDENT_SECTIONS:
        if name != "startup":
            assert controller_instructions.render(runner, section=name).strip() in rebuilt


def test_cli_bootstrap_receipt_alias_is_passed_to_task_start(tmp_path: Path, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(cli.codex_adapter, "task_start", lambda *args: seen.append(args) or {"ok": True})
    assert cli.main(["--root", str(tmp_path), "task-start", "goal", "--bootstrap-receipt", "a" * 64]) == 0
    assert seen[0][-1] == "a" * 64
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_current_hook_attests_receipt_alias_and_allows_active_bootstrap(tmp_path: Path):
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    codex_adapter.init(tmp_path)
    digest = codex_adapter._controller_bridge()["controller_bridge_sha256"]
    payload = {
        "session_id": "controller-session", "turn_id": "start-turn", "tool_name": "Bash",
        "tool_input": {"command": f"thaliris task-start goal --bootstrap-receipt {digest}"},
    }
    response = json.loads(lifecycle.handle_hook(tmp_path, "PreToolUse", payload, lifecycle.MANAGED_HOOK_ABI))
    assert response["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert "--hook-attestation" in response["hookSpecificOutput"]["updatedInput"]["command"]
    core.task_start(tmp_path, "unfinished", None, None)
    active = {"session_id": "controller-session", "turn_id": "active-turn", "tool_name": "Bash", "tool_input": {"command": "thaliris --root . codex-bootstrap"}}
    rewritten = json.loads(lifecycle.handle_hook(tmp_path, "PreToolUse", active, lifecycle.MANAGED_HOOK_ABI))
    assert rewritten["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert "--hook-attestation" in rewritten["hookSpecificOutput"]["updatedInput"]["command"]


def test_active_bootstrap_proves_owner_or_foreign_session_once(tmp_path: Path, monkeypatch):
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    codex_adapter.init(tmp_path)
    started = core.task_start(tmp_path, "unfinished", None, None)
    lifecycle.record_task_start_owner(tmp_path, started["task_id"], hashlib.sha256(b"owner-session").hexdigest())
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["installed"])
    monkeypatch.setattr(bootstrap, "_invoke", lambda *args: (_ for _ in ()).throw(AssertionError("ACTIVE must not probe or init")))

    for session, expected in (("owner-session", "CURRENT_CONTINUATION"), ("foreign-session", "FOREIGN_RECOVERY_DECISION")):
        payload = {"session_id": session, "turn_id": "turn", "tool_name": "Bash", "tool_input": {"command": "thaliris --root . codex-bootstrap"}}
        rewritten = json.loads(lifecycle.handle_hook(tmp_path, "PreToolUse", payload, lifecycle.MANAGED_HOOK_ABI))
        token = rewritten["hookSpecificOutput"]["updatedInput"]["command"].split("--hook-attestation ", 1)[1]
        result = bootstrap.bootstrap(tmp_path, token)
        assert result["status"] == expected
        assert result["recovery"]["current_session_owner_match"] == ("YES" if session == "owner-session" else "NO")
        assert token not in json.dumps(result)
        with pytest.raises(ValueError, match="MANAGED_CURRENT_SESSION_NOT_ATTESTED"):
            bootstrap.bootstrap(tmp_path, token)


def test_active_owner_admission_and_unknown_owner_are_fail_closed(tmp_path: Path, managed_role_profile_home: Path):
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    codex_adapter.init(tmp_path)
    started = core.task_start(tmp_path, "unfinished", None, None)
    call = lambda session, tool, data: {"session_id": session, "turn_id": "turn", "tool_name": tool, "tool_input": data}
    spawn = {"fork_turns": "none", "agent_type": "thaliris-implementer", "message": "selected handoff",
             "model": "gpt-6-luna", "reasoning_effort": "max"}
    assert "THALIRIS_ACTIVE_OWNER_REQUIRED" in lifecycle.handle_hook(tmp_path, "PreToolUse", call("owner", "spawn_agent", spawn))
    assert lifecycle.handle_hook(tmp_path, "PreToolUse", call("owner", "Bash", {"command": "thaliris task-status"})) == ""

    lifecycle.record_task_start_owner(tmp_path, started["task_id"], hashlib.sha256(b"owner").hexdigest())
    assert "THALIRIS_ACTIVE_OWNER_REQUIRED" in lifecycle.handle_hook(tmp_path, "PreToolUse", call("foreign", "spawn_agent", spawn))
    assert "THALIRIS_ACTIVE_OWNER_REQUIRED" in lifecycle.handle_hook(tmp_path, "PreToolUse", call("foreign", "Bash", {"command": "thaliris task-update --role controller --base-revision 1 --input x"}))
    assert lifecycle.handle_hook(tmp_path, "PreToolUse", call("owner", "spawn_agent", spawn)) == ""
