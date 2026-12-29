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

from thaliris_codex import codex_adapter as adapter, codex_bootstrap, controller_instructions, dispatch, roles
from tests.support.history import historical_blob, historical_profile_modes, historical_profiles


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
    assert len(controller_instructions.resident(runner).encode()) <= 2614
    assert len(json.dumps(resident, ensure_ascii=False).encode()) - 2 <= 2880
    # The runner path belongs to the detailed procedures, even when it needs shell quoting.
    long_runner = controller_instructions.runner_command(Path("长路径/'quoted' " * 500), platform="nt")
    delivery = controller_instructions.guidance_delivery_fields(long_runner)
    assert delivery["controller_guidance_delivery"] == "INCLUDED"
    assert delivery["controller_guidance"] == resident
    assert delivery["controller_guidance_next_command"] is None
    assert "Default native model/effort" not in resident
    assert "Default native model/effort" in controller_instructions.render(section="routing")
    assert roles.ASTRA_DEFAULT_MODEL in resident
    concepts(resident, ("Controller-direct", "auxiliaries only", "adaptive all roles", "single-agent none"),
             ("Astra defaults", "explicit task approval", "matching standing user preference",
              "frozen constraints"), ("task-evidence-register", "task-judge", "execution risk"))
    for name in ("routing", "handoff", "durable", "identity", "diagnosis", "task-recovery"):
        assert controller_instructions.render(runner, section=name).strip() not in resident
    concepts(resident, ("verify user paths", "open decisions", "acceptance"),
             ("implementers adapt real inputs", "write/run tests", "leave methods open"),
             ("scope", "invariants", "acceptance", "sources", "gaps", "checks"),
             ("send exact candidate and requirement_refs", "managed --root", "declared IDs"),
             ("visible output", "adverse evidence per criterion", "candidate", "repair in scope"))
    # Low-frequency operational detail stays available without prescribing routine methods.
    concepts(controller_instructions.render(section="routing"),
             ("precise spot-checks", "delegated", "local testing", "working set", "fresh isolation"),
             ("readonly", "isolation", "frozen constraints", "selected facts"))
    concepts(controller_instructions.render(section="handoff"),
             ("selected local goal", "acceptance", "confirmed facts", "source locations", "keep raw history out"),
             ("exact selected requirement_refs", "managed --root", "declared check IDs"),
             ("live Host", "maintenance authority"))
    concepts(controller_instructions.render(section="completion"),
             ("ordinary local diagnosis", "reversible repair", "smallest meaningful check", "exact rule or error"),
             ("criteria", "product completion", "evidence", "none alone determines product completion"))
    start = resident.split("## Start", 1)[1].split("## Route", 1)[0]
    assert start.index("Run alone via Hook") < start.index("task-start")
    assert "--root '<repo>' task-start '<goal>' --authority-json '<compact JSON object>'" in start
    assert "--session-id" not in start and "--authority-contract" not in start
    assert "human_instruction, boundary, invariants, acceptance." in start
    assert "Omit execution_mode (default delegated) unless the user explicitly chooses" in start
    assert start.count("execution_mode") == 1
    startup = normalized(controller_instructions.render(section="startup"))
    assert startup.index("--authority-json") < startup.index("--session-id") < startup.index("--authority-contract")
    concepts(startup, ("managed hook", "current session", "long contracts", "separate tool call"),
             ("optional methods", "draft ideas", "frozen constraints"))
    assert "omit `execution_mode` for the delegated default on every new task" in startup
    assert "preserve the admitted mode on continuation" in startup
    route = controller_instructions.render(section="route")
    concepts(route, ("delegate whole outcomes where allowed", "implementers", "repair"),
             ("keep decisions", "user contact", "spot-check gaps only"),
             ("same scope", "active owner"))
    assert "Verify user paths and visible output" in resident
    concepts(controller_instructions.render(section="handoff"),
             ("delivered result", "critical user paths", "boundary cases", "unverified"),
             ("independent global decision", "wait for the needed unfinished child"),
             ("rechecking diff logs runtime", "duplicates work", "pending decision"),
             ("real inputs", "writes and runs the tests", "inspects the delivered result", "local defects"),
             ("read-only verifier", "existing results", "do not assign", "script", "interactive session"),
             ("observed result", "source", "counterexample", "raw logs local"))
    assert prompt("controller") == ""


