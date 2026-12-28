from tests.host_maintenance_test_support import authorized_host_install, authorized_host_uninstall, legacy_file_hashes
"""Execution policy changes native bindings, never semantic authority."""
import hashlib
import json
import subprocess
import tomllib
from pathlib import Path

import pytest

from thaliris import core
from thaliris_codex import codex_adapter, lifecycle, roles, task_authority


def install_profiles(home, constraint):
    agents = home / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    for name, (model, effort, role) in roles.agent_profiles(constraint).items():
        (agents / name).write_bytes(codex_adapter._agent_profile(name[:-5], role, model, effort))


@pytest.fixture
def constrained(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    home = tmp_path / "host"
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(task_authority, "directory", lambda: tmp_path / "authority")
    install_profiles(home, "luna-only")
    codex_adapter.init(root)
    started = core.task_start(root, "constraint test", None, None)
    intent = dict(human_instruction="Use Luna for every worker", boundary="marker", invariants="Same roles",
                  acceptance="All roles available", execution_mode="delegated", execution_constraint="luna-only")
    task_authority.establish(root, core._load_state(root), intent, hashlib.sha256(b"root").hexdigest())
    lifecycle.record_task_start_owner(root, started["task_id"], hashlib.sha256(b"root").hexdigest())
    return root, home


def spawn(role, **extra):
    return dict(session_id="root", turn_id="root-turn", tool_name="spawn_agent", tool_input=dict(
        agent_type=roles.get_codex_binding(role).native_profile, fork_turns="none", message="Selected marker task", **extra))


def child_event(role, *, model="gpt-6-luna", agent_id="child", turn_id="child-turn"):
    event = dict(session_id="root", turn_id=turn_id, agent_id=agent_id,
                 agent_type=roles.get_codex_binding(role).native_profile)
    if model is not None:
        event["model"] = model
    return event


def test_all_semantic_roles_share_constrained_execution_only():
    defaults = roles.agent_profiles()
    constrained = roles.agent_profiles("luna-only")
    assert constrained.keys() == defaults.keys()
    for binding in roles.iter_codex_bindings():
        name = binding.profile_filename
        assert constrained[name] == ("gpt-6-luna", "xhigh", binding.role_id)
        default = codex_adapter._agent_profile(name[:-5], binding.role_id, *defaults[name][:2])
        value = codex_adapter._agent_profile(name[:-5], binding.role_id, *constrained[name][:2])
        parsed = tomllib.loads(value.decode())
        ordinary = tomllib.loads(default.decode())["developer_instructions"].splitlines()
        frozen = parsed["developer_instructions"].splitlines()
        if binding.role_id in {"focused-implementer", "reviewer"}:
            # Technical duties and mechanical contracts survive the conditional creative brief.
            assert all(line[2:] in " ".join(ordinary) for line in frozen if line.startswith("- ")
                       and not line.startswith("- Technical work and evidence only."))
            assert "Technical work and evidence only" in " ".join(frozen)
            ordinary = ordinary[ordinary.index("### Hard Boundaries"):]
            frozen = frozen[frozen.index("### Hard Boundaries"):]
            ordinary = [line for line in ordinary if not line.startswith("- For creative assignments")]
        assert ordinary == frozen
        assert roles.resolve_native_profile(parsed["name"]).id == binding.role_id
        assert codex_adapter._agent_profile_state(value, name, "luna-only") == "current"
        assert codex_adapter._agent_profile_state(value + b"\n# user change", name, "luna-only") == "user"
    for role in ("focused-implementer", "reviewer", "reasoning-specialist"):
        assert defaults[roles.get_codex_binding(role).profile_filename][:2] == (None, None)
    assert roles.get_codex_binding("controller").model is None
    assert not roles.repo_write_allowed("reviewer")
    assert not roles.repo_write_allowed("verifier")


@pytest.mark.parametrize("role", [binding.role_id for binding in roles.iter_codex_bindings()])
def test_same_semantic_role_identity_is_admitted(constrained, role):
    root, _ = constrained
    if role in roles.EXTERNAL_RELAYS:
        assert "XHOST_SELECTION_REQUIRED" in lifecycle._reserve_managed_spawn(root, spawn(role))
        return
    assert lifecycle._reserve_managed_spawn(root, spawn(role)) == ""
    state = core._load_state(root)
    ledger = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, state["task_id"]), state["task_id"])
    assert ledger["pending_authorized_spawn"]["role"] == role
    assert ledger["pending_authorized_spawn"]["expected_agent_type"] == roles.get_codex_binding(role).native_profile


