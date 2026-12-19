"""Exercise Controller selection through real registration and lifecycle hooks."""
import json

import pytest

from thaliris import core
from thaliris_codex import codex_adapter, codex_app_server, dispatch, lifecycle, roles, task_authority
from tests.test_evidence_continuity_adapter import (
    evidence_task, _event, _identity, _opaque_request, _protected_evidence_bytes,
    _register_requirement, _spawn,
)
from tests.test_execution_constraint import constrained, spawn
from tests.test_parallel_dispatch import SESSION, bind, parallel, request as parallel_request
from tests.test_profile_compatibility import profile as write_profile
from tests.test_upgrade_continuity import _retire, old_code_write
from tests.test_native_spawn_identity import (
    CALL, CHILD, NAME, THREAD, TURN, NativeReader, activity, ledger,
)


TASTE_CASES = [("ideate", "reviewer"), ("creative", "focused-implementer"), ("critique", "reviewer")]


def register(root, selection, *, session="evidence-controller-session", **extra):
    source = root / "selection.json"
    source.write_text(json.dumps({"next_dispatch": {
        "candidate": "C1", "requirement_refs": ["R1"], **selection}, **extra}), encoding="utf-8")
    return codex_adapter.task_evidence_register(root, "controller", core._load_state(root)["revision"],
        str(source), lifecycle._identity_hash(session))


def updated(root, request):
    raw = lifecycle.handle_hook(root, "PreToolUse", request)
    return json.loads(raw)["hookSpecificOutput"]["updatedInput"] if raw else request["tool_input"]


@pytest.mark.parametrize("work,role", [
    ("screen", "investigator"), ("facts", "investigator"), ("reason", "reasoning-specialist"),
    ("operate", "implementer"), ("implement", "implementer"), ("design", "focused-implementer"), ("verify", "verifier"),
    ("review", "reviewer"), ("curate", "curator"), *TASTE_CASES,
])
def test_work_selects_exact_profile_and_consumes_one_selection(evidence_task, work, role):
    root, task_id = evidence_task
    result = register(root, {"work": work}, requirements=[{"id": "R1", "workchain_ref": "opaque"}])
    special = {"screen": ("gpt-6-luna", "high"), "operate": ("gpt-6.1-terra", "medium"),
               "verify": ("gpt-6.1-terra", "medium"),
               "facts": ("gpt-6.2-sol", "medium"),
               **{key: ("gpt-6.3-astra", "high") for key, _ in TASTE_CASES}}
    expected = special.get(work, roles.ROLE_MODEL_ROUTING_DEFAULTS[role])
    assert result["next_dispatch"] == {"work": work, "role": role, "expected_agent_type": "thaliris-" + role,
                                       "candidate": "C1", "requirement_refs": ["R1"]}
    hint = result["dispatch_hint"]
    assert hint["boundary"] and (hint["model"], hint["reasoning_effort"]) == expected
    distinctions = {
        "screen": ("supplied rule", "read-only batch", "`facts`"),
        "facts": ("cite evidence", "`screen`", "fixed-rule"),
        "implement": ("settled", "`design`", "`creative`"),
        "design": ("coupled engineering", "`implement`", "`creative`"),
        "creative": ("aesthetic judgment", "`design`"),
    }
    for term in distinctions.get(work, ()):
        assert term in hint["boundary"]
    assert hint["source"] == (f"{work}-default" if work in special else "role-default")
    assert ledger(root, task_id)["next_evidence_dispatch"]["work"] == work
    if work == "operate":
        assert "routine computer workflow" in hint["boundary"] and "allowed side effects" in hint["boundary"]
    if work == "verify":
        assert "prescribed objective checks" in hint["boundary"] and "Read only" in hint["boundary"]
    request = _opaque_request(role, message="operate screen design implement creative critique")
    route = updated(root, request)
    assert (route["model"], route["reasoning_effort"]) == expected
    state = ledger(root, task_id)
    assert "next_evidence_dispatch" not in state
    pending = state["pending_authorized_spawn"]
    assert pending["work"] == work
    assert pending["expected_route"] == {"model": expected[0], "reasoning_effort": expected[1]}
    handoff = core._load_state(root)["evidence_continuity"]["handoffs"][-1]
    assert handoff["id"] == pending["handoff_id"] and "work" not in handoff
    assert "spawn_efforts" not in state  # routed defaults are not evidence of usage


