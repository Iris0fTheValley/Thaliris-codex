from tests.host_maintenance_test_support import authorized_host_install, authorized_host_uninstall, legacy_file_hashes
"""Prompt contract concepts and ownership, not historical paragraph wording.

No model invocation: these tests prove emitted instruction contracts and safe
migration, not behavioral compliance or quality improvement by an LLM.
"""
from pathlib import Path
import hashlib
import json
import subprocess
import tomllib
import re
import ast
import sys
import types
import shlex

import pytest

from thaliris_codex import codex_adapter as adapter, codex_bootstrap, controller_instructions, roles
from tests.support.history import historical_blob


def normalized(text):
    return " ".join(text.lower().split())


def concepts(text, *groups):
    """Vocabulary coverage tolerates word order, inflection and connective edits.

    This is deliberately not a semantic/LLM compliance proof. Executable role,
    authority and lifecycle tests prove mechanical behavior; generated equality
    proves distribution. Historical ownership below always uses exact bytes.
    Negation and precision-bearing protocol identifiers remain required tokens.
    """
    def tokens(value):
        filler = {"a", "an", "the", "its", "their", "that", "this", "are", "is", "be", "and", "or", "of", "to", "in", "with", "by", "for"}
        return {word.removesuffix("s") for word in re.findall(r"[a-z0-9_]+", value.lower()) if word not in filler}
    available = tokens(text)
    for group in groups:
        for anchor in ((group,) if isinstance(group, str) else group):
            assert tokens(anchor) <= available, f"missing contract vocabulary: {tokens(anchor) - available}"


def prompt(role):
    return roles.get_role(role).instructions


def test_delegated_cognitive_ownership_is_in_resident_context_at_the_decision_points():
    resident = codex_bootstrap.controller_guidance()
    runner = codex_bootstrap._controller_guidance_runner()
    assert re.findall(r"^## (.+)$", resident, flags=re.MULTILINE) == [
        "Thaliris owning Controller",
        *(controller_instructions.SECTIONS[name] for name in controller_instructions.RESIDENT_SECTIONS),
    ]
    assert len(controller_instructions.RESIDENT_SECTIONS) == 4
    # Bound the actual framed JSON payload, including escaping, without enlarging the budget.
    assert len(json.dumps(resident, ensure_ascii=False).encode()) - 2 <= 2880
    assert "Default native model/effort" not in resident
    assert "Default native model/effort" in controller_instructions.render(section="routing")
    assert roles.ASTRA_DEFAULT_MODEL in resident
    assert "Controller-direct delegates auxiliary roles only" in resident
    assert "Single-agent forbids children" in resident
    concepts(resident, ("Astra including defaults", "explicit current-task user approval", "frozen constraints"),
             ("readonly", "isolation", "live Host maintenance", "separate approval"),
             ("task-evidence-register", "task-judge", "execution risk", "never grant acceptance"))
    for name in ("routing", "handoff", "durable", "identity", "diagnosis", "task-recovery"):
        assert controller_instructions.render(runner, section=name).strip() not in resident
    concepts(
        resident,
        ("selected child", "local investigation", "implementation", "verification", "precise spot-checks"),
        ("selected decisions", "exact source pointers", "unselected working set", "fresh context", "global acceptance"),
        ("ordinary local diagnosis", "reversible repair", "smallest meaningful check", "continue authorized repair"),
        ("falsifiable claim", "current candidate", "every requested deliverable", "exact rule or error"),
    )
    assert prompt("controller") == ""