def test_luna_constraint_keeps_frozen_profile_binding_without_pretool_rewrite(constrained):
    root, _ = constrained
    request = spawn("focused-implementer")
    original = json.loads(json.dumps(request))
    assert lifecycle.handle_hook(root, "PreToolUse", request) == ""
    assert request == original
    state = core._load_state(root)
    ledger = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, state["task_id"]), state["task_id"])
    assert ledger["pending_authorized_spawn"]["role"] == "focused-implementer"


def test_luna_constraint_rejects_overrides_and_astra(constrained):
    root, _ = constrained
    for model in ("gpt-6.1-sol", "gpt-6-astra", "gpt-6-luna"):
        assert "EXECUTION_CONSTRAINT" in lifecycle._reserve_managed_spawn(root, spawn("focused-implementer", model=model))
    request = spawn("focused-implementer")
    request["tool_input"]["agent_type"] = "thaliris-focused-implementer-astra-medium"
    assert "EXECUTION_CONSTRAINT" in lifecycle._reserve_managed_spawn(root, request)


@pytest.mark.parametrize("agent_type", ["worker", "explorer", None])
def test_human_frozen_luna_constraint_denies_unobservable_native_binding(constrained, agent_type):
    root, _ = constrained
    task = core._load_state(root)
    path = lifecycle._lifecycle_path(root, task["task_id"])
    before = path.read_bytes()
    request = spawn("focused-implementer")
    if agent_type is None:
        request["tool_input"].pop("agent_type")
    else:
        request["tool_input"]["agent_type"] = agent_type
    assert "EXECUTION_CONSTRAINT" in lifecycle.handle_hook(root, "PreToolUse", request)
    assert path.read_bytes() == before


def test_external_anchor_freezes_execution_profiles(constrained):
    root, home = constrained
    anchor = task_authority.check(root)
    assert anchor["execution_profiles"]["home"] == str(home)
    # Default profiles leave the frozen luna-only policy (Sol/inherited models):
    # the semantic check, not a byte comparison, refuses them.
    install_profiles(home, None)
    with pytest.raises(task_authority.ExecutionConstraintUnsatisfied, match="CONSTRAINT_MISMATCH"):
        task_authority.check(root)


def test_installation_requires_explicit_matching_task_constraint(constrained):
    root, _ = constrained
    with pytest.raises(ValueError, match="CONSTRAINT_MISMATCH"):
        codex_adapter.execution_profile_snapshot(root, None)


def test_native_role_config_shadow_is_not_trusted(constrained):
    root, home = constrained
    (home / "config.toml").write_text('[agents.thaliris-reviewer]\nconfig_file="custom.toml"\n')
    with pytest.raises(ValueError, match="CONFIG_SHADOW"):
        task_authority.check(root)


def test_partial_luna_install_is_not_admitted_as_legacy_default(tmp_path, monkeypatch):
    home = tmp_path / "host"
    monkeypatch.setenv("CODEX_HOME", str(home))
    install_profiles(home, "luna-only")
    reviewer = home / "agents" / "thaliris-reviewer.toml"
    model, effort, role = roles.agent_profiles()[reviewer.name]
    reviewer.write_bytes(codex_adapter._agent_profile(reviewer.stem, role, model, effort))
    with pytest.raises(ValueError, match="EXECUTION_PROFILE_CONSTRAINT_MISMATCH"):
        codex_adapter._installed_execution_constraint()