def test_project_knowledge_precedes_admission_and_stays_selected():
    resident = codex_bootstrap.controller_guidance()
    assert resident.index("INDEX/design docs") < resident.index("task-start")
    concepts(resident, ("sources", "why", "counterevidence", "gaps"))
    durable = controller_instructions.render(section="durable")
    concepts(durable, ("thin maps", "empty or unrelated", "project handbooks", "measurements"),
             ("README", "DESIGN", "avoid corpus scans", "identity-get", "direction", "architecture"),
             ("reasons", "contrary evidence", "open questions", "source locations"),
             ("cannot grant authority", "only missing or potentially stale context"))


def test_tool_choices_follow_local_evidence_without_prescribing_a_process():
    concepts(controller_instructions.resident("runner"), ("unfamiliar", "tools", "examples"))
    durable = controller_instructions.render(section="durable")
    concepts(durable, ("relevant tools", "working invocation", "observed result", "limits"),
             ("proven local method", "default", "evidence applies", "better fit"),
             ("preferred", "fallback", "new evidence", "replacing earlier advice"))
    assert "routine work needs no comparison" in normalized(durable)
    for role in ("implementer", "focused-implementer"):
        concepts(prompt(role), ("unfamiliar work", "tools", "usage examples", "defaults"),
                 ("better fit", "within scope", "changed for the user"))
    operate = dispatch.boundary("implementer", "operate")
    concepts(operate, ("browser tab", "app window", "when sufficient"),
             ("whole-device input only when needed", "minimize disruption"))
    assert "whole-device input" not in prompt("implementer")
    assert "whole-device input" not in dispatch.boundary("implementer", "implement")


def test_resident_start_fields_admit_delegated_and_preserve_user_choice(tmp_path, monkeypatch):
    from thaliris_codex import cli, lifecycle, task_authority

    start = controller_instructions.render(section="start")
    keys = re.search(r"UTF-8 JSON (.+)\.", start).group(1).split(", ")
    binary = tmp_path / "Program Files" / "thaliris-run.cmd"
    binary.parent.mkdir()
    binary.touch()
    monkeypatch.setattr(lifecycle, "_trusted_installed_runner", lambda trusted: binary)
    runner = controller_instructions.runner_command(binary, platform="nt")
    startup = controller_instructions.render(runner, section="startup")
    example = next(line for line in startup.splitlines() if line.startswith(runner + " --root"))
    assert example.replace(runner, "& '<installed thaliris-run.cmd>'") in Path(
        "docs/thaliris-task-authority.md").read_text(encoding="utf-8")
    command = example.replace("<repo>", str(tmp_path).replace("'", "''"))
    request = {"tool_name": "exec_command", "tool_input": {"cmd": command, "shell": "powershell"}}
    routed = lifecycle._inline_observation_transport(request)
    assert routed is not None
    encoded = routed["tool_input"]["cmd"].split(" --authority-json ")[1]
    with cli._input_path(encoded, None) as path:
        contract = json.loads(Path(path).read_text(encoding="utf-8"))
        assert set(contract) == set(keys)
        assert task_authority.contract(path) == {**contract, "execution_mode": "delegated"}
    source = tmp_path / "authority.json"
    source.write_text(json.dumps(contract), encoding="utf-8")
    assert task_authority.contract(str(source))["execution_mode"] == "delegated"
    for mode in ("single-agent", "controller-direct", "adaptive", "delegated"):
        source.write_text(json.dumps({**contract, "execution_mode": mode}), encoding="utf-8")
        assert task_authority.contract(str(source))["execution_mode"] == mode


