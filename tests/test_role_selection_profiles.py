"""Native selectors, mission boundaries and exact pre-selection upgrade witnesses."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tomllib
import types

import pytest

from tests.support.history import historical_profile_modes
from tests.host_maintenance_test_support import authorized_host_install, legacy_file_hashes
from thaliris_codex import codex_adapter as adapter, roles


@pytest.mark.parametrize("constraint", [None, "luna-only"])
def test_selector_exposes_the_deliverable_and_only_fixed_variants_promise_effort(constraint):
    signals = {
        "investigator": ("missing facts", "sources"),
        "curator": ("durable knowledge", "INDEX"),
        "reasoning-specialist": ("known facts", "testable plans", "proposed direction"),
        "implementer": ("settled design", "unresolved creative"),
        "focused-implementer": ("iterate", "layout", "animation", "coupled behavior"),
        "reviewer": ("challenge", "finished candidate", "Read only"),
        "verifier": ("specified", "compatibility checks", "Read only"),
    }
    descriptions = set()
    for name, (model, effort, role) in roles.agent_profiles(constraint).items():
        parsed = tomllib.loads(adapter._agent_profile(name[:-5], role, model, effort).decode())
        spec = roles.get_role(role)
        assert all(term in spec.purpose for term in signals[role])
        assert parsed["developer_instructions"] == roles.profile_instructions(role, name[:-5], model, effort)
        assert parsed["description"] not in descriptions
        descriptions.add(parsed["description"])
        purpose = spec.purpose
        if model is None or (model, effort) == ("gpt-6.3-astra", "xhigh"):
            if role == "reviewer":
                assert "work=ideate" in parsed["description"] and "work=critique" in parsed["description"]
            if role == "focused-implementer":
                assert "work=creative" in parsed["description"]
            purpose = roles.profile_spec(role, name[:-5], model, effort).purpose
            assert purpose.endswith(spec.purpose)
        if name == roles.get_codex_binding(role).profile_filename:
            assert parsed["description"] == purpose
            assert all(word not in spec.purpose.lower() for word in ("gpt-", "astra", "sol ", "luna"))
        else:
            assert roles.is_astra_model(model)
            assert parsed["description"] == f"Controller only. Fixed Astra {effort}. {purpose}"


def test_research_does_not_expand_an_execution_handoff_into_creative_production():
    ordinary = roles.get_role("implementer").instructions
    focused = roles.get_role("focused-implementer").instructions
    assert "creative direction or design remains open" in ordinary
    assert "evidence to Controller without changing roles" in ordinary
    assert "non-code artifacts" in focused
    assert "observable results" in focused and "rendered layouts and transitions in motion" in focused
    assert "narrow layout" not in focused
    examples = roles.demand_role_procedures()
    assert "main UI interaction, narrow layout and recovery from an error" in examples
    for binding in roles.iter_codex_bindings():
        if binding.allowed_delegation_targets:
            assert "Never select Astra" in roles.get_role(binding.role_id).instructions


def _git_blob(raw: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


@pytest.fixture(scope="module")
def predecessor():
    """Re-render ad0432a without importing current role definitions or a live Git checkout."""
    base = Path(__file__).parent / "fixtures/role-selection-predecessor"
    proof = json.loads((base / "provenance.json").read_text(encoding="utf-8"))
    assert proof["revision"] == "ad0432ab61e86e8cc18377553df55f3a7a5be014"
    source = (base / "roles.py.blob").read_bytes()
    renderer = (base / "profile_renderer.py.blob").read_bytes()
    assert _git_blob(source) == proof["roles_git_blob"]
    assert _git_blob((base / "role_procedures.md").read_bytes()) == proof["role_procedures_git_blob"]
    assert hashlib.sha256(renderer).hexdigest() == proof["renderer_sha256"]
    old = types.ModuleType("role_selection_predecessor")
    old.__file__ = str(base / "roles.py.blob")
    namespace = {"roles": old}
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(sys.modules, old.__name__, old)
        exec(compile(source, old.__file__, "exec"), old.__dict__)
        exec(compile(renderer, "profile_renderer.py.blob", "exec"), namespace)
        packs = namespace["_render_role_packs"]().encode()
        assert _git_blob(packs) == proof["role_packs_git_blob"]
        assert hashlib.sha256(packs).hexdigest() == proof["role_packs_sha256"]
        assert adapter._role_pack_state(packs) == "legacy"
        assert adapter._role_pack_state(packs + b"\nuser edit") == "user"
        assert proof["profiles"] == historical_profile_modes("ad0432ab")
        profiles = {}
        for constraint in (None, "luna-only"):
            previous = {
                name: namespace["_agent_profile"](name[:-5], role, model, effort)
                for name, (model, effort, role) in old.agent_profiles(constraint).items()
            }
            assert {name: hashlib.sha256(raw).hexdigest() for name, raw in previous.items()} == (
                proof["profiles"][constraint or "default"]
            )
            profiles[constraint] = previous
    return profiles


@pytest.mark.parametrize("constraint", [None, "luna-only"])
def test_exact_predecessor_migrates_without_claiming_edits_or_other_filenames(
    tmp_path, monkeypatch, pinned_test_thaliris, predecessor, constraint
):
    home = tmp_path / "test-host"
    monkeypatch.setenv("CODEX_HOME", str(home))
    agents = home / "agents"
    agents.mkdir(parents=True)
    previous = predecessor[constraint]
    assert previous.keys() == roles.agent_profiles(constraint).keys()
    for name, raw in previous.items():
        assert adapter._agent_profile_state(raw, name, constraint) == "legacy"
        assert adapter._agent_profile_state(raw + b"\n# user edit", name, constraint) == "user"
        other = next(key for key in previous if key != name)
        assert adapter._agent_profile_state(raw, other, constraint) == "user"
        (agents / name).write_bytes(raw)
    assert adapter._installed_execution_constraint() == constraint

    edited = "thaliris-implementer.toml"
    modified = previous[edited] + b"\n# user edit"
    (agents / edited).write_bytes(modified)
    guarded = authorized_host_install(
        tmp_path, pinned_test_thaliris, execution_constraint=constraint,
        _legacy_owned_bytes=legacy_file_hashes(home, [f"agents/{n}" for n in previous if n != edited]),
    )
    assert any(str(agents / edited) in item for item in guarded["manual_action_required"])
    assert {path.name: path.read_bytes() for path in agents.iterdir()} == {**previous, edited: modified}

    (agents / edited).write_bytes(previous[edited])
    result = authorized_host_install(
        tmp_path, pinned_test_thaliris, execution_constraint=constraint,
        _legacy_owned_bytes=legacy_file_hashes(home, [f"agents/{n}" for n in previous]),
    )
    assert result["ok"] and not result["manual_action_required"]
    for name, (model, effort, role) in roles.agent_profiles(constraint).items():
        assert (agents / name).read_bytes() == adapter._agent_profile(name[:-5], role, model, effort)
    assert adapter._installed_execution_constraint() == constraint


def test_incomplete_predecessor_luna_mapping_remains_a_conflict(tmp_path, monkeypatch, predecessor):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    agents = tmp_path / "agents"
    agents.mkdir()
    mixed = dict(predecessor["luna-only"])
    mixed["thaliris-reviewer.toml"] = predecessor[None]["thaliris-reviewer.toml"]
    for name, raw in mixed.items():
        (agents / name).write_bytes(raw)
    with pytest.raises(ValueError, match="EXECUTION_PROFILE_CONSTRAINT_MISMATCH"):
        adapter._installed_execution_constraint()
