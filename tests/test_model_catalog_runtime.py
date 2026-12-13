"""Opt-in integration coverage for the installed Codex app-server runtime."""
from __future__ import annotations

import json
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "verify_model_catalog_runtime.py"


@pytest.fixture
def runtime_module():
    spec = importlib.util.spec_from_file_location("thaliris_runtime_verification", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_isolated_native_environment_retains_windows_systemroot_without_credentials(runtime_module, monkeypatch, tmp_path):
    monkeypatch.setattr(os, "environ", {"SYSTEMROOT": r"C:\Windows", "WINDIR": r"C:\Windows", "PATH": "test-path", "OPENAI_API_KEY": "must-not-inherit", "HTTPS_PROXY": "must-not-inherit"})
    env = runtime_module._isolated_env(tmp_path / "home", tmp_path)
    assert env["SYSTEMROOT"] == r"C:\Windows"
    assert "OPENAI_API_KEY" not in env
    assert "HTTPS_PROXY" not in env


def test_parent_spawn_arguments_do_not_establish_child_request_capture(runtime_module):
    mock = runtime_module.ResponsesMock()
    try:
        mock.requests.append(runtime_module.CapturedRequest(
            {"input": [{"type": "function_call", "call_id": runtime_module.ROOT_IMPLEMENTER_CALL, "arguments": runtime_module.IMPLEMENTER_PROMPT}]},
            "/v1/responses", "parent", False,
        ))
        with pytest.raises(runtime_module.VerificationError, match="timed out waiting"):
            mock.wait_for_markers((runtime_module.IMPLEMENTER_PROMPT,), timeout=0)
        mock.requests.append(runtime_module.CapturedRequest(
            {"input": [{"type": "agent_message", "text": runtime_module.IMPLEMENTER_PROMPT}]},
            "/v1/responses", "child", False,
        ))
        assert len(mock.wait_for_markers((runtime_module.IMPLEMENTER_PROMPT,), timeout=0)) == 2
    finally:
        mock.close()


@pytest.mark.parametrize("wrapper,form", [
    ("", "base_instructions"),
    ("model_switch", "model_switch"),
    ("model_instructions", "model_instructions"),
])
def test_catalog_probe_accepts_real_developer_template_delivery(runtime_module, wrapper, form):
    template = "\n".join(f"Distinct selected catalog instruction {index}: preserve its exact bytes." for index in range(4))
    delivered = f"<{wrapper}>\n{template}\n</{wrapper}>" if wrapper else template
    assert runtime_module._catalog_instruction_text(["Unrelated role instructions", delivered], template) == (delivered, 4, form)


def test_catalog_probe_refuses_missing_or_incomplete_developer_template(runtime_module):
    template = "\n".join(f"Distinct selected catalog instruction {index}: preserve its exact bytes." for index in range(4))
    for developers in ([], ["Unrelated role instructions"], [template.splitlines()[0]]):
        with pytest.raises(runtime_module.VerificationError, match="did not carry"):
            runtime_module._catalog_instruction_text(developers, template)


@pytest.mark.parametrize("has_base", [False, True])
def test_base_probe_preserves_original_and_labels_template_only_fixture(runtime_module, has_base):
    config = runtime_module.model_catalog_config
    policy = "\n".join((config._MULTILINE_PREVIOUS, config.TARGET, config._NEXT))
    model = {"slug": "gpt-6.2-astra", "model_messages": {"instructions_template": "template\n" + policy}}
    if has_base:
        model["base_instructions"] = "base\n" + policy
    catalog = {"models": [model, {"slug": "gpt-6.3-astra",
                                  "model_messages": {"instructions_template": "unchanged"}}]}
    before = json.dumps(catalog)
    fixture, slug, origin = runtime_module._base_probe_catalog(catalog, "marker")
    assert json.dumps(catalog) == before
    assert slug == "gpt-6.2-astra"
    assert origin == ("base_instructions" if has_base else "synthetic_from_instructions_template")
    assert fixture["models"][1] == catalog["models"][1]
    assert fixture["models"][0]["model_messages"] is None
    assert fixture["models"][0]["base_instructions"] == ("base\n" if has_base else "template\n") + policy + "\nmarker"
    patched, result = config.patch_catalog(json.dumps(fixture).encode(), source="online")
    assert result["patched_base_instructions"] == 1
    assert config.TARGET not in json.loads(patched)["models"][0]["base_instructions"]


def test_base_probe_rejects_missing_instructions(runtime_module):
    with pytest.raises(runtime_module.VerificationError, match="base instructions or a template"):
        runtime_module._base_probe_catalog({"models": [{"slug": "gpt-6.2-astra"}]}, "marker")


def test_installed_codex_emits_patched_catalog_and_role_instructions_to_mock_responses(runtime_module):
    if os.environ.get("THALIRIS_RUN_CODEX_RUNTIME_TESTS") != "1":
        pytest.skip("installed runtime acceptance is opt-in; set THALIRIS_RUN_CODEX_RUNTIME_TESTS=1; unexecuted runtime remains UNKNOWN")
    executable = os.environ.get("THALIRIS_CODEX_EXECUTABLE") or shutil.which("codex")
    if executable is None:
        pytest.fail("requested runtime acceptance is UNKNOWN: installed Codex CLI is unavailable")
    version = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=15, check=False)
    cache_version = runtime_module.model_catalog_config.cache_client_version(version.stdout.strip())
    if version.returncode != 0 or cache_version is None:
        pytest.fail(
            "requested runtime acceptance is UNKNOWN: CLI version could not be parsed: "
            f"{version.stdout.strip()!r}"
        )

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    if result.returncode == 2:
        evidence = json.loads(result.stdout)
        if evidence.get("status") == "UNKNOWN":
            pytest.fail(
                "installed runtime request acceptance remains UNKNOWN; a missing native request is not a pass: "
                + evidence.get("reason", "no diagnostic reason was returned")
            )
    assert result.returncode == 0, result.stderr or result.stdout
    evidence = json.loads(result.stdout)
    assert evidence["status"] == "PASS"
    assert evidence["external_model_requests"] == 0
    assert evidence["catalog_patched_templates"] > 0
    assert evidence["model_catalog_json_loaded"] is True
    assert evidence["captured_roles"]["Controller"]["model_switch_template_lines"] >= 3
    for role in ("Implementer", "Reviewer"):
        captured = evidence["captured_roles"][role]
        assert (captured["model"], captured["effort"]) == runtime_module.roles.ROLE_MODEL_ROUTING_DEFAULTS[role.lower()]
    names = {filename[:-5] for filename in runtime_module.roles.agent_profiles()} | {"default", "explorer", "worker"}
    assert set(evidence["profile_matrix"]) == set(evidence["baseline_profile_matrix"]) == names
    for name in names:
        baseline = evidence["baseline_profile_matrix"][name]
        assert (sum(baseline["wait_policy_counts"].values()) == 0) == (baseline["model"] == "gpt-6.3-astra")
        assert sum(evidence["profile_matrix"][name]["wait_policy_counts"].values()) == 0
    assert sum(evidence["baseline_base_routes"]["fallback"]["wait_policy_counts"].values()) > 0
    assert sum(evidence["base_routes"]["fallback"]["wait_policy_counts"].values()) == 0
    assert evidence["captured_roles"]["nested Investigator Scanner"]["fresh"] is True
    assert evidence["fork_resume"]["preserved_parent_instructions"] is True
    assert evidence["native_catalog_parity"] is True
    assert evidence["native_delivery_limitations"]["explicit_fork_override"] in {"PASS", "NATIVE_LIMITATION"}
    assert evidence["native_delivery_limitations"]["cold_resume_updated_role_profile"] in {"PASS", "NATIVE_LIMITATION"}
    assert evidence["captured_roles"]["Controller"]["project_agents"] is True
    assert evidence["fork_resume"]["direct_child_resume_override_ignored"] is True
    assert evidence["fork_resume"]["cold_parent_resume_reentered_child"] is True
    assert evidence["fork_resume"]["direct_child_input_rejected"] is True
    assert {item["phase"] for item in evidence["request_evidence"]} == {item["phase"] for item in evidence["baseline_request_evidence"]}