def test_task_start_rejects_default_intent_on_partial_luna_install(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    home = tmp_path / "host"
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(task_authority, "directory", lambda: tmp_path / "authority")
    install_profiles(home, "luna-only")
    reviewer = home / "agents" / "thaliris-reviewer.toml"
    model, effort, role = roles.agent_profiles()[reviewer.name]
    reviewer.write_bytes(codex_adapter._agent_profile(reviewer.stem, role, model, effort))
    codex_adapter.init(root)
    contract = tmp_path / "default-contract.json"
    contract.write_text(json.dumps(dict(
        human_instruction="Use the default role policy", boundary="test repository",
        invariants="Preserve current routing", acceptance="Admit only a coherent installation",
        execution_mode="delegated",
    )), encoding="utf-8")
    monkeypatch.setattr(lifecycle, "consume_task_start_attestation", lambda *_args: None)
    with pytest.raises(ValueError, match="EXECUTION_PROFILE_CONSTRAINT_MISMATCH"):
        codex_adapter.task_start(root, "goal", None, None, authority_contract=str(contract))
    assert not (root / ".context" / "state.json").exists()


def test_pure_default_install_remains_legacy_compatible(tmp_path, monkeypatch):
    home = tmp_path / "host"
    monkeypatch.setenv("CODEX_HOME", str(home))
    install_profiles(home, None)
    assert codex_adapter._installed_execution_constraint() is None


def test_child_cannot_replace_execution_policy(constrained):
    root, _ = constrained
    request = spawn("focused-implementer")
    assert lifecycle.handle_hook(root, "PreToolUse", request) == ""
    child = child_event("focused-implementer")
    lifecycle.handle_hook(root, "PostToolUse", {**request,
        "tool_response": {"agent_id": child["agent_id"], "nickname": None}})
    assert lifecycle._record_subagent_start(root, child)
    result = lifecycle.handle_hook(root, "PreToolUse", dict(child, tool_name="Bash", tool_input=dict(
        command='thaliris task-start other --authority-contract replacement.json')))
    assert "CONTROL_STATE_MUTATION" in result
    assert task_authority.check(root)["contract"]["execution_constraint"] == "luna-only"


def test_nested_scanner_inherits_policy_and_exact_parent(constrained):
    root, _ = constrained
    assert lifecycle.handle_hook(root, "PreToolUse", spawn("focused-implementer")) == ""
    parent = child_event("focused-implementer", agent_id="parent", turn_id="parent-turn")
    lifecycle.handle_hook(root, "PostToolUse", {**spawn("focused-implementer"),
        "tool_response": {"agent_id": parent["agent_id"], "nickname": None}})
    assert lifecycle._record_subagent_start(root, parent)
    request = dict(spawn("investigator"), **parent)
    assert lifecycle.handle_hook(root, "PreToolUse", request) == ""
    scanner = child_event("investigator", agent_id="scanner", turn_id="scanner-turn")
    lifecycle.handle_hook(root, "PostToolUse", {**request,
        "tool_response": {"agent_id": scanner["agent_id"], "nickname": None}})
    assert lifecycle._record_subagent_start(root, scanner)
    task = core._load_state(root)
    ledger = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task["task_id"]), task["task_id"])
    assert ledger["children"][1]["role"] == "investigator"
    assert ledger["children"][1]["depth"] == 2
    assert ledger["children"][1]["parent_agent_id_hash"] == ledger["children"][0]["agent_id_hash"]
    assert task_authority.check(root)["contract"]["execution_constraint"] == "luna-only"
    assert "DELEGATION" in lifecycle.handle_hook(root, "PreToolUse", dict(spawn("reviewer"), **scanner))


@pytest.mark.parametrize(("model", "status"), [("gpt-6.1-sol", "MISMATCH"), (None, "MISSING")])
def test_constrained_child_model_mismatch_or_missing_leaves_handoff_unbound(constrained, model, status):
    root, _ = constrained
    assert lifecycle.handle_hook(root, "PreToolUse", spawn("focused-implementer")) == ""
    child = child_event("focused-implementer", model=model)
    assert lifecycle.handle_hook(root, "SubagentStart", child) == ""
    task = core._load_state(root)
    ledger = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task["task_id"]), task["task_id"])
    assert ledger["children"][-1]["execution_constraint_model_status"] == status
    assert ledger["children"][-1]["handoff_bound"] is False
    assert ledger["pending_authorized_spawn"] is not None
    result = lifecycle.handle_hook(root, "PreToolUse", dict(child, tool_name="Bash", tool_input={"command": "Get-Content README.md"}))
    assert result == ""  # Diagnostic reads grant no managed role binding.
    result = lifecycle.handle_hook(root, "PreToolUse", dict(child, tool_name="Bash", tool_input={"command": "Set-Content marker.txt value"}))
    assert "BOUND_ROLE_SESSION_REQUIRED" in result