_REFS = {"candidate": "C1", "requirement_refs": ["R1"]}


@pytest.mark.parametrize("selection,repair", [
    (None, "object with work"),
    ({"work": "facts"}, "candidate and requirement_refs"),
    ({**_REFS, "role": "thaliris-implementer"}, "next_dispatch.work or a delegable role"),
    ({**_REFS, "work": "private-input"}, "controller-instructions --section routing"),
    ({**_REFS, "work": "design", "role": "implementer"}, "requires role=focused-implementer"),
    ({**_REFS, "work": "facts", "expected_agent_type": "private-input"},
     "Omit next_dispatch.expected_agent_type to use thaliris-investigator"),
    ({**_REFS, "work": "implement", "model": "private-input"}, "overrides from next_dispatch to spawn_agent"),
    ({**_REFS, "work": "implement", "private-input": True}, "Limit next_dispatch"),
])
def test_selection_errors_give_a_repair_without_echoing_untrusted_input(selection, repair):
    with pytest.raises(ValueError) as error:
        dispatch.resolve(selection)
    assert repair in str(error.value) and "private-input" not in str(error.value)


def test_rejected_replacements_are_atomic_and_cancellation_retains_work(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "facts", "role": "investigator"})
    before = _protected_evidence_bytes(root, task_id)
    for invalid in [
        *({"work": value, "role": "implementer"} for value in ("", "unknown", None, [], {}, 2)),
        {"work": "operate", "role": "verifier"},
        {"work": "operate", "expected_agent_type": "thaliris-focused-implementer"},
        {"work": "design", "role": "implementer"},
        {"work": "design", "expected_agent_type": "thaliris-implementer"},
        {"work": "design", "expected_agent_type": "thaliris-focused-implementer-astra-medium"},
        {"work": "ideate", "role": "focused-implementer"},
        {"work": "creative", "role": "implementer"},
        {"work": "critique", "role": "verifier"},
        {"work": "critique", "expected_agent_type": "thaliris-focused-implementer-xhigh"},
        {"work": "creative", "expected_agent_type": "gemini"},
        {"work": "critique", "model": "gemini"},
        {"work": "facts", "expected_agent_type": []},
        {"work": "reason", "model": "gpt-6-luna"},
    ]:
        with pytest.raises(ValueError):
            register(root, invalid, cancel_next_dispatch={"reason": "replacement"},
                     requirements=[{"id": "R2", "workchain_ref": "new"}])
        assert _protected_evidence_bytes(root, task_id) == before
    register(root, {"work": "design", "expected_agent_type": "thaliris-focused-implementer-xhigh"},
             cancel_next_dispatch={"reason": "replacement"})
    assert ledger(root, task_id)["evidence_dispatch_cancellations"][-1]["selection"]["work"] == "facts"
    assert lifecycle.handle_hook(root, "PreToolUse", _opaque_request("focused-implementer-xhigh")) == ""
    assert ledger(root, task_id)["pending_authorized_spawn"]["expected_route"]["reasoning_effort"] == "xhigh"


@pytest.mark.parametrize("effort", ["high", "xhigh", "max", "ultra", "persistent"])
def test_guarded_work_allows_high_and_stronger_efforts(effort):
    assert not dispatch.design_conflict("gpt-6.3-astra", effort)
    for work, _ in TASTE_CASES:
        assert not dispatch.route_conflict(work, "gpt-6.3-astra", effort)