def test_each_dispatch_selects_a_deliverable_and_uses_the_registered_route():
    resident = controller_instructions.resident("runner")
    routing = controller_instructions.render(section="routing")
    concepts(resident, ("reassess", "each dispatch", "supplement", "phase", "quality change", "after compaction",
                        "same scope", "active owner", "next_dispatch.work"))
    assert 'fork_turns="none"' in resident and 'fork_context=false' in resident
    concepts(resident, ("Hook defaults", "omit both", "model", "reasoning_effort"),
             ("screen fixed-rule read-only batch", "facts discovery", "reason synthesis"),
             ("operate routine computer use", "implement settled edits", "design coupled engineering"),
             ("verify read-only checks", "review technical challenge", "curate knowledge"),
             ("creative create", "critique choose/rate", "available user-authorized external Gemini"))
    assert "expected_agent_type" in resident
    assert "no quota, fixed sequence, keyword or size heuristic" in routing
    assert "cost preference ends with that dispatch" in routing
    assert "the same goal, role and decision boundary hold" in routing
    assert "Leave `next_dispatch` alone for these updates" in routing
    assert "after compaction or recovery" in routing
    assert "research synthesis" in routing
    assert "`role` alone" in routing and "If both are present they must agree" in routing
    rows = [line.split(" | ") for line in routing.splitlines() if line.startswith("| `")]
    assert len(rows) == len(dispatch.WORK_ROLES) == 12
    for cells, (work, role) in zip(rows, dispatch.WORK_ROLES.items()):
        assert cells[:2] == [f"| `{work}`", f"`{role}`"]
        assert cells[2] == dispatch.boundary(role, work)
        default = "/".join(dispatch.defaults(role, work))
        assert cells[3] == default + " |"
        # The short list names each copyable work key once. The full table
        # above and expected_agent_type supply the exact corresponding role.
        assert any(f"`{work}` " in line and default in line for line in resident.splitlines()), work
        assert resident.count(f"`{work}`") == 1
    concepts(routing, ("whole independent workflow", "reading an app screen", "known page flow",
                       "goal", "target tab or window", "allowed side effects", "one operator per surface"),
             ("Controller interaction", "signed-in session", "no extra permissions"),
             ("specified automation script", "read-only check", "expected retries"),
             ("follow-ups", "tool-required documentation recovery", "thread per click", "full tool output"),
             ("distinct risk", "independent blind judgments"))
    selection = json.loads(re.search(r'`({"requirements":.*"next_dispatch":.*})`', routing).group(1))
    assert dispatch.resolve(selection["next_dispatch"])["role"] == "investigator"
    assert selection["next_dispatch"]["work"] == "facts"


@pytest.mark.parametrize("name", ["README.md", "README.en.md", "adapter/codex/README.md"])
def test_readme_defaults_match_dispatch(name):
    table = Path(name).read_text(encoding="utf-8").split("| `next_dispatch.work` |", 1)[1].split("\n\n", 1)[0]
    rows = {line.split("`")[1]: line.split("|")[-2] for line in table.splitlines() if line.startswith("| `")}
    assert rows.keys() == dispatch.WORK_ROLES.keys()
    for work, role in dispatch.WORK_ROLES.items():
        model, effort = dispatch.defaults(role, work)
        assert model in rows[work] and re.search(rf"\b{effort}\b", rows[work]), work


def test_resident_groups_follow_each_dispatch_default(monkeypatch):
    monkeypatch.setitem(dispatch._WORK_DEFAULTS, "verify", ("gpt-test", "low"))
    monkeypatch.setitem(roles.ROLE_MODEL_ROUTING_DEFAULTS, "curator", ("gpt-test", "medium"))
    resident = controller_instructions.resident("runner")
    assert "- gpt-test/low `verify` prescribed read-only checks" in resident
    assert "- gpt-6.1-terra/medium `operate` routine computer use\n" in resident
    assert "- gpt-test/medium `curate` knowledge" in resident


