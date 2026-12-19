from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_thaliris_home(tmp_path, monkeypatch):
    """Never let a test read or write the real ~/.thaliris."""
    from thaliris_codex import work_prompts
    monkeypatch.setattr(work_prompts, "_home", lambda: tmp_path.parent / (tmp_path.name + "-personal"))
    monkeypatch.setenv("THALIRIS_HOME", str(tmp_path / "thaliris-home-default"))


@pytest.fixture(autouse=True)
def isolated_repository_navigation(tmp_path, monkeypatch):
    from thaliris_codex import repository_association, maintenance_capability, config_capability
    monkeypatch.setattr(repository_association, "directory", lambda: tmp_path.parent / (tmp_path.name + "-navigation"))
    monkeypatch.setattr(maintenance_capability, "directory", lambda: tmp_path.parent / (tmp_path.name + "-maintenance"))
    # A probe result cached for a real Host binary must never leak in or out.
    monkeypatch.setattr(config_capability, "cache_directory", lambda: tmp_path.parent / (tmp_path.name + "-host-capability"))


@pytest.fixture
def simulated_codex_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Synthetic handoffs have no installed CLI. Keep real Host probes separate."""
    monkeypatch.setenv("THALIRIS_CODEX_EXECUTABLE", str(tmp_path / "absent-cli" / "codex.exe"))


@pytest.fixture
def managed_role_profile_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give hook tests a private, known Host role catalog.

    Managed dispatch now refuses an unknown target profile before reservation.
    This fixture models the native canonical definitions in a fresh Codex home;
    it leaves any profile bytes a test has already supplied untouched.
    """
    from thaliris_codex import codex_adapter, roles

    home = tmp_path / "isolated-codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    agents = home / "agents"
    for name, (model, effort, role) in roles.agent_profiles().items():
        profile = agents / name
        if not profile.exists():
            profile.parent.mkdir(parents=True, exist_ok=True)
            profile.write_bytes(codex_adapter._agent_profile(name[:-5], role, model, effort))
    return home


@pytest.fixture
def pinned_test_thaliris(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Supply a fake exact executable identity for Host installer unit tests."""
    from thaliris_codex import codex_adapter, codex_app_server, lifecycle, mode_hint_config, wait_guidance_config, model_catalog_config
    from tests.model_catalog_fixtures import observed_catalog, SUPPORTED_CLI_VERSION

    def supported_catalog_export(_home, *, source="online", **_kwargs):
        return observed_catalog(source), {"kind": source, "cli_version": SUPPORTED_CLI_VERSION}

    monkeypatch.setattr(model_catalog_config, "export_upstream", supported_catalog_export)
    # No production CLI capability probe in tests using this fake runtime.
    # Model the source-verified CLI; unknown-version tests override this fact.
    monkeypatch.setattr(mode_hint_config, "capability", lambda: "SUPPORTED")
    # This fixture does not model the Codex CLI's separate 0.162 config field;
    # compatibility tests opt in explicitly instead of probing the developer host.
    monkeypatch.setattr(wait_guidance_config, "capability", lambda: "UNKNOWN")
    # Installer unit tests must not read whichever Codex binary is on PATH.
    monkeypatch.setattr(codex_adapter, "host_hook_shape", lambda *_args, **_kwargs: {
        "status": "UNKNOWN", "reason": "test runtime models no Host binary", "runtime_refusal": "NEVER"})

    venv = tmp_path / "test-runtime"
    executable = venv / "Scripts" / "test-host-executable.exe"
    executable.parent.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = test\ninclude-system-site-packages = false\n", encoding="utf-8")
    package = venv / "Lib" / "site-packages" / "thaliris_codex"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "cli.py").write_text("def main(): pass\n", encoding="utf-8")
    (package / "lifecycle.py").write_text("HOOK_ABI = 10\n", encoding="utf-8")
    commit = "1" * 40
    dist_info = venv / "Lib" / "site-packages" / "thaliris_codex-0.4.3.dist-info"
    dist_info.mkdir()
    (dist_info / "direct_url.json").write_text(json.dumps({
        "url": "https://example.test/approved-adapter",
        "vcs_info": {"vcs": "git", "commit_id": commit},
    }), encoding="utf-8")
    executable.write_bytes(b"test-only direct Thaliris executable identity")
    digest = hashlib.sha256(executable.read_bytes()).hexdigest()
    monkeypatch.setattr(
        codex_adapter,
        "_host_install_executable",
        lambda _home, _path, _sha: (executable, digest, None),
    )

    trusted_homes: set[Path] = set()

    def trust_host_hooks(home: Path, _exe: Path, _sha: str, _runtime_sha: str):
        resolved_home = home.resolve()
        changed = resolved_home not in trusted_homes
        trusted_homes.add(resolved_home)
        expected = len(lifecycle.HOOK_EVENTS)
        return {
            "status": "TRUSTED",
            "trusted_count": expected,
            "enabled_count": expected,
            "expected_count": expected,
            "changed": changed,
            "config_path": str(home / "config.toml") if changed else None,
            "keys": [f"host-key:{event}" for event in lifecycle.HOOK_EVENTS],
        }

    monkeypatch.setattr(codex_adapter, "_install_host_hook_trust", trust_host_hooks)
    monkeypatch.setattr(
        codex_app_server,
        "owned_hook_keys_from_host",
        lambda _home, commands: [
            f"host-key:{event}:{index}"
            for event, handlers in commands.items()
            for index, _command in enumerate(sorted(handlers))
        ],
    )
    monkeypatch.setattr(codex_app_server, "remove_owned_hook_trust", lambda _home, keys: len(keys))
    from thaliris_codex import host_maintenance, runtime_identity, host_preflight
    # These files deliberately are not native console launchers. Real pip,
    # final-path and relocation evidence lives in test_runtime_setup.py.
    assert_runtime_location = runtime_identity._assert_location

    def assert_location(launcher: Path, *, required: bool = False) -> str | None:
        # Installer tests also copy the synthetic launcher to model upgrades.
        if launcher.name == executable.name:
            required = False
        return assert_runtime_location(launcher, required=required)

    monkeypatch.setattr(runtime_identity, "_assert_launcher_binding", lambda _exe: None)
    monkeypatch.setattr(runtime_identity, "_assert_location", assert_location)
    monkeypatch.setattr(runtime_identity, "console_smoke", lambda _exe, _contents: {"ok": True})
    monkeypatch.setattr(host_preflight, "verify_runtime", lambda _exe, _contents: None)
    selection = {
        "executable": str(executable),
        "runtime_sha256": host_maintenance.digest(runtime_identity.manifest_bytes(executable)),
        "source_pin": "git+https://example.test/approved-adapter@" + commit,
    }
    (tmp_path / ".test-host-runtime-selection.json").write_text(
        json.dumps(selection, sort_keys=True), encoding="utf-8"
    )
    return executable, digest