def test_design_floor_rejects_downgrade_before_reserving_and_preserves_newer_model(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "design"})
    for override in ({"model": "gpt-6.2-astra"}, {"model": "gpt-6-luna"}, {"reasoning_effort": "medium"},
                     {"model_reasoning_effort": "low"}, {"thinking": "low"}):
        assert "DESIGN_ROUTE_CONFLICT" in lifecycle.handle_hook(
            root, "PreToolUse", _opaque_request("focused-implementer", **override))
        state = ledger(root, task_id)
        assert state["next_evidence_dispatch"]["work"] == "design" and state["pending_authorized_spawn"] is None
        assert not core._load_state(root)["evidence_continuity"]["handoffs"]
    route = updated(root, _opaque_request("focused-implementer", model="gpt-6.10-astra"))
    assert (route["model"], route["reasoning_effort"]) == ("gpt-6.10-astra", "high")


def test_creative_rejects_fixed_medium_before_replacing_selection(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "critique"})
    before = _protected_evidence_bytes(root, task_id)
    with pytest.raises(ValueError, match="TASTE_ROUTE_CONFLICT"):
        register(root, {"work": "creative", "expected_agent_type": "thaliris-focused-implementer-astra-medium"},
                 cancel_next_dispatch={"reason": "replacement"}, requirements=[{"id": "R2", "workchain_ref": "new"}])
    assert _protected_evidence_bytes(root, task_id) == before


@pytest.mark.parametrize("work,role", TASTE_CASES)
def test_taste_rejects_overrides_and_shadow_profiles_before_consuming_selection(evidence_task, work, role):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": work})
    before = _protected_evidence_bytes(root, task_id)

    def request(**overrides):
        return {**_opaque_request(role, **overrides), "tool_name": "collaborationspawn_agent", "tool_use_id": CALL}

    for override in [
        *({"model": model} for model in ("gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.2-astra",
                                         "gpt-6.4-astra", "gpt-6.3-astra-preview", "gpt-6.3-astra ", "gemini")),
        {"reasoning_effort": "medium"}, {"reasoning_effort": "unknown"}, {"thinking": "low"},
        {"reasoning_effort": "xhigh", "model_reasoning_effort": "medium"},
    ]:
        denial = lifecycle.handle_hook(root, "PreToolUse", request(**override))
        assert "TASTE_ROUTE_CONFLICT" in denial and "updatedInput" not in denial
        assert _protected_evidence_bytes(root, task_id) == before
    for override in ({"model": []}, {"reasoning_effort": " "}):
        assert "ROLE_MODEL_ARGUMENT_INVALID" in lifecycle.handle_hook(root, "PreToolUse", request(**override))
        assert _protected_evidence_bytes(root, task_id) == before
    for model, effort in [("gpt-6.4-astra", "high"), ("gpt-6.3-astra", "low")]:
        shadow = write_profile(root / ".codex" / "agents", "thaliris-" + role, model=model, effort=effort)
        assert "ROLE_PROFILE_BINDING_CONFLICT" in lifecycle.handle_hook(root, "PreToolUse", request())
        assert _protected_evidence_bytes(root, task_id) == before
        shadow.unlink()
    route = updated(root, request(model="gpt-6.3-astra"))
    assert (route["model"], route["reasoning_effort"]) == ("gpt-6.3-astra", "high")


