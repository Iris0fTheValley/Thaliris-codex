"""Astra routing defaults, family restrictions and compatibility with the 6.2 catalog."""
from __future__ import annotations

import json

import pytest

from thaliris import core
from thaliris_codex import codex_adapter, controller_instructions, lifecycle, model_catalog_config as catalog, roles, task_authority
from tests.model_catalog_fixtures import CLI_0170, catalog_0170
from tests.test_nested_scanner import active, finish, identity, native_return, spawn, start, state  # noqa: F401
from tests.test_upgrade_continuity import _install_profiles, constrained, luna_spawn  # noqa: F401
from tests.test_preadmission_role_routing import project  # noqa: F401

HIGH_ROLES = ("reviewer", "focused-implementer", "reasoning-specialist")
SOL_ROLES = ("investigator", "implementer", "curator", "verifier")


def test_high_and_sol_roles_default_to_their_selected_models():
    for role in HIGH_ROLES:
        assert roles.ROLE_MODEL_ROUTING_DEFAULTS[role] == ("gpt-6.3-astra", "high")
    for role in SOL_ROLES:
        assert roles.ROLE_MODEL_ROUTING_DEFAULTS[role] == ("gpt-6.2-sol", "high")
    routing = controller_instructions.render(section="routing")
    assert "at least `gpt-6.3-astra` at `high`" in routing
    assert "All three require exactly `gpt-6.3-astra`" in routing
    routing_defaults = {}
    protected = {}
    for line in routing.splitlines():
        if not line.startswith("| `"):
            continue
        work, role, _purpose, model_effort = (
            cell.strip().strip("`") for cell in line.strip("|").split("|")
        )
        if work == "operate":
            assert (role, model_effort) == ("implementer", "gpt-6.1-terra/medium")
        elif work == "verify":
            assert (role, model_effort) == ("verifier", "gpt-6.1-terra/medium")
        elif work == "facts":
            assert (role, model_effort) == ("investigator", "gpt-6.2-sol/medium")
        elif work in {"ideate", "creative", "critique"}:
            protected[work] = (role, model_effort)
        elif work != "screen":
            routing_defaults[role] = model_effort
    assert protected == {
        "ideate": ("reviewer", "gpt-6.3-astra/high"),
        "creative": ("focused-implementer", "gpt-6.3-astra/high"),
        "critique": ("reviewer", "gpt-6.3-astra/high"),
    }
    assert "Legacy `role=verifier` without work still defaults to `gpt-6.2-sol/high`" in routing
    assert "Scanner retains `gpt-6.2-sol/high`" in routing
    for role in set(HIGH_ROLES + SOL_ROLES) - {"verifier", "investigator"}:
        assert routing_defaults[role] == "/".join(roles.ROLE_MODEL_ROUTING_DEFAULTS[role])
    assert "when the Hook would supply Astra for an omitted model" in routing


def test_astra_profiles_default_to_6_3_astra_and_stay_controller_only():
    for role in ("focused-implementer", "reasoning-specialist"):
        assert roles.agent_profiles()[f"thaliris-{role}-astra-medium.toml"] == ("gpt-6.3-astra", "medium", role)
        assert roles.agent_profiles()[f"thaliris-{role}-xhigh.toml"] == ("gpt-6.3-astra", "xhigh", role)
    registry = roles.render_registry_document().decode()
    assert "`gpt-6.3-astra`, `medium`" in registry and "`gpt-6.3-astra`, `xhigh`" in registry
    assert "gpt-6-astra" not in registry


@pytest.mark.parametrize("model", ["gpt-6-astra", "gpt-6.2-astra", "gpt-6.3-astra", "gpt-7-astra", "gpt-7.1-astra"])
def test_astra_family_is_matched_by_meaning_not_literal(model):
    assert roles.is_astra_model(model)


@pytest.mark.parametrize("model", [None, 7, "", "gpt-6.2-sol", "gpt-6-luna", "astra", "gpt-astra",
                                   "gpt-6.2-astra-preview", "my-gpt-6-astra", "gpt-6.x-astra"])
def test_non_astra_models_are_not_astra(model):
    assert not roles.is_astra_model(model)


@pytest.mark.parametrize("model", ["gpt-6.2-astra", "gpt-6.3-astra", "gpt-7-astra"])
def test_nested_child_cannot_choose_any_astra_release(active, model):
    parent = start(active)
    denied = lifecycle.handle_hook(active, "PreToolUse", spawn(parent, model=model, reasoning_effort="xhigh"))
    assert "THALIRIS_ROLE_SESSION_DELEGATION" in denied and "Astra" in denied
    assert state(active)["pending_authorized_spawn"] is None