def test_runtime_ownership_has_one_normal_layer_per_concern():
    global_text = adapter._global_agents_block().decode()
    assert "verify contiguous offsets" not in global_text
    assert "controller-instructions --resident --offset 0" in global_text
    assert "controller_guidance_next_command" in global_text
    controller = controller_instructions.render()
    resident = codex_bootstrap.controller_guidance()
    for controller_detail in ("authority-contract", "task-recover-state", "task-recover-authority", "offline_recovery.py"):
        assert controller_detail not in normalized(global_text)
        assert controller_detail in normalized(controller)
    for obsolete_admission_detail in ("task_start_receipt", "--bootstrap-receipt"):
        assert obsolete_admission_detail not in normalized(controller)
    for name in controller_instructions.RESIDENT_SECTIONS:
        # The normal bootstrap delivery covers every resident section without
        # injecting full Controller context into each fresh native child.
        if name != "startup":
            section = controller_instructions.render(codex_bootstrap._controller_guidance_runner(), section=name)
            assert section.strip() in resident
            assert section.strip() not in global_text
    assert "task-recover-authority" not in prompt("implementer")
    assert prompt("implementer") in adapter.render_role_packs()


def test_design_reaches_the_executor_without_a_separate_profile_policy():
    resident = codex_bootstrap.controller_guidance()
    assert "Test user paths from relevant design docs" in resident
    assert "Route bulk discovery to Investigator" in resident
    routing = controller_instructions.render(section="routing")
    assert "independent cold reads" in routing and "warm prefix" in routing
    assert "Missing design docs alone require no new file" in routing
    missions = set()
    for name, (model, effort, role) in roles.agent_profiles().items():
        native = tomllib.loads(adapter._agent_profile(name[:-5], role, model, effort).decode())
        text = native["developer_instructions"]
        assert "--root <assigned project> task-observe --text 'fact' --source-path 'file:line'" in text
        assert "--source-command 'command'" in text and "including --help" in text
        assert "separate tool call" in text and "no shell variables" in text
        if role == "focused-implementer":
            missions.add(text)
    assert len(missions) == 1
    mission = missions.pop()
    assert "separable bulk discovery" in mission
    assert "main interaction, narrow layout and error recovery" in mission


def test_reviewer_is_not_repo_writing():
    assert not roles.repo_write_allowed("reviewer")


def test_discovery_challenge_knowledge_and_delegation_capabilities():
    for role in ("investigator", "curator", "reasoning-specialist", "verifier"):
        assert not roles.get_codex_binding(role).allowed_delegation_targets
        assert "fork_turns" not in prompt(role)
        assert "fork_context" not in prompt(role)
    for role in ("implementer", "focused-implementer", "reviewer"):
        assert roles.get_codex_binding(role).allowed_delegation_targets == frozenset({"investigator"})
        assert 'fork_turns="none"' in prompt(role)
        assert "fork_context=false" in prompt(role)


@pytest.mark.parametrize("execution_constraint", [None, "luna-only"])
def test_profile_delegation_text_matches_role_capability(execution_constraint):
    from thaliris import core
    from thaliris_codex import execution_observation

    for name, (model, effort, role) in roles.agent_profiles(execution_constraint).items():
        value = tomllib.loads(adapter._agent_profile(name[:-5], role, model, effort).decode())["developer_instructions"]
        assert re.findall(r"^### (.+)$", value, flags=re.MULTILINE) == [
            "Role Mission", "Hard Boundaries", "Output Contract",
        ]
        assert 320 <= round(len(value.encode()) * 0.18) <= 500
        assert execution_observation.INSTRUCTIONS.strip() not in value
        assert "Default native model/effort" not in value
        assert core.parse_claim_block(value)["status"] == "present"
        if roles.get_codex_binding(role).allowed_delegation_targets:
            assert 'fork_turns="none"' in value and "fork_context=false" in value
            assert value.count("wait_agent") == 1
            assert "One pending/active Scanner" in value
        else:
            assert "fork_turns" not in value and "fork_context" not in value
            assert "wait_agent" not in value


def test_controller_selects_roles_and_accounts_for_goals():
    assert not {"scanner", "executor", "astra"} & set(roles.role_choices())
    assert roles.resolve_native_profile("thaliris-focused-implementer-astra-medium").id == "focused-implementer"