@pytest.mark.parametrize("config_change", ["added", "removed"])
def test_constrained_contract_anchors_current_config_without_session_receipt(tmp_path, monkeypatch, pinned_test_thaliris, config_change):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    home = tmp_path / "host"
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(task_authority, "directory", lambda: tmp_path / "authority")
    install_profiles(home, "luna-only")
    codex_adapter.init(root)
    config = home / "config.toml"
    if config_change == "removed":
        config.write_text("[features]\nhooks = true\n", encoding="utf-8")
    session_id = "constraint-admission-session"
    codex_adapter.audit_hook(root, "SessionStart", {"session_id": session_id, "source": "startup", "cwd": str(root)})
    if config_change == "added":
        config.write_text("[features]\nhooks = true\n", encoding="utf-8")
    else:
        config.unlink()
    contract = tmp_path / "authority-contract.json"
    contract.write_text(json.dumps(dict(
        human_instruction="Use the constrained role profiles", boundary="test repository",
        invariants="Preserve semantic roles", acceptance="Anchor current public configuration",
        execution_mode="delegated", execution_constraint="luna-only",
    )), encoding="utf-8")
    command = f'thaliris task-start goal --authority-contract "{contract}"'
    request = dict(session_id=session_id, turn_id="start-turn", cwd=str(root), tool_name="Bash", tool_input={"command": command})
    assert lifecycle.handle_hook(root, "PreToolUse", request, lifecycle.MANAGED_HOOK_ABI) == ""
    # A caller supplying a legacy proof still gets the exact old snapshot
    # check, rather than turning an invalid supplied proof into UNKNOWN/PASS.
    bridge = codex_adapter._controller_bridge()["controller_bridge_sha256"]
    request["tool_input"]["command"] += f" --bootstrap-receipt {bridge}"
    proof = lifecycle._issue_task_start_attestation(root, request, lifecycle.MANAGED_HOOK_ABI, event="PostToolUse")
    token = json.loads(proof)["hookSpecificOutput"]["additionalContext"].split("--hook-attestation ")[1].split(". Use ")[0]
    observed = lifecycle.managed_executable_health()
    monkeypatch.setattr(lifecycle, "managed_executable_health", lambda: {**observed, "canonical_executable_available": "YES"})
    with pytest.raises(ValueError, match="EXECUTION_CONFIGS_REQUIRE_FRESH_HOST_SESSION"):
        codex_adapter.task_start(root, "goal", None, None, token, bridge, str(contract))
    assert not core._state_path(root).exists()
    result = codex_adapter.task_start(root, "goal", None, None, authority_contract=str(contract))
    assert result["ok"]
    assert result["managed_readiness"]["HOST_INSTRUCTION_ACTIVE"] == "UNKNOWN"
    # The anchor keeps the semantic summary as provenance, never config bytes:
    # later config edits are judged by the policy, not by this snapshot.
    anchored = task_authority.check(root)["execution_profiles"]
    assert anchored["status"] == "SATISFIED" and anchored["constraint"] == "luna-only"
    assert "files" not in anchored


def test_legacy_optional_proof_is_bound_to_exact_contract_digest(constrained):
    root, _ = constrained
    path = root / "selected.json"
    selected = task_authority.check(root)["contract"]
    path.write_text(json.dumps(selected))
    bridge = codex_adapter._controller_bridge()["controller_bridge_sha256"]
    request = dict(session_id="other", turn_id="other-turn", cwd=str(root), tool_name="Bash", tool_input=dict(
        command=f'thaliris task-start test --bootstrap-receipt {bridge} --authority-contract "{path}"'))
    output = lifecycle._issue_task_start_attestation(root, request, lifecycle.MANAGED_HOOK_ABI, event="PostToolUse")
    token = json.loads(output)["hookSpecificOutput"]["additionalContext"].split("--hook-attestation ")[1].split(". Use ")[0]
    path.write_text(json.dumps({key:value for key,value in selected.items() if key != "execution_constraint"}))
    with pytest.raises(ValueError, match="MANAGED_CURRENT_SESSION_NOT_ATTESTED"):
        lifecycle.consume_task_start_attestation(root, token, bridge, task_authority.digest(path))