@pytest.mark.parametrize("work,role", TASTE_CASES)
@pytest.mark.parametrize("explicit_model", [False, True])
def test_taste_survives_compaction_and_keeps_ordinary_role_permissions(
        evidence_task, monkeypatch, work, role, explicit_model):
    root, task_id = evidence_task
    # Simulate a later ordinary role upgrade. It must neither move nor disable the pin.
    monkeypatch.setitem(roles.ROLE_MODEL_ROUTING_DEFAULTS, role, ("gpt-6.4-astra", "high"))
    _register_requirement(root)
    assert register(root, {"work": work})["dispatch_hint"]["model"] == "gpt-6.3-astra"
    assert "ISOLATION_REQUIRED" in lifecycle.handle_hook(root, "PreToolUse", _opaque_request(role, fork_turns="all"))
    assert "DISPATCH_CONFLICT" in lifecycle.handle_hook(root, "PreToolUse", _opaque_request("implementer"))
    lifecycle.handle_hook(root, "SessionStart", _event(hook_event_name="SessionStart", cwd=str(root), source="compact"))
    assert ledger(root, task_id)["next_evidence_dispatch"]["work"] == work
    request = _opaque_request(role, reasoning_effort="xhigh", fork_context=False)
    del request["tool_input"]["fork_turns"]
    if explicit_model:
        request["tool_input"]["model"] = "gpt-6.3-astra"
    route = updated(root, request)
    assert (route["model"], route["reasoning_effort"]) == ("gpt-6.3-astra", "xhigh")
    assert ledger(root, task_id)["pending_authorized_spawn"]["expected_route"] == {
        "model": "gpt-6.3-astra", "reasoning_effort": "xhigh"}
    lifecycle.handle_hook(root, "PostToolUse", {**request, "tool_response": {"agent_id": "artist", "nickname": None}})
    child = _identity(role, "artist")
    assert lifecycle._record_subagent_start(root, child)
    assert ledger(root, task_id)["children"][-1]["work"] == work
    if work in {"ideate", "critique"}:
        assert "deny" in lifecycle.handle_hook(root, "PreToolUse", {
            **child, "tool_name": "Bash", "tool_input": {"command": "Set-Content src/file.py data"}})
    # Identical profile and matching prose do not make a later dispatch taste work.
    register(root, {"work": "design" if work == "creative" else "review"})
    following = updated(root, _opaque_request(role, message="ideate creative critique"))
    assert following["model"] == "gpt-6.4-astra"


def test_frozen_constraint_wins_and_design_cannot_silently_downgrade(constrained):
    root, home = constrained
    profile = home / "agents" / "thaliris-investigator.toml"
    profile.write_text(profile.read_text(encoding="utf-8").replace("gpt-6-luna", "gpt-7-luna")
                       .replace('model_reasoning_effort = "xhigh"', 'model_reasoning_effort = "max"'), encoding="utf-8")
    _register_requirement(root)
    task_id = core._load_state(root)["task_id"]
    before = _protected_evidence_bytes(root, task_id)
    with pytest.raises(ValueError, match="DESIGN_ROUTE_CONFLICT"):
        register(root, {"work": "design"}, session="root")
    assert _protected_evidence_bytes(root, task_id) == before
    for work, _ in TASTE_CASES:
        with pytest.raises(ValueError, match="TASTE_ROUTE_CONFLICT"):
            register(root, {"work": work}, session="root")
        assert _protected_evidence_bytes(root, task_id) == before
    hint = register(root, {"work": "screen"}, session="root")["dispatch_hint"]
    assert (hint["source"], hint["model"], hint["reasoning_effort"]) == ("luna-only", "gpt-7-luna", "max")
    assert "EXECUTION_CONSTRAINT" in lifecycle.handle_hook(root, "PreToolUse", spawn("investigator", reasoning_effort="high"))
    assert lifecycle.handle_hook(root, "PreToolUse", spawn("investigator")) == ""
    assert ledger(root, task_id)["pending_authorized_spawn"]["expected_route"] == {
        "model": "gpt-7-luna", "reasoning_effort": "max"}


@pytest.mark.parametrize("overrides,expected", [
    ({"model": "gpt-6.2-sol"}, ("gpt-6.2-sol", None)),
    ({"reasoning_effort": "medium"}, ("gpt-6-luna", "medium")),
    ({"model": "gpt-6.2-sol", "reasoning_effort": "xhigh"}, ("gpt-6.2-sol", "xhigh")),
])
def test_v1_screen_preserves_explicit_overrides(evidence_task, overrides, expected):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "screen"})
    request = _opaque_request("investigator", fork_context=False, **overrides)
    del request["tool_input"]["fork_turns"]
    route = updated(root, request)
    assert (route["model"], route.get("reasoning_effort")) == expected
    assert ledger(root, task_id)["pending_authorized_spawn"]["expected_route"] == {
        "model": expected[0], "reasoning_effort": expected[1]}