def test_nested_child_may_still_choose_6_2_sol(active):
    parent = start(active)
    assert lifecycle.handle_hook(active, "PreToolUse", spawn(parent, model="gpt-6.2-sol", reasoning_effort="high")) == ""
    assert state(active)["pending_authorized_spawn"]["parent_agent_id_hash"] == lifecycle._identity_hash(parent["agent_id"])


@pytest.mark.parametrize("model", ["gpt-6.2-astra", "gpt-6.3-astra", "gpt-7-astra"])
def test_role_session_spawn_with_any_astra_release_is_refused(project, model):
    root, _home = project
    denied = lifecycle._child_pre_tool_output(root, {
        "agent_type": "thaliris-implementer", "tool_name": "spawn_agent",
        "tool_input": {"agent_type": "thaliris-investigator", "fork_turns": "none", "model": model}})
    assert "explicit Astra selection is Controller-only" in denied


@pytest.mark.parametrize("role", HIGH_ROLES)
def test_ordinary_spawn_routes_to_6_3_astra(active, role):
    request = spawn(role=role, use_route_defaults=False)
    output = json.loads(lifecycle.handle_hook(active, "PreToolUse", request))["hookSpecificOutput"]
    assert (output["updatedInput"]["model"], output["updatedInput"]["reasoning_effort"]) == ("gpt-6.3-astra", "high")


@pytest.mark.parametrize("source", ["bundled", "online"])
def test_0170_catalog_patches_including_6_2_models(source):
    raw = catalog_0170(source)
    patched, result = catalog.patch_catalog(raw, cli_version=CLI_0170, source=source)
    assert result["status"] == "COMPATIBLE", result
    expected = sum(1 for model in json.loads(raw)["models"] if catalog.TARGET in model["model_messages"]["instructions_template"])
    assert result["patched_templates"] == expected
    models = {model["slug"]: model for model in json.loads(patched)["models"]}
    for slug in ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra"):
        template = models[slug]["model_messages"]["instructions_template"]
        assert catalog.TARGET not in template
        assert catalog._MULTILINE_PREVIOUS + "\n" + catalog._NEXT in template
    assert models["gpt-6.2-sol"]["multi_agent_version"] == "v2"
    assert models["gpt-6.2-astra"]["minimal_client_version"] == "0.166.0"


@pytest.mark.parametrize("slug", ["gpt-6.2-sol", "gpt-6.2-astra"])
def test_known_6_2_models_keep_their_observed_target_context(slug):
    patched, result = catalog.patch_catalog(catalog_0170("bundled", previous_for=slug), cli_version=CLI_0170, source="bundled")
    assert patched is None and result["status"] == "TARGET_LOCATION_CHANGED" and result["model_slug"] == slug


def test_6_2_models_are_in_both_known_rosters_and_change_the_reuse_contract():
    for source in ("bundled", "online"):
        assert {"gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra"} <= catalog._MODEL_PROFILES[source]["matched"]
    for slug in ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra"):
        assert catalog._KNOWN_TARGET_CONTEXT[slug] == (catalog._MULTILINE_PREVIOUS, catalog._NEXT)


@pytest.mark.parametrize("source", ["online", "bundled"])
def test_6_3_astra_preserves_its_target_free_instructions_and_rejects_drift(source):
    value = json.loads(catalog_0170(source))
    template = "## Intermediate commentary\n\nDuring ongoing work, aim to send a brief commentary update roughly every 60 seconds.\n"
    astra = {"slug": "gpt-6.3-astra", "multi_agent_version": "v2",
             "model_messages": {"instructions_template": template}, "base_instructions": template}
    value["models"].insert(0, astra)
    patched, result = catalog.patch_catalog(json.dumps(value).encode(), source=source)
    assert result["status"] == "COMPATIBLE" and result["patched_templates"] > 0
    assert json.loads(patched)["models"][0] == astra
    for field, key in ((astra["model_messages"], "instructions_template"), (astra, "base_instructions")):
        field[key] = template + catalog.TARGET
        patched, result = catalog.patch_catalog(json.dumps(value).encode(), source=source)
        assert patched is None and result["status"] == "KNOWN_ABSENT_MODEL_CHANGED"
        field[key] = template