def test_verification_escalation_and_effort_choice_preserve_quality():
    route = controller_instructions.render(section="route")
    concepts(route, ("prescribed read-only checks", "complex checks Sol/high", "technical judgment review"),
             ("routine reason/review Astra/medium", "reassess effort", "reserve xhigh", "specific risks"))
    routing = normalized(controller_instructions.render(section="routing"))
    assert 'pass `{"model":"gpt-6.2-sol","reasoning_effort":"high"}` on the fresh spawn' in routing
    assert "keep at least high for security, concurrency or ambiguous root causes" in routing
    assert "smallest relevant inputs, including counterevidence" in routing
    assert "avoid carrying `xhigh` across assignments or phases" in routing
    assert "bounded `curate`, consider sol at medium" in routing
    assert "complex discovery, keep `facts` and explicitly select sol/high" in routing


def test_taste_is_limited_to_qualified_creation_selection_and_review():
    resident = controller_instructions.resident("runner")
    assert "Send work=<key>" in resident
    assert ("exact gpt-6.3-astra/high+ `ideate` concepts, "
            "`creative` create, `critique` choose/rate") in resident
    for layer in (resident, adapter._global_agents_block().decode()):
        cue = normalized(layer)
        assert all(f"`{work}`" in cue for work in ("ideate", "creative", "critique"))
        assert "available user-authorized external gemini" in cue
        assert "others may measure, never rate" in cue
    routing = normalized(controller_instructions.render(section="routing"))
    assert "`work=ideate`, `work=creative` or `work=critique` in the brief outside the `thaliris-evidence` json" in routing
    assert "never append taste work to a technical handoff" in routing
    assert "discard judgments from conflicting or unverified routes" in routing
    assert "all three require exactly `gpt-6.3-astra` at `high` or above" in routing
    assert "no other model may recommend, rank or score on taste" in routing
    assert "sole external alternative is gemini when the user permits it and it is actually available" in routing
    assert "a technical review of an artistic artifact stays technical" in routing
    assert "never use a generic review, role-only dispatch or a cost override" in routing
    assert "a native gemini profile" in routing and "thaliris_taste_route_conflict" in routing
    assert "work without creative or aesthetic judgment" in controller_instructions.render(section="handoff")


def test_creative_workflow_is_on_demand_and_respects_delegated_decisions():
    resident = controller_instructions.resident("runner")
    workflow = controller_instructions.render(section="creative-workflow")
    assert "--section creative-workflow" in resident
    assert "runner controller-instructions --section creative-workflow" in controller_instructions.index("runner")
    assert workflow.strip() not in resident and workflow.strip() not in adapter._global_agents_block().decode()
    concepts(workflow, ("ideate", "read-only", "structure", "viewpoint", "cheap test", "timeout"),
             ("creative", "prototype", "medium", "intended pace", "motion", "timing"),
             ("critique", "actual candidate", "intended effect", "access gaps"),
             ("reserved decisions", "delegated choices", "without adding an approval step"),
             ("exactly gpt-6.3-astra", "high or above", "user-authorized external Gemini"))
    assert "Arrival order never selects a winner" in workflow
    assert "A still cannot establish motion or timing" in workflow
    concepts(workflow, ("complete draft", "full deliverable", "same creative owner"),
             ("user-confirmed facts", "observations", "references", "guesses"),
             ("premise", "execution", "rethink", "recheck", "revised whole"))