@pytest.mark.parametrize("overrides,expected", [
    ({"model": "gpt-6.2-sol"}, ("gpt-6.2-sol", None)),
    ({"reasoning_effort": "high"}, ("gpt-6.1-terra", "high")),
    ({"model": "gpt-6.2-sol", "reasoning_effort": "xhigh"}, ("gpt-6.2-sol", "xhigh")),
])
def test_operate_preserves_explicit_overrides(evidence_task, overrides, expected):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "operate"})
    route = updated(root, _opaque_request(**overrides))
    assert (route["model"], route.get("reasoning_effort")) == expected
    assert ledger(root, task_id)["pending_authorized_spawn"]["expected_route"] == {
        "model": expected[0], "reasoning_effort": expected[1]}


@pytest.mark.parametrize("work,role", [("verify", "verifier"), ("facts", "investigator")])
@pytest.mark.parametrize("escalate", [False, True])
def test_role_only_and_escalated_checks_use_sol_high(evidence_task, work, role, escalate):
    root, task_id = evidence_task
    _register_requirement(root)
    selection = {"work": work} if escalate else {"role": role}
    overrides = {"model": "gpt-6.2-sol", "reasoning_effort": "high"} if escalate else {}
    hint = register(root, selection)["dispatch_hint"]
    assert hint["source"] == (f"{work}-default" if escalate else "role-default")
    route = updated(root, _opaque_request(role, message=f"work={work}", **overrides))
    assert (route["model"], route["reasoning_effort"]) == ("gpt-6.2-sol", "high")
    pending = ledger(root, task_id)["pending_authorized_spawn"]
    if escalate:
        assert pending["work"] == work and pending["expected_route"] == overrides
    else:
        assert "work" not in pending and "expected_route" not in pending


@pytest.mark.parametrize("mode,denial", [
    ("controller-direct", "THALIRIS_CONTROLLER_DIRECT_TASK"), ("single-agent", "THALIRIS_SINGLE_AGENT_TASK"),
])
def test_operate_cannot_bypass_admitted_mode(evidence_task, mode, denial):
    root, task_id = evidence_task
    _register_requirement(root)
    anchor = task_authority.read(root)
    anchor["contract"]["execution_mode"] = mode
    task_authority.write(root, anchor)
    before = _protected_evidence_bytes(root, task_id)
    with pytest.raises(ValueError, match=denial):
        register(root, {"work": "operate"})
    assert _protected_evidence_bytes(root, task_id) == before
    assert denial in lifecycle.handle_hook(root, "PreToolUse", _opaque_request())


@pytest.mark.parametrize("work,role", [("operate", "implementer"), ("verify", "verifier")])
def test_terra_defaults_obey_frozen_binding(constrained, work, role):
    root, _ = constrained
    _register_requirement(root)
    hint = register(root, {"work": work}, session="root")["dispatch_hint"]
    assert (hint["source"], hint["model"], hint["reasoning_effort"]) == ("luna-only", "gpt-6-luna", "xhigh")
    assert "EXECUTION_CONSTRAINT" in lifecycle.handle_hook(root, "PreToolUse", spawn(role, model="gpt-6.1-terra"))
    assert lifecycle.handle_hook(root, "PreToolUse", spawn(role)) == ""
    assert ledger(root, core._load_state(root)["task_id"])["pending_authorized_spawn"]["expected_route"] == {
        "model": "gpt-6-luna", "reasoning_effort": "xhigh"}


@pytest.mark.parametrize("following", [{"work": "implement"}, {"role": "implementer"}, None])
def test_operate_survives_compaction_but_never_carries_over_to_same_profile(evidence_task, following):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "operate"})
    assert "ISOLATION_REQUIRED" in lifecycle.handle_hook(root, "PreToolUse", _opaque_request(fork_turns="all"))
    assert "DISPATCH_CONFLICT" in lifecycle.handle_hook(root, "PreToolUse", _opaque_request("verifier"))
    lifecycle.handle_hook(root, "SessionStart", _event(hook_event_name="SessionStart", cwd=str(root), source="compact"))
    assert ledger(root, task_id)["next_evidence_dispatch"]["work"] == "operate"
    request = _opaque_request(message="implement")
    route = updated(root, request)
    assert (route["model"], route["reasoning_effort"]) == ("gpt-6.1-terra", "medium")
    lifecycle.handle_hook(root, "PostToolUse", {**request, "tool_response": {"agent_id": "operator", "nickname": None}})
    assert lifecycle._record_subagent_start(root, _identity("implementer", "operator"))
    assert ledger(root, task_id)["children"][-1]["work"] == "operate"
    if following:
        register(root, following)
    route = updated(root, _opaque_request(message="operate an app"))
    assert (route["model"], route["reasoning_effort"]) == ("gpt-6.2-sol", "high")