def test_substantive_frontend_work_uses_strong_semantic_routing():
    assert roles.ROLE_MODEL_ROUTING_DEFAULTS["focused-implementer"] == (
        "gpt-6.3-astra",
        "high",
    )
    controller_policy = controller_instructions.render(section="routing")
    concepts(
        controller_policy,
        (
            "frontend work", "new UI", "layout", "component architecture",
            "responsive behavior", "interaction", "animation", "creative SVG",
            "visual design",
        ),
        ("Focused Implementer", "gpt-6.3-astra", "high"),
        ("few files", "little code"),
        ("genuinely trivial", "fully specified", "text", "color", "mechanical changes"),
        ("current-task Astra authorization", "fresh isolation", "execution constraints"),
        ("frozen constraint", "report the conflict", "silently downgrading"),
        ("capacity pressure", "never lowers this minimum", "Astra opt-in", "frozen constraints"),
        ("Generated role profiles remain model-free"),
    )
    shared_policy = Path("docs/thaliris-routing-protocol.md").read_text(encoding="utf-8")
    concepts(
        shared_policy,
        (
            "frontend work", "new UI", "layout", "component architecture",
            "responsive behavior", "interaction", "animation", "creative SVG",
            "visual design",
        ),
        ("strong executor", "diff", "code", "small"),
        ("genuinely trivial", "fully specified", "text", "color", "mechanical edits"),
        ("not", "Core", "keyword", "diff-size", "classifier"),
    )


def test_controller_workflows_reuse_evidence_and_reconcile_only_decision_changes():
    controller_policy = controller_instructions.render()
    concepts(
        controller_policy,
        ("whole BEGIN/END frame", "INCLUDED_INCOMPLETE", "contiguous offsets", "exact END marker", "keyword filtering", "byte completeness", "semantic reading"),
        ("Controller-local observations", "imported child history", "independent review", "execution mode", "permissions"),
        ("exact Controller-local fact surface", "do not infer its flags or payload", "historical child-import flow"),
        ("only the selected ledger", "schema 7 to 8", "normal CAS/checkpoint", "New Core reads both", "STATE_SCHEMA_INCOMPATIBLE", "one-way compatibility", "not live-task migration or Host installation"),
        ("Active Work", "Pending Results", "hard constraints", "current evidence", "UNKNOWNs", "precise next event"),
        ("Git HEAD", "environment", "relevant change", "decision-changing uncertainty", "time/call quota", "parallel persistent-memory workflow"),
        ("after user/model steering", "turn interruption", "one exact current status snapshot", "interrupted", "ended", "no longer needed"),
        ("not_found", "does not prove termination", "terminal status/result once", "capacity-limited native view", "missed wake", "prompt wording alone cannot establish or fix"),
        ("artifact path", "provenance", "current bytes", "remaining requested delivery", "local work does not imply hosting", "file://", "supported preview", "network permissions"),
    )
    shared_policy = Path("docs/thaliris-routing-protocol.md").read_text(encoding="utf-8")
    concepts(
        shared_policy,
        ("exact source and lockfile", "package identity", "normal dependency path", "--no-deps", "not a universal gate"),
        ("EADDRINUSE", "EBUSY", "resource ownership and health", "unknown owner", "unknown lock"),
        ("truncated CI output", "ready result paired with exit 1", "structured terminal/health reconciliation", "do not poll"),
        ("ASSOCIATION_UNKNOWN", "authorized source work or tests", "native exec/write_stdin", "managed guards"),
    )