def test_methods_stay_open_and_the_user_outcome_can_expose_a_green_check_gap():
    resident = controller_instructions.resident("runner")
    concepts(resident, ("leave methods open", "verify user paths", "full user goal"))
    routing = controller_instructions.render(section="routing")
    concepts(routing, ("original request", "registered criteria", "every check passed"),
             ("actual output", "reopen the export", "reader", "repair", "recheck within scope"))
    handoff = controller_instructions.render(section="handoff")
    concepts(handoff, ("hard invariants", "decisions the user reserved", "choices the owner can revisit"))
    workflow = normalized(controller_instructions.render(section="creative-workflow"))
    concepts(workflow, ("optional external ideation", "permitted context", "intent", "audience",
                        "concrete context", "tensions", "what must stay", "what can change"))
    assert "default to one round. follow up only when a gap could change the decision" in workflow
    assert "no fixed count or comparison format" in workflow


def test_first_impression_is_conditional_and_precedes_disclosure():
    workflow = normalized(controller_instructions.render(section="creative-workflow"))
    ordinary, first = workflow.split("only when first impressions matter", 1)
    assert "actual candidate and normally the brief" in ordinary
    concepts(first, ("fresh context", "audience", "neutral", "task name", "paths", "handoff"),
             ("withhold intent", "suspected faults", "prior opinions"),
             ("preserve safety", "permissions", "required bindings", "informed"),
             ("attention", "understanding", "real audiences"))
    assert "share the brief for comparison only after receiving the first response" in first
    for section in ("routing", "handoff"):
        guidance = controller_instructions.render(section=section)
        assert "first impression" in guidance and "--section creative-workflow" in guidance


def test_cost_comparison_keeps_the_work_and_overrides_only_native_settings(tmp_path, managed_role_profile_home):
    from thaliris_codex import lifecycle

    route = controller_instructions.render(section="route")
    concepts(route, ("equal quality", "total cost", "rounds", "handoffs", "checks", "rework",
                     "uncached input", "paid cache reads", "output including reasoning"),
             ("authorized overrides", "keep role", "model", "reasoning_effort", "spawn"))
    routing = controller_instructions.render(section="routing")
    comparison = routing.split("### Compare the remaining cost", 1)[1].split("### ", 1)[0]
    concepts(comparison, ("explicit choices", "authority", "capability", "design minimum",
                          "acceptance criteria first", "same quality", "expected total cost"),
             ("own token use", "Astra at medium", "Sol at max", "task limits",
              "warm context", "rough comparison", "Standard credits", "plan allowances", "API prices"),
             ("settled edit", "little uncached input", "cheaper than Sol", "ordinary Implementer"),
             ("large cold read", "facts", "Sol can cost less", "huge cached prefix", "outweigh"))
    overrides = json.loads(re.search(r'`({"model":.*})`', comparison).group(1))
    assert overrides == {"model": roles.ASTRA_DEFAULT_MODEL, "reasoning_effort": "high"}
    selection = {"work": "implement", "candidate": "C1", "requirement_refs": ["R1"]}
    profile = dispatch.resolve(selection)["expected_agent_type"]
    assert profile == "thaliris-implementer"
    with pytest.raises(ValueError):
        dispatch.resolve({**selection, **overrides})
    # Replay the example against isolated ordinary profiles. An explicit pair
    # passes through unchanged while the same role without it defaults to Sol.
    request = {"tool_name": "spawn_agent", "tool_input": {"agent_type": profile, "fork_turns": "none"}}
    decision, defaults = lifecycle._ordinary_native_role_routing(tmp_path, request, work="implement")
    assert decision == "" and defaults["model"] == roles.SOL_DEFAULT_MODEL
    request["tool_input"].update(overrides)
    assert lifecycle._ordinary_native_role_routing(tmp_path, request, work="implement") == ("", None)