@pytest.mark.parametrize("work", ["screen", "facts"])
def test_nested_scanner_and_wrong_top_level_target_never_take_work(evidence_task, work):
    root, task_id = evidence_task
    _register_requirement(root)
    parent, _ = _spawn(root, "implementer", "parent")
    register(root, {"work": work})
    assert "DISPATCH_CONFLICT" in lifecycle.handle_hook(root, "PreToolUse", _opaque_request("implementer"))
    nested = {**_opaque_request("investigator"), **parent}
    route = updated(root, nested)
    assert (route["model"], route["reasoning_effort"]) == roles.ROLE_MODEL_ROUTING_DEFAULTS["investigator"]
    state = ledger(root, task_id)
    assert state["next_evidence_dispatch"]["work"] == work
    assert "work" not in state["pending_authorized_spawn"]


@pytest.mark.parametrize("start_first,actual,status", [
    (False, "gpt-6-luna", "MATCH"), (True, "gpt-6.2-sol", "MISMATCH"), (False, None, "UNKNOWN"),
])
def test_v2_screen_observation_uses_reserved_route_without_granting_authority(
        evidence_task, monkeypatch, start_first, actual, status):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "screen"})
    request = {**_opaque_request("investigator"), "tool_name": "collaborationspawn_agent", "tool_use_id": CALL}
    assert updated(root, request)["model"] == "gpt-6-luna"
    reader = NativeReader([{"data": [activity(model=actual, reasoningEffort="high")]}])
    monkeypatch.setattr(codex_app_server, "_native_lifecycle_client", lambda _home: reader)
    # The fixture has synthetic session IDs. Use a real UUID only at the reader boundary.
    native = codex_app_server.native_spawn_identity
    monkeypatch.setattr(codex_app_server, "native_spawn_identity", lambda home, payload, name, **kwargs:
        native(home, {**payload, "session_id": THREAD, "turn_id": TURN}, name, **kwargs))
    child = _identity("investigator", CHILD)
    if start_first:
        lifecycle.handle_hook(root, "SubagentStart", child)
    lifecycle.handle_hook(root, "PostToolUse", {**request, "tool_response": {"task_name": NAME}})
    if not start_first:
        lifecycle.handle_hook(root, "SubagentStart", child)
    state = ledger(root, task_id)
    assert state["children"][-1]["work"] == "screen" and state["children"][-1]["managed"] is True
    seen = state["native_routing_observations"][-1]["routing"]
    assert seen["model"] == {"status": status, "observed": actual, "expected": "gpt-6-luna"}
    assert seen["reasoningEffort"]["status"] == "MATCH"
    assert "deny" in lifecycle.handle_hook(root, "PreToolUse", {
        **child, "tool_name": "Bash", "tool_input": {"command": "Set-Content src/file.py data"}})
    assert updated(root, _opaque_request("investigator", message="screen"))["model"] == roles.SOL_DEFAULT_MODEL


def test_screen_remains_readonly_with_named_write_stream_and_explicit_override(parallel):
    _register_requirement(parallel)
    register(parallel, {"work": "screen"}, session=SESSION)
    request = parallel_request("investigator", workstream="ws-a")
    assert lifecycle.handle_hook(parallel, "PreToolUse", request) == ""
    child = bind(parallel, request, "investigator", "screen-child")
    assert "READONLY_ACTOR" in lifecycle.handle_hook(parallel, "PreToolUse", {
        **child, "tool_name": "Bash", "tool_input": {"command": "Set-Content src/ws-a/file.py data"}})
    assert lifecycle.handle_hook(parallel, "PreToolUse", parallel_request(workstream="ws-a")) == ""