def test_generated_sources_equal_derived_outputs():
    assert Path("AGENTS.md").read_text(encoding="utf-8") == adapter.render_managed()
    assert Path("docs/thaliris-controller.md").read_text(encoding="utf-8") == controller_instructions.render()
    assert Path("docs/thaliris-role-packs.md").read_text(encoding="utf-8") == adapter.render_role_packs()
    # Ignored project profiles are user/local state, not authoritative derived
    # artifacts. Admission still rejects shadows; tests never overwrite them.
    tracked = set(subprocess.check_output(["git", "ls-files", "--", ".codex/agents"], text=True).splitlines())
    for name, (model, effort, role) in roles.agent_profiles().items():
        path = Path(".codex/agents") / name
        if path.as_posix() in tracked:
            assert path.read_bytes() == adapter._agent_profile(name[:-5], role, model, effort)
        parsed = tomllib.loads(adapter._agent_profile(name[:-5], role, model, effort).decode())
        assert parsed["developer_instructions"] == roles.profile_instructions(role, name[:-5])


def test_pre_normalization_generated_ownership_is_exact_and_filename_bound():
    base = Path(__file__).parent / "fixtures/prompt-contract-before"
    provenance = json.loads((base / "provenance.json").read_text())
    assert provenance["revision"] == "6396e138a0ccde3e4e34e961912fa627c30c7ff1"
    for name, digest in provenance["profiles"].items():
        raw = (base / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest
        assert adapter._agent_profile_state(raw, name) == "legacy"
        assert adapter._agent_profile_state(raw + b"\n# user edit", name) == "user"
        other = next(item for item in provenance["profiles"] if item != name)
        assert adapter._agent_profile_state(raw, other) == "user"
    managed = (base / "managed.md").read_text(encoding="utf-8")
    assert hashlib.sha256(managed.encode()).hexdigest() == provenance["managed_sha256"]
    assert adapter._managed_agents_state(managed) == "legacy"
    assert adapter._managed_agents_state(managed.replace("<!-- thaliris:end -->", "edit\n<!-- thaliris:end -->")) == "user"
    packs = (base / "role-packs.md").read_bytes()
    assert hashlib.sha256(packs).hexdigest() == provenance["role_packs_sha256"]
    assert adapter._role_pack_state(packs) == "legacy"
    assert adapter._role_pack_state(packs + b"edit") == "user"
    registry = (base / "role-registry.md").read_bytes()
    assert hashlib.sha256(registry).hexdigest() == provenance["role_registry_sha256"]
    assert adapter._role_registry_state(registry) == "legacy"
    assert adapter._role_registry_state(registry + b"edit") == "user"


def test_orchestration_predecessor_is_independently_rendered_and_filename_bound():
    base = Path(__file__).parent / "fixtures/orchestration-before"
    proof = json.loads((base / "provenance.json").read_text(encoding="utf-8"))
    revision = "3d2d3026c9a81790219040f926baa2f975f8bce1"
    assert proof["revision"] == revision
    module = types.ModuleType("orchestration_immutable_roles")
    sys.modules[module.__name__] = module
    source = historical_blob(revision + ":src/thaliris_codex/roles.py")
    exec(compile(source, "immutable_roles.py", "exec"), module.__dict__)
    tree = ast.parse(historical_blob(revision + ":src/thaliris_codex/codex_adapter.py"))
    namespace = {"roles": module, "json": json}
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_agent_profile"]
    exec(compile(ast.Module(functions, type_ignores=[]), "immutable_adapter.py", "exec"), namespace)
    for constraint in (None, "luna-only"):
        label = constraint or "default"
        for name, (model, effort, role) in module.agent_profiles(constraint).items():
            raw = (base / label / name).read_bytes()
            assert raw == namespace["_agent_profile"](name[:-5], role, model, effort)
            assert hashlib.sha256(raw).hexdigest() == proof["profiles"][label][name]
            assert adapter._agent_profile_state(raw, name, constraint) in {"current", "legacy"}
            assert adapter._agent_profile_state(raw + b"\n# private edit", name, constraint) == "user"
            wrong = next(item for item in module.agent_profiles(constraint) if item != name)
            assert adapter._agent_profile_state(raw, wrong, constraint) == "user"
    managed = (base / "managed.md").read_bytes()
    assert managed == historical_blob(revision + ":AGENTS.md")
    assert adapter._managed_agents_state(managed.decode()) == "legacy"
    assert adapter._managed_agents_state(managed.decode().replace("<!-- thaliris:end -->", "edit\n<!-- thaliris:end -->")) == "user"
    packs = (base / "role-packs.md").read_bytes()
    assert packs == historical_blob(revision + ":docs/thaliris-role-packs.md")
    assert adapter._role_pack_state(packs) == "legacy"
    assert adapter._role_pack_state(packs + b"edit") == "user"


def test_role_model_predecessor_is_independent_and_filename_bound():
    base = Path(__file__).parent / "fixtures/role-model-before"
    proof = json.loads((base / "provenance.json").read_text(encoding="utf-8"))
    revision = "5f80214bb8d4ef219851405b017f660c5f8b554e"
    assert proof["revision"] == revision
    module = types.ModuleType("role_model_immutable_roles")
    sys.modules[module.__name__] = module
    exec(compile(historical_blob(revision + ":src/thaliris_codex/roles.py"), "immutable_roles.py", "exec"), module.__dict__)
    tree = ast.parse(historical_blob(revision + ":src/thaliris_codex/codex_adapter.py"))
    namespace = {"roles": module, "json": json, "MANAGED_START": adapter.MANAGED_START, "MANAGED_END": adapter.MANAGED_END}
    renderers = {"_agent_profile", "_render_managed", "_render_role_packs", "_native_profile_facts", "_native_role_labels"}
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in renderers]
    exec(compile(ast.Module(functions, type_ignores=[]), "immutable_adapter.py", "exec"), namespace)
    assert proof["profiles"] == adapter._ROLE_MODEL_PREDECESSOR_PROFILE_HASHES
    for constraint in (None, "luna-only"):
        label = constraint or "default"
        for name, (model, effort, role) in module.agent_profiles(constraint).items():
            raw = (base / label / name).read_bytes()
            assert raw == namespace["_agent_profile"](name[:-5], role, model, effort)
            assert hashlib.sha256(raw).hexdigest() == proof["profiles"][label][name]
            assert adapter._agent_profile_state(raw, name, constraint) in {"current", "legacy"}
            assert adapter._agent_profile_state(raw + b"\n# private edit", name, constraint) == "user"
            other = next(candidate for candidate in proof["profiles"][label] if candidate != name)
            assert adapter._agent_profile_state(raw, other, constraint) == "user"
    for name, expected, state in (
        ("managed", namespace["_render_managed"]().encode(), lambda raw: adapter._managed_agents_state(raw.decode())),
        ("role_packs", namespace["_render_role_packs"]().encode(), adapter._role_pack_state),
        ("role_registry", module.render_registry_document(), adapter._role_registry_state),
    ):
        raw = (base / (name + ".md")).read_bytes()
        assert raw == expected
        assert hashlib.sha256(raw).hexdigest() == proof[name + "_sha256"]
        assert state(raw) in {"current", "legacy"}
        edited = raw.replace(b"<!-- thaliris:end -->", b"private edit\n<!-- thaliris:end -->") if name == "managed" else raw + b"private edit"
        assert state(edited) == "user"