def test_6_2_registry_and_profile_ownership_is_filename_bound():
    # Immutable Git blobs at 13cc11a, independent of subsequent prompt changes.
    assert "83d4c033e5340cb6000d5fd3a52a1e9d5f5862be7010c4c8fe39932093615238" in codex_adapter._KNOWN_GENERATED_ROLE_REGISTRY_DOC_HASHES
    expected = {
        "thaliris-reasoning-specialist-astra-medium.toml": "74e2da41a8d5c0590ad10913317adbdd801d56fcf69a48cba98bd6cce1a58006",
        "thaliris-reasoning-specialist-xhigh.toml": "54cd19d4f834cb48fb92148184c59fa37bd7ebfdc07a27e85c8d7b2f0f3c820d",
        "thaliris-focused-implementer-astra-medium.toml": "50b608870130a7b9ad58feab310f0946eea9e245d6e0c716d81d14b87290b174",
        "thaliris-focused-implementer-xhigh.toml": "6222990f7ede58685d90b691cd64214e45bf0e5d564b8c8e74f6aaaa13e17d40",
    }
    for name, digest in expected.items():
        assert {n for n, hashes in codex_adapter._KNOWN_GENERATED_AGENT_PROFILE_HASHES.items()
                if digest in hashes} == {name}


# --- continuity: ACTIVE tasks started before 6.3 ---------------------------

@pytest.mark.parametrize("model", ["gpt-6.1-sol", "gpt-6.2-sol"])
def test_active_task_child_routed_with_sol_finishes_after_the_default_change(active, model, monkeypatch):
    with monkeypatch.context() as predecessor:
        predecessor.setitem(roles.ROLE_MODEL_ROUTING_DEFAULTS, "reviewer", (model, "high"))
        child = start(active, "reviewer")
    assert state(active)["children"][0]["handoff_bound"] is True
    finish(active, child)
    assert lifecycle.native_execution_closed(active)
    assert codex_adapter.task_close(active, core.task_show(active)["state"]["revision"])["status"] == "DONE"


def test_constrained_task_with_gpt_6_astra_profiles_continues_after_6_3_render(constrained, monkeypatch):
    root, home = constrained
    # Simulate the predecessor release: its Astra profiles were rendered with gpt-6-astra.
    with monkeypatch.context() as predecessor:
        predecessor.setattr(roles, "ASTRA_DEFAULT_MODEL", "gpt-6-astra")
        _install_profiles(home, "luna-only")
    astra = home / "agents" / "thaliris-focused-implementer-xhigh.toml"
    assert b'model = "gpt-6-astra"' in astra.read_bytes()
    assert task_authority.check(root)["contract"]["execution_constraint"] == "luna-only"
    assert lifecycle.handle_hook(root, "PreToolUse", luna_spawn()) == ""
    # The current release re-renders the profiles with gpt-6.3-astra.
    _install_profiles(home, "luna-only")
    assert b'model = "gpt-6.3-astra"' in astra.read_bytes()
    assert task_authority.check(root)["contract"]["execution_constraint"] == "luna-only"
    child = dict(session_id="root-session", turn_id="child-turn", agent_id="child",
                 agent_type=roles.get_codex_binding("implementer").native_profile, model="gpt-6-luna")
    lifecycle.handle_hook(root, "PostToolUse", {**luna_spawn(), "tool_response": {"agent_id": "child", "nickname": None}})
    assert lifecycle._record_subagent_start(root, child)


def test_receipt_owns_gpt_6_astra_profiles_and_upgrades_them(tmp_path, monkeypatch, pinned_test_thaliris):
    from tests.host_maintenance_test_support import authorized_host_install
    home = tmp_path / "host"
    monkeypatch.setenv("CODEX_HOME", str(home))
    with monkeypatch.context() as predecessor:
        predecessor.setattr(roles, "ASTRA_DEFAULT_MODEL", "gpt-6-astra")
        assert authorized_host_install(tmp_path, pinned_test_thaliris)["ok"]
    profile = home / "agents" / "thaliris-reasoning-specialist-astra-medium.toml"
    written = profile.read_bytes()
    assert b'model = "gpt-6-astra"' in written
    assert codex_adapter._agent_profile_state(written, profile.name, home=home) == "legacy"
    assert authorized_host_install(tmp_path, pinned_test_thaliris)["ok"]
    assert b'model = "gpt-6.3-astra"' in profile.read_bytes()