@pytest.mark.parametrize("work", ["design", "creative"])
def test_guarded_fixed_profile_requires_exact_compatible_file(evidence_task, managed_role_profile_home, work):
    root, task_id = evidence_task
    _register_requirement(root)
    name = "thaliris-focused-implementer-xhigh"
    hint = register(root, {"work": work, "expected_agent_type": name})["dispatch_hint"]
    assert (hint["model"], hint["reasoning_effort"], hint["source"]) == ("gpt-6.3-astra", "xhigh", "fixed-profile")
    request = _opaque_request("focused-implementer-xhigh")
    folder = managed_role_profile_home / "agents"
    path = folder / (name + ".toml")
    for model, effort in [("gpt-6-luna", "medium"), (None, None), ("gpt-6-luna", "xhigh"), ("gpt-6.4-astra", "xhigh"),
                          (roles.ASTRA_DEFAULT_MODEL, "medium"),
                          (roles.ASTRA_DEFAULT_MODEL, None), (None, "xhigh")]:
        if model or effort:
            write_profile(folder, name, model=model, effort=effort, filename=path.name)
        else:
            path.unlink()
        original = path.read_bytes() if path.exists() else None
        assert "ROLE_PROFILE_BINDING" in lifecycle.handle_hook(root, "PreToolUse", request)
        assert (path.read_bytes() if path.exists() else None) == original
        assert ledger(root, task_id)["next_evidence_dispatch"]["work"] == work
    write_profile(folder, name, model=roles.ASTRA_DEFAULT_MODEL, effort="xhigh", filename=path.name)
    shadow = write_profile(root / ".codex" / "agents", name, model="gpt-6-luna", effort="medium")
    assert "ROLE_PROFILE_BINDING" in lifecycle.handle_hook(root, "PreToolUse", request)
    shadow.unlink()
    assert "ROLE_MODEL_OVERRIDE" in lifecycle.handle_hook(
        root, "PreToolUse", _opaque_request("focused-implementer-xhigh", model="gpt-6-luna"))
    assert lifecycle.handle_hook(root, "PreToolUse", request) == ""
    assert ledger(root, task_id)["pending_authorized_spawn"]["expected_route"] == {
        "model": "gpt-6.3-astra", "reasoning_effort": "xhigh"}


@pytest.mark.parametrize("work,role", [("design", "focused-implementer"), *TASTE_CASES])
def test_flat_input_cannot_consume_work_when_defaults_cannot_be_returned(evidence_task, work, role):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": work})
    request = _event(tool_name="spawn_agent", agentType="thaliris-" + role,
                     fork_turns="none", message="Design the interaction")
    assert "deny" in lifecycle.handle_hook(root, "PreToolUse", request)
    assert ledger(root, task_id)["next_evidence_dispatch"]["work"] == work
    assert lifecycle.handle_hook(root, "PreToolUse", {
        **request, "model": roles.ASTRA_DEFAULT_MODEL, "reasoning_effort": "high"}) == ""


def test_unknown_persisted_role_with_work_blocks_only_that_reservation(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "facts"})
    request = _opaque_request("investigator")
    updated(root, request)
    lifecycle.handle_hook(root, "PostToolUse", {**request, "tool_response": {"agent_id": "old", "nickname": None}})
    old_code_write(root, lambda value: _retire(value, "retired-role", "thaliris-retired-role"))
    pending = ledger(root, task_id)["pending_authorized_spawn"]
    assert pending["role_resolution"] == "UNKNOWN" and pending["work"] == "facts"
    assert not lifecycle._record_subagent_start(root, _identity("investigator", "old"))
    path = lifecycle._lifecycle_path(root, task_id)
    lifecycle.task_dispose_dependency(root, pending["handoff_id"], core._load_state(root)["revision"],
        lifecycle.task_authority.digest(path), "retired role cannot run")
    assert ledger(root, task_id)["pending_authorized_spawn"] is None