def test_resident_sections_exclude_recovery_and_host_maintenance():
    resident = controller_instructions.resident("runner")
    for name, text in (
        ("task-recovery", "task-recover-authority"),
        ("host-maintenance", "--maintenance-contract"),
        ("handoff", "xhost-reserve"),
        ("routing", "0.162.0-alpha.17.2"),
        ("routing", "schema 7 to 8"),
        ("routing", "UTF-8/base64"),
        ("diagnosis", "THALIRIS_UNSUPPORTED_SHELL_QUOTE"),
        ("diagnosis", "TASK_REVISION_CONFLICT"),
        ("identity", ".project-identity"),
        ("durable", "document-maintain"),
    ):
        assert text in controller_instructions.render(section=name)
        assert text not in resident
    recovery = controller_instructions.render(section="task-recovery")
    for text in ("task-fulfillment", "entry_sha256", "--inbox-ref", "--predecessor", "Compaction retains"):
        assert text in recovery


def test_prompt_slimming_recognizes_exact_independently_rendered_predecessor_bytes():
    base = Path(__file__).parent / "fixtures/prompt-slimming-predecessor"
    proof = json.loads((base / "provenance.json").read_text(encoding="utf-8"))
    assert proof["revision"] == "3f76c204037eb799321a3b6c6a33e959d0f6709b"
    assert proof["profiles"] == adapter._PROMPT_SLIMMING_PREDECESSOR_PROFILE_HASHES

    def git_blob(raw):
        return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()

    package = types.ModuleType("prompt_slimming_predecessor")
    package.__path__ = []
    observation = types.ModuleType(package.__name__ + ".execution_observation")
    old_roles = types.ModuleType(package.__name__ + ".roles")
    registered = {module.__name__: module for module in (package, observation, old_roles)}
    sys.modules.update(registered)
    try:
        for module, blob_name in ((observation, "execution_observation"), (old_roles, "roles")):
            raw = (base / f"{blob_name}.py.blob").read_bytes()
            assert git_blob(raw) == proof[blob_name + "_git_blob"]
            exec(compile(raw, str(base / f"{blob_name}.py.blob"), "exec"), module.__dict__)
        renderer = (base / "profile_renderer.py.blob").read_bytes()
        assert hashlib.sha256(renderer).hexdigest() == proof["renderer_sha256"]
        output = {"roles": old_roles, "json": json}
        exec(compile(renderer, "prior_profile_renderer.py", "exec"), output)

        for constraint in (None, "luna-only"):
            previous = old_roles.agent_profiles(constraint)
            for name, (model, effort, role) in previous.items():
                raw = output["_agent_profile"](name[:-5], role, model, effort)
                assert hashlib.sha256(raw).hexdigest() == proof["profiles"][constraint or "default"][name]
                assert adapter._agent_profile_state(raw, name, constraint) == "legacy"
                assert adapter._agent_profile_state(raw + b"\n# user edit", name, constraint) == "user"
                other = next(item for item in previous if item != name)
                assert adapter._agent_profile_state(raw, other, constraint) == "user"
        packs = output["_render_role_packs"]().encode()
        assert git_blob(packs) == proof["role_packs_git_blob"]
        assert hashlib.sha256(packs).hexdigest() == proof["role_packs_sha256"]
        assert adapter._role_pack_state(packs) == "legacy"
        assert adapter._role_pack_state(packs + b"\nuser edit") == "user"
        previous_details = packs.decode().split("\n## Investigator\n", 1)[1]
        # All prior procedure text except the superseded manual ID limit remains available.
        old_ids = ("The adapter stores your observation and embedded source ids as handoff-id.local-id "
                   "(41-character prefix, 64-character stored limit), so keep each local observation id "
                   "and source id to at most 23 characters.")
        new_ids = ("In native child JSON, omit observation and embedded source IDs to let the adapter "
                   "generate them. It shortens long IDs automatically. Omit `source_refs` to cite all "
                   "embedded sources. An explicit selection requires IDs on every embedded source and "
                   "retains exactly the selected references.")
        expected = "### Investigator\n" + previous_details.replace("\n## ", "\n### ")
        assert expected.replace(old_ids, new_ids).strip() in roles.demand_role_procedures()
    finally:
        for name in registered:
            sys.modules.pop(name, None)


