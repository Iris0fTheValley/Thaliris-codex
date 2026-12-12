"""Mechanical defaults must preserve the selected actor, references and CAS."""
import copy
import json
import shlex

import pytest

from thaliris import core, recovery
from thaliris_codex import cli, codex_adapter, lifecycle, observation_transport, roles
from tests.test_evidence_continuity_adapter import (
    evidence_task, _event, _observation, _opaque_request, _protected_evidence_bytes,
    _register_requirement, _selected_message, _spawn,
)
from tests.test_observation_shell_transport import _literal, _request, _route


def _source(locator):
    return {"kind": "local", "locator": locator, "summary": "exact source"}


def _inline(root, actor, operation, body, shell, extra=""):
    literal = _literal(json.dumps(body, ensure_ascii=False), shell)
    option = observation_transport.INLINE_OPTIONS[operation]
    task = "" if "agent_id" in actor else "--task-id " + core._load_state(root)["task_id"] + " "
    command = f'thaliris --root "{root}" {task}{operation} {extra}{option}={literal}'
    updated = _route(root, {**_request(actor, command, shell), "readonly": "agent_id" in actor})
    assert option + "=utf8-base64:" in updated and "apply_patch" not in updated
    assert cli.main(shlex.split(updated)[1:]) == 0


@pytest.mark.parametrize("shell", ["powershell", "bash"])
def test_omitted_ids_and_refs_through_bound_hook(evidence_task, capsys, shell):
    root, _ = evidence_task
    _register_requirement(root)
    child, handoff = _spawn(root, "reviewer", "bound", marker=_selected_message())
    body = {"text": "Native's 雪 > 'data' $(x) apply_patch",
            "sources": [_source("first.md"), {**_source("second.md"), "id": "S2"}]}
    _inline(root, child, "task-observe", body, shell)
    identifier, = json.loads(capsys.readouterr().out)["appended"]
    observation = core.task_get(root, identifier)["object"]
    assert observation["native_actor"] == lifecycle._identity_hash("bound")
    assert observation["text"] == body["text"]
    first, second = observation["source_refs"]
    assert second == handoff + ".S2"
    assert all(key.startswith(handoff + ".") and len(key) <= 64 for key in (identifier, first))
    assert [core.task_get(root, key)["object"]["locator"] for key in (first, second)] == ["first.md", "second.md"]


def test_long_local_names_and_forward_refs_keep_external_sources(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    _, handoff = _spawn(root, "investigator", "bound", marker=_selected_message())
    actor = lifecycle._identity_hash("bound")
    codex_adapter.task_observe(root, None, handoff, actor, observation_json=json.dumps(_observation("seed")))
    external = handoff + ".S-seed"
    a, b = "source" * 20 + "a", "source" * 20 + "b"
    body = {"id": "obs" * 40, "text": "selected source", "source_refs": [external, a],
            "sources": [{**_source("one.md"), "id": a, "source_refs": [b, external]},
                        {**_source("two.md"), "id": b}]}
    original = copy.deepcopy(body)
    projection = codex_adapter.namespaced_observation(handoff, body)
    assert original == body
    assert codex_adapter.namespaced_observation(handoff, projection) == projection
    assert codex_adapter.namespaced_observation(handoff, {**body, "id": handoff + "." + body["id"]}) == projection
    result = codex_adapter.task_observe(root, None, handoff, actor, observation_json=json.dumps(body))
    assert result["appended"] == [projection["id"]]
    stored = core.task_get(root, projection["id"])["object"]
    first, second = [source["id"] for source in projection["sources"]]
    assert len({first, second, projection["id"]}) == 3
    assert stored["source_refs"] == [external, first]
    assert core.task_get(root, first)["object"]["source_refs"] == [second, external]
    assert core.task_get(root, second)["object"]["locator"] == "two.md"
    before = _protected_evidence_bytes(root, task_id)
    with pytest.raises(ValueError):
        codex_adapter.task_observe(root, None, handoff, actor, observation_json=json.dumps(body))
    assert _protected_evidence_bytes(root, task_id) == before


def test_invalid_explicit_ids_refs_and_bindings_stay_atomic(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    _, handoff = _spawn(root, "investigator", "bound", marker=_selected_message())
    before = _protected_evidence_bytes(root, task_id)
    body = {"text": "local fact", "sources": [{**_source("one.md"), "id": "S"}]}
    pending = recovery.inbox_pending(root, task_id)
    for changes in ({"id": None}, {"id": ""}, {"id": "S"}, {"source_refs": []}, {"source_refs": ["missing"]},
                    {"sources": [_source("one.md")], "source_refs": ["guess"]},
                    {"sources": [*body["sources"], {**_source("two.md"), "id": handoff + ".S"}]},
                    {"sources": [{**_source("one.md"), "id": 42}]},
                    {"sources": [{**_source("one.md"), "source_refs": ["missing"]}]},
                    {"candidate": "different"}, {"native_actor": "0" * 64}, {"producer": "controller"}):
        with pytest.raises(ValueError):
            codex_adapter.task_observe(root, None, handoff, lifecycle._identity_hash("bound"),
                                       observation_json=json.dumps({**body, **changes}))
    with pytest.raises(ValueError):
        codex_adapter.task_observe(root, None, handoff, lifecycle._identity_hash("wrong"), observation_json=json.dumps(body))
    assert _protected_evidence_bytes(root, task_id) == before
    assert recovery.inbox_pending(root, task_id) == pending


def test_default_profile_registration_retains_owner_revision_and_exact_spawn(evidence_task, capsys):
    root, task_id = evidence_task
    _register_requirement(root)
    revision = core._load_state(root)["revision"]
    selection = {"role": "investigator", "candidate": "C4", "requirement_refs": ["R1"]}
    source = root / "selection.json"
    owner = lifecycle._identity_hash("evidence-controller-session")
    before = _protected_evidence_bytes(root, task_id)
    for changes, base, actor in (({}, revision - 1, owner), ({}, revision, "0" * 64),
                                 ({"expected_agent_type": None}, revision, owner),
                                 ({"expected_agent_type": "thaliris-reviewer"}, revision, owner),
                                 ({"role": "controller"}, revision, owner)):
        source.write_text(json.dumps({"next_dispatch": {**selection, **changes}}), encoding="utf-8")
        with pytest.raises(ValueError):
            codex_adapter.task_evidence_register(root, "controller", base, str(source), actor)
        assert _protected_evidence_bytes(root, task_id) == before
    _inline(root, _event(), "task-evidence-register", {"next_dispatch": selection}, "powershell",
            f"--role controller --base-revision {revision} ")
    profile = roles.get_codex_binding("investigator").native_profile
    assert json.loads(capsys.readouterr().out)["next_dispatch"] == {**selection, "expected_agent_type": profile}
    assert "deny" in lifecycle.handle_hook(root, "PreToolUse", _opaque_request("reviewer"))
    assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", _opaque_request("investigator"))


@pytest.mark.parametrize("tail", ["; Write-Output bad", " | cat", " --json '{}'", " --json='{}'", " $(x)"])
def test_transport_refuses_compound_or_duplicate_json(tail):
    command = "--json='{}'" + tail
    assert observation_transport.literal_object_argument(command, powershell=True, option="--json") is None