def test_constraint_contract_has_no_implicit_or_arbitrary_policy(tmp_path):
    value = dict(human_instruction="human", boundary="bound", invariants="keep", acceptance="check", execution_mode="delegated")
    path = tmp_path / "contract.json"
    path.write_text(json.dumps(value))
    assert task_authority.contract(str(path)) == value
    for policy in (None, "sol", {"model": "gpt-6-luna"}):
        path.write_text(json.dumps(dict(value, execution_constraint=policy)))
        with pytest.raises(ValueError, match="UNSUPPORTED_EXECUTION_CONSTRAINT"):
            task_authority.contract(str(path))


def test_constraint_install_preserves_unknown_profile_bytes(tmp_path, monkeypatch, pinned_test_thaliris):
    home = tmp_path / "host"
    monkeypatch.setenv("CODEX_HOME", str(home))
    install_profiles(home, None)
    target = home / "agents" / "thaliris-reviewer.toml"
    target.write_bytes(target.read_bytes() + b"\n# user edit")
    before = {path.relative_to(home).as_posix(): path.read_bytes() for path in home.rglob("*") if path.is_file()}
    result = authorized_host_install(
        tmp_path, pinned_test_thaliris, execution_constraint="luna-only",
        _legacy_owned_bytes=legacy_file_hashes(
            home, [f"agents/{name}" for name in roles.agent_profiles() if name != target.name]
        ),
    )
    assert result["ok"] is False
    assert result["changed"] is False
    assert any(str(target) in item for item in result["manual_action_required"])
    assert {path.relative_to(home).as_posix(): path.read_bytes() for path in home.rglob("*") if path.is_file()} == before


def test_constrained_installation_diagnostics_and_owned_removal(tmp_path, monkeypatch, pinned_test_thaliris):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    home = tmp_path / "host"
    monkeypatch.setenv("CODEX_HOME", str(home))
    codex_adapter.init(root)
    result = authorized_host_install(tmp_path, pinned_test_thaliris, execution_constraint="luna-only")
    assert result["ok"]
    diagnostic = codex_adapter.doctor(root)
    assert diagnostic["role_registry"]["installed_execution_constraint"] == "luna-only"
    assert all(p["ownership"] == "current" and p["expected"] == p["actual"]
               for p in diagnostic["drift_evidence"]["profile_definitions"])
    result = authorized_host_uninstall(tmp_path, pinned_test_thaliris)
    assert all(f"agents/{name}" in result["files"] for name in roles.agent_profiles())


def test_split_registry_upgrade_uses_independent_immutable_bytes():
    original = Path("tests/fixtures/codex-split-role-registry-158690b.md").read_bytes()
    # Exact 158690bdc087fbe3ce5f4c61e4a356ddbac89e0e Git blob,
    # independently compared with that revision's roles renderer.
    assert hashlib.sha256(original).hexdigest() == "8a1393b2e175860242923d7387a6207b44fb13fc5b2900b10219458264ca3fad"
    assert codex_adapter._role_registry_state(original) == "legacy"
    assert codex_adapter._role_registry_state(original + b"\n# user change") == "user"


def test_direct_facade_establish_rejects_unknown_constraint(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    monkeypatch.setattr(task_authority, "directory", lambda: tmp_path / "authority")
    core.init(root)
    core.task_start(root, "Explicit intent", None, None)
    selected = dict(human_instruction="human", boundary="bound", invariants="keep", acceptance="check", execution_mode="delegated", execution_constraint="unsupported-policy")
    with pytest.raises(ValueError, match="UNSUPPORTED_EXECUTION_CONSTRAINT"):
        task_authority.establish(root, core._load_state(root), selected, "session")
    assert task_authority.read(root) is None