def test_selected_runner_quote_preserves_platform_shell_identity():
    path = Path("selected home/quote'and;$literal/runner")
    assert shlex.split(controller_instructions.runner_command(path, platform="posix")) == [str(path)]
    assert controller_instructions.runner_command(path, platform="nt") == "& '" + str(path).replace("'", "''") + "'"


@pytest.mark.parametrize("execution_constraint", [None, "luna-only"], ids=["default", "luna-only"])
def test_pre_normalization_luna_profiles_upgrade_and_remove_only_owned_bytes(
    tmp_path, monkeypatch, pinned_test_thaliris, execution_constraint
):
    fixture_dir = Path(__file__).parent / "fixtures/prompt-contract-before-luna-only"
    provenance = json.loads((fixture_dir / "provenance.json").read_text(encoding="utf-8"))
    assert provenance["revision"] == "6396e138a0ccde3e4e34e961912fa627c30c7ff1"
    assert provenance["execution_constraint"] == "luna-only"
    assert provenance["profiles"] == adapter._PRE_NORMALIZATION_LUNA_ONLY_PROFILE_HASHES

    historical = {name: (fixture_dir / name).read_bytes() for name in provenance["profiles"]}
    for name, raw in historical.items():
        assert hashlib.sha256(raw).hexdigest() == provenance["profiles"][name]
        assert adapter._agent_profile_state(raw, name) == "legacy"
        assert adapter._agent_profile_state(raw, name, "luna-only") == "legacy"
        assert adapter._agent_profile_state(raw + b"\n# user edit", name) == "user"
        other_name = next(candidate for candidate in historical if candidate != name)
        assert adapter._agent_profile_state(raw, other_name) == "user"

    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    adapter.init(root)

    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    agents = home / "agents"
    agents.mkdir(parents=True)
    for name, raw in historical.items():
        (agents / name).write_bytes(raw)

    edited_name = "thaliris-focused-implementer.toml"
    edited = historical[edited_name] + b"\n# user edit"
    (agents / edited_name).write_bytes(edited)
    wrong_name = "thaliris-verifier.toml"
    wrong_filename_bytes = historical["thaliris-reasoning-specialist.toml"]
    wrong_target = agents / wrong_name
    wrong_target.write_bytes(wrong_filename_bytes)
    assert adapter._agent_profile_state(wrong_filename_bytes, wrong_name) == "user"

    before = {path.name: path.read_bytes() for path in agents.iterdir() if path.is_file()}
    installed = authorized_host_install(
        tmp_path, pinned_test_thaliris, execution_constraint=execution_constraint,
        _legacy_owned_bytes=legacy_file_hashes(
            home, [f"agents/{name}" for name in set(historical) - {edited_name, wrong_name}]
        ),
    )
    assert installed["ok"] is False
    assert installed["changed"] is False
    assert installed["manual_action_required"]
    assert (agents / edited_name).read_bytes() == edited
    assert wrong_target.read_bytes() == wrong_filename_bytes
    assert {path.name: path.read_bytes() for path in agents.iterdir() if path.is_file()} == before

    removed = authorized_host_uninstall(tmp_path, pinned_test_thaliris)
    assert removed["ok"] is True
    assert removed["changed"] is False
    assert {path.name: path.read_bytes() for path in agents.iterdir() if path.is_file()} == before
    assert (agents / edited_name).read_bytes() == edited
    assert wrong_target.read_bytes() == wrong_filename_bytes


def test_project_sync_preserves_nonowned_bytes_and_unknown_edits():
    base = Path(__file__).parent / "fixtures/prompt-contract-before/managed.md"
    old = base.read_text(encoding="utf-8")
    mixed = "private prefix\n" + old + "\nprivate suffix\n"
    updated = adapter._managed_agents(mixed)
    assert updated.startswith("private prefix\n") and updated.endswith("\nprivate suffix\n")
    assert adapter.render_managed().strip() in updated
    edited = mixed.replace("<!-- thaliris:end -->", "user edit\n<!-- thaliris:end -->")
    assert adapter._managed_agents(edited) == edited
    with pytest.raises(ValueError, match="damaged"):
        adapter._managed_agents(old + "<!-- thaliris:begin -->")