def test_astra_authority_and_native_defaults_are_separate_decisions():
    routing = normalized(controller_instructions.render(section="routing"))
    for rule in (
        "explicit user-set standing role/model preference applicable to this task or explicit approval for this task",
        "only the user sets this preference", "never infer it from an earlier batch, persistent mode, budget",
        "without authorization choose a permitted model", "known children cannot choose any astra-family model",
        "native codex normally inherits omitted settings", "pretooluse supplies defaults through `updatedinput`",
        "dispatch_hint", "unknown for missing proof", "effort alone keeps that effort",
        "model alone normally preserves native inherited/default effort",
        "an allowed explicit astra model without effort gets high", "the frozen policy forbids astra",
    ):
        assert rule in routing


def test_runtime_ownership_has_one_normal_layer_per_concern():
    global_text = adapter._global_agents_block().decode()
    owner = normalized(global_text.split("### Owning Controller only")[1].split("### Shared work")[0])
    assert "omit `execution_mode` (default delegated) unless the user explicitly chooses" in owner
    concepts(owner, ("preserve admitted mode", "ownership and quality", "persistent mode"),
             ("delegate whole outcomes", "same-scope work", "active owner"),
             ("necessary interaction", "spot-checks", "frozen constraints"))
    concepts(owner, ("operate routine computer use", "one operator per surface", "target and allowed effects"))
    concepts(global_text.split("### Shared work")[1], ("real inputs", "user-visible results", "repair and recheck"),
             ("decisive evidence", "sources", "gaps", "conflicts", "working sets private"))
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


def test_technical_design_reaches_every_focused_executor():
    resident = codex_bootstrap.controller_guidance()
    assert "Verify user paths and visible output" in resident
    assert "`facts` bounded discovery" in resident
    routing = controller_instructions.render(section="routing")
    assert "investigator separable bulk discovery" in normalized(routing)
    assert "independent cold reads" in routing and "warm prefix" in routing
    assert "Missing design docs alone require no new file" in routing
    for name, (model, effort, role) in roles.agent_profiles().items():
        native = tomllib.loads(adapter._agent_profile(name[:-5], role, model, effort).decode())
        text = native["developer_instructions"]
        if role in roles.EXTERNAL_RELAYS:
            concepts(text, ("assigned --root", "xhost-run --handoff", "No other tools"))
            assert "task-observe" not in text
            continue
        assert "Reserve task-observe for evidence needed early or beyond the block" in text
        assert "block alone can suffice" in text and "task-observe --text" not in text
        concepts(text, ("assigned --root", "never infer from cwd"))
        # A startup help probe is unnecessary for scoped read-only work.
        assert "Only for managed commands" in text and "--help" not in text
        assert "including `--help` when needed" in roles.demand_role_procedures()
        assert "separate tool call" in text and "no shell variables" in text
        if role == "focused-implementer":
            assert "separable bulk discovery" in text
            concepts(text, ("observable results", "compatibility", "rendered layouts", "transitions in motion"))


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
        assert round(len(value.encode()) * 0.18) <= 500
        assert execution_observation.INSTRUCTIONS.strip() not in value
        assert "Default native model/effort" not in value
        assert core.parse_claim_block(value)["status"] == ("missing" if role in roles.EXTERNAL_RELAYS else "present")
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
        ("frozen constraint", "report the conflict", "without silently downgrading"),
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
        ("after a complete first read", "compaction alone calls for no full replay",
         "does not authorize digest reuse from a summary"),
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
    assert proof["profiles"] == historical_profile_modes("5f80214")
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
    assert proof["profiles"] == historical_profile_modes("3f76c204")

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
        assert "at most 23 characters" in packs.decode()
        procedures = roles.demand_role_procedures()
        assert "at most 23 characters" not in procedures
        concepts(procedures, ("observation", "embedded source IDs", "source_refs", "selected references"),
                 ("task-observe", "task-verify", "FINAL", "UNKNOWN", "handoff"),
                 ("Controller", "Investigator", "Curator", "Reasoning Specialist", "Implementer",
                  "Focused Implementer", "Verifier", "Reviewer"))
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
    assert provenance["profiles"] == historical_profiles("6396e138/luna-only")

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