@pytest.mark.parametrize("change", [None, "cache", "receipt", "managed"])
def test_offline_baseline_requires_both_exact_digests(tmp_path, runtime_module, monkeypatch, change):
    from tests.model_catalog_fixtures import observed_catalog

    catalog = runtime_module.model_catalog_config
    version = "codex-cli 0.162.2"
    document = json.loads(observed_catalog())
    for row in document["models"]:
        row["base_instructions"] = row["model_messages"]["instructions_template"]
    raw = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    managed, _ = catalog.patch_catalog(raw, cli_version=version, source="online")
    assert managed is not None
    record = {"source": {"upstream_sha256": catalog.digest(raw)}}
    if change == "cache":
        document["models"][0]["model_messages"]["instructions_template"] += "changed"
    elif change == "receipt":
        record["source"]["upstream_sha256"] = "0" * 64
    elif change == "managed":
        managed += b" "
    (tmp_path / "models_cache.json").write_bytes(json.dumps(document).encode())
    monkeypatch.setattr(runtime_module, "_managed_catalog", lambda *_: (managed, record))
    if change is None:
        assert runtime_module._offline_baseline(tmp_path, version) == raw
    else:
        with pytest.raises(runtime_module.RuntimeUnknownError, match="online-export"):
            runtime_module._offline_baseline(tmp_path, version)
