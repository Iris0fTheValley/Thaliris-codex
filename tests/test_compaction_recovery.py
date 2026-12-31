"""Decision-boundary recovery and the independent Inbox through Codex Hooks."""

import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import uuid

import pytest

from thaliris import core, fulfillment, recovery
from thaliris_codex import cli, codex_adapter, lifecycle, recovery_context, roles, task_authority
from tests.test_evidence_continuity_adapter import (
    evidence_task, _event, _observation, _preselect, _register_requirement, _selected_message, _spawn,
)
from tests.test_verification_first_adapter import _claim, _claims, _complete, _packet, _run, _stop


OWNER = lifecycle._identity_hash("evidence-controller-session")


def write(root, name, body):
    file = root / name
    file.write_text(json.dumps(body), encoding="utf-8")
    return str(file)


def _dispatch(root, message, *, role="implementer"):
    model, effort = roles.ROLE_MODEL_ROUTING_DEFAULTS[role]
    return lifecycle.handle_hook(root, "PreToolUse", _event(tool_name="spawn_agent", tool_input={
        "agent_type": f"thaliris-{role}", "message": message, "fork_turns": "none",
        "model": model, "reasoning_effort": effort,
    }))


def _decision(raw):
    return json.loads(raw)["hookSpecificOutput"]["permissionDecisionReason"]


def _receipt(root, kind, name, details):
    path = Path(write(root, name, details))
    return {"kind": kind, "path": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _record(root, request_id, case_id, label, receipt):
    return codex_adapter.task_fulfillment(root, {
        "request_id": request_id, "case_id": case_id, "label": label,
        "criteria_version": "1", "status": "satisfied", "asset_sha": receipt["sha256"],
        "receipt_refs": [receipt], "reopen_reason": None,
    }, None, OWNER)["entry"]


def _marker(entry):
    return "\nthaliris-fulfillment: " + json.dumps({key: entry[key] for key in ("request_id", "case_id")})


@pytest.mark.parametrize(("mode", "instruction"), [
    ("delegated", "Delegate whole outcomes"),
    ("adaptive", "Prefer delegating substantial local work end to end. Direct execution and all roles allowed"),
    ("controller-direct", "Execute directly. Auxiliary roles only"),
    ("single-agent", "Execute directly without children"),
])
def test_compaction_preserves_admitted_mode_and_work_ownership(evidence_task, mode, instruction):
    root, _ = evidence_task
    anchor = task_authority.read(root)
    anchor["contract"]["execution_mode"] = mode
    task_authority.write(root, anchor)
    raw = lifecycle.handle_hook(root, "SessionStart", _event(
        hook_event_name="SessionStart", cwd=str(root), source="compact"))
    context, _ = _packet(raw)
    screen = context.split("Evidence Continuity", 1)[0]
    assert f"Preserve execution_mode={mode}. {instruction}" in screen
    assert "Persistent mode preserves ownership, constraints and quality" in screen
    assert task_authority.check(root)["contract"] == anchor["contract"]
    assert "gpt-6.3-astra high+" in screen and "user-authorized external Gemini" in screen
    assert "new, unreserved work only" in screen
    assert "--section creative-workflow" in screen
    if mode in ("delegated", "adaptive"):
        assert "`operate`" in screen and "one operator per surface" in screen
        assert "real inputs, test writing, execution, user-visible results and in-scope repairs" in screen
        assert "active implementation owner" in screen
        assert "ideate/creative/critique" in screen
    else:
        assert "`operate`" not in screen and "active implementation owner" not in screen
        assert "operate=implementer" not in screen and "creative=focused-implementer" not in screen
    if mode == "single-agent":
        assert "next_dispatch" not in screen and "handoff" not in screen
    else:
        assert "same-scope updates to the active handoff" in screen
        assert "necessary user interaction and targeted acceptance checks" in screen
        assert "Wait for needed unfinished children when no independent work remains" in screen
        assert "For new work only, select `next_dispatch.work` by open decisions and total cost at equal quality" in screen


def test_project_navigation_is_bounded_and_controller_only(evidence_task):
    root, _ = evidence_task
    for relative in (".agent-memory/INDEX.md", ".milestones/INDEX.md", "DESIGN.md", "README.md"):
        (root / relative).write_text("[PRIVATE](private-guide.md)", encoding="utf-8")
    for source in ("startup", "clear", "resume", "compact"):
        event = _event(source=source)
        raw = lifecycle.handle_hook(root, "SessionStart", event)
        context = json.loads(raw)["hookSpecificOutput"]["additionalContext"]
        for pointer in (".agent-memory/INDEX.md", ".milestones/INDEX.md", "AGENTS/README/DESIGN", "identity-get"):
            assert context.count(pointer) == 1
        assert "PRIVATE" not in context and "private-guide.md" not in context
        if source in ("resume", "compact"):
            assert "ACTIVE goal" in context and "reasons, contrary evidence" in context
            assert "only missing or stale context" in context
        else:
            assert len(context.encode()) < 1024
        for excluded in ({"agent_id": "child"}, {"agentType": "worker"}, {"readonly": True}, {"fenced": True}):
            result = lifecycle.handle_hook(root, "SessionStart", {**event, **excluded})
            assert "INDEX.md" not in result and "identity-get" not in result


def test_missing_mode_on_recovery_does_not_reapply_new_task_default(evidence_task):
    root, _ = evidence_task
    screen = recovery_context.recovery_first_screen(root, core._load_state(root), None)
    assert "Execution mode UNKNOWN" in screen
    assert "delegated" not in screen and "next_dispatch" not in screen
    assert "`creative`" not in screen and "`operate`" not in screen


def test_three_compactions_keep_nine_satisfied_entries_ahead_of_active_goal(evidence_task):
    """Replay exact audit boundaries against an explicit test-only Controller adoption."""
    root, task_id = evidence_task
    _register_requirement(root)
    audit = json.loads((Path(__file__).parent / "fixtures/session_audit_compaction_20261124.json").read_bytes())
    request = audit["request"]
    assert audit["historical_evidence"]["camera_historical_acceptance"].startswith("UNKNOWN")
    receipt = _receipt(root, "adoption", "fixture-adoption.json", {
        "test_only": True, "controller_disposition": "satisfied", "accepted_cases": request["cases"],
    })
    entries = [_record(root, request["item_id"], item["case_id"], item["label"], receipt) for item in request["cases"]]
    revision = core._load_state(root)["revision"]
    assert [event["ordinal"] for event in audit["compactions"]] == [55455, 57420, 59476]
    assert len(entries) == 9
    for event in audit["compactions"]:
        # The Hook ABI represents the boundary via source=compact. It carries
        # neither rollout ordinal nor ContextCompaction item identity.
        raw = lifecycle.handle_hook(root, "SessionStart", {"session_id": "evidence-controller-session", "cwd": str(root),
            "hook_event_name": "SessionStart", "source": "compact", "model": "gpt-6.2-sol",
            "permission_mode": "default", "transcript_path": None})
        context, packet = _packet(raw)
        fulfilled, goal = context.split("ACTIVE goal", 1)
        assert fulfilled.startswith("Fulfilled one-time requests")
        assert all(f"{item['case_id']} (1) {item['label']}" in fulfilled for item in entries), event
        assert "For new work only, select `next_dispatch.work` by open decisions and total cost at equal quality" in goal
        assert "same-scope updates to the active handoff" in goal
        assert "explicit approval" in goal and "critique=reviewer" in goal
        assert "After a complete bootstrap read, fetch only missing guidance" in goal
        assert "controller-instructions --section route" in goal and "full `--resident` frame for uncertain or clipped delivery" in goal
        assert "THALIRIS CONTROLLER GUIDANCE BEGIN" not in goal
        assert "selected evidence continuity" in goal and packet["task_revision"] == revision
        for item in entries:
            assert "THALIRIS_FULFILLMENT_SATISFIED" in _decision(_dispatch(root, _selected_message() + _marker(item)))
        assert lifecycle.handle_hook(root, "PostToolUse", _event(tool_name="Bash", tool_response="ordinary result")) == ""
    assert sorted(entries, key=lambda item: item["case_id"]) == fulfillment.entries(root)
    assert recovery.inbox_pending(root, task_id) == []
    assert core._load_state(root)["status"] == "ACTIVE"


def test_fulfillment_cli_uses_hook_identity_and_control_state_guard(evidence_task, capsys):
    root, task_id = evidence_task
    receipt = _receipt(root, "adoption", "accepted.json", {"asset": "guide", "adopted": True})
    source = write(root, "entry.json", {"request_id": "fix-guide", "case_id": "heading", "label": "Guide heading",
        "criteria_version": "1", "status": "satisfied", "asset_sha": receipt["sha256"],
        "receipt_refs": [receipt], "reopen_reason": None})
    command = f'thaliris --root "{root}" task-fulfillment --input "{source}"'
    raw = lifecycle.handle_hook(root, "PreToolUse", _event(tool_name="Bash", tool_input={"command": command}))
    updated = json.loads(raw)["hookSpecificOutput"]["updatedInput"]["command"]
    args = [token.strip("\"'") for token in shlex.split(updated, posix=False)]
    assert args[args.index("--task-id") + 1] == task_id
    assert args[args.index("--controller-session-id-hash") + 1] == OWNER
    assert cli.main(args[1:]) == 0
    assert json.loads(capsys.readouterr().out)["entry"]["status"] == "satisfied"

    destination = fulfillment._path(root, "fix-guide", "heading")
    edit = f'Set-Content -LiteralPath "{destination}" -Value replacement'
    denied = lifecycle.handle_hook(root, "PreToolUse", _event(tool_name="Bash", tool_input={"command": edit}))
    assert "THALIRIS_CONTROL_STATE_DIRECT_WRITE" in _decision(denied)


def test_one_time_dispatch_uses_exact_case_and_opaque_preselection(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    receipt = _receipt(root, "adoption", "adoption.json", {"accepted": ["navigation", "links"]})
    first = _record(root, "doc-repair", "navigation", "Fix the header navigation", receipt)
    second = _record(root, "doc-repair", "links", "Repair the footer links", receipt)
    anchor = task_authority.check(root)
    before = recovery.inbox_pending(root, task_id)
    assert "THALIRIS_FULFILLMENT_SATISFIED" in _decision(_dispatch(root, _selected_message() + _marker(first)))
    assert recovery.inbox_pending(root, task_id) == before

    selection = {key: first[key] for key in ("request_id", "case_id")}
    _preselect(root, fulfillment=selection)
    assert "THALIRIS_FULFILLMENT_SATISFIED" in _decision(_dispatch(root, "opaque native message"))
    assert "THALIRIS_FULFILLMENT_CONFLICT" in _decision(_dispatch(root, _selected_message() + _marker(second)))
    ledger = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task_id), task_id)
    assert ledger["next_evidence_dispatch"]["fulfillment"] == selection
    assert lifecycle._pending_reservations(ledger) == []
    assert task_authority.check(root)["contract"] == anchor["contract"]

    first_body = {key: value for key, value in first.items() if key != "entry_sha256"}
    with pytest.raises(ValueError, match="evidenced reopening"):
        codex_adapter.task_fulfillment(root, {**first_body, "status": "open"}, first["entry_sha256"], OWNER)
    with pytest.raises(ValueError, match="substantive reason"):
        codex_adapter.task_fulfillment(root, {**first_body, "status": "reopened"}, first["entry_sha256"], OWNER)

    regression = _receipt(root, "regression", "regression.json", {"broken": "navigation"})
    result = codex_adapter.task_fulfillment(root, {**first_body, "status": "reopened", "reopen_reason": {
        "kind": "regression", "summary": "The adopted header links return 404 after the route change.", "evidence_ref": regression,
    }}, first["entry_sha256"], OWNER)["entry"]
    assert result["criteria_version"] == "1" and result["asset_sha"] == first["asset_sha"]
    assert fulfillment.get(root, second["request_id"], second["case_id"]) == second

    second_body = {key: value for key, value in second.items() if key != "entry_sha256"}
    criteria = _receipt(root, "criteria", "criteria.json", {"add": "external links open in the same tab"})
    rationale = {"kind": "new_criteria", "summary": "The human added a same-tab acceptance criterion.", "evidence_ref": criteria}
    with pytest.raises(ValueError, match="criteria version"):
        codex_adapter.task_fulfillment(root, {**second_body, "status": "reopened", "reopen_reason": rationale}, second["entry_sha256"], OWNER)
    second_new = codex_adapter.task_fulfillment(root, {**second_body, "status": "reopened", "criteria_version": "2",
        "reopen_reason": rationale}, second["entry_sha256"], OWNER)["entry"]
    assert second_new["criteria_version"] == "2" and fulfillment.get(root, first["request_id"], first["case_id"]) == result
    assert "THALIRIS_FULFILLMENT" not in _dispatch(root, "opaque native message")


def test_only_exact_native_handoff_prefixes_are_omitted():
    handoff = "handoff-" + "a" * 32
    other = "handoff-" + "b" * 32
    unchanged = [
        {"observation_id": handoff + ".c1", "handoff_id": other},
        {"observation_id": "legacy.c2", "handoff_id": "legacy"},
        {"observation_id": handoff + ".nested.c3", "handoff_id": handoff},
        {"observation_id": handoff + ".", "handoff_id": handoff},
        {"observation_id": handoff + ".c4", "summary_truncated": True, "on_demand": f"task-get {handoff}.c4"},
    ]
    assert not recovery_context.omit_repeated_handoffs(unchanged.copy())
    full = [{"observation_id": handoff + suffix, "handoff_id": handoff, "candidate": "audit"}
            for suffix in (".c5", ".O0123456789abcdef0123")]
    rows = full + unchanged
    assert recovery_context.omit_repeated_handoffs(rows)
    assert rows == [{"observation_id": row["observation_id"], "candidate": "audit"} for row in full] + unchanged
    assert all(row["handoff_id"] == handoff for row in full)


def test_hook_cursor_groups_and_only_delivers_new_or_changed_evidence(evidence_task):
    root, task_id = evidence_task
    spec = write(root, "requirements.json", {"requirements": [{"id": ref, "workchain_ref": ref} for ref in ("R1", "R2")]})
    codex_adapter.task_evidence_register(root, "controller", 1, spec)
    _, handoff = _spawn(root, "investigator", "fact-owner", marker=_selected_message("C_AUDIT", ["R1", "R2"]))
    emit = lambda: lifecycle.handle_hook(root, "PostToolUse", _event(tool_name="Bash", tool_response={"exit_code": 0}))
    writer = lifecycle._identity_hash("fact-owner")
    body = {**_observation("old-carry"), "base_dir": "documents"}
    body["sources"][0]["locator"] = "../checks/result.log:18:4"
    answer = codex_adapter.task_observe(root, None, handoff, writer, observation_json=json.dumps(body))
    observation_id = answer["appended"][0]
    inbox_path = recovery._task_file(root, task_id, "inbox")
    receipts = [recovery.inbox_get(root, task_id, path.stem) for path in inbox_path.glob("*.json")]
    receipt, = [item for item in receipts if item.get("raw", {}).get("body", {}).get("id") == "old-carry"]
    assert recovery.inbox_pending(root, task_id) == []
    assert receipt["raw"]["body"]["base_dir"] == "documents"
    assert receipt["raw"]["body"]["sources"][0]["locator"] == "../checks/result.log:18:4"
    assert receipt["raw"]["projection"]["sources"][0]["locator"] == "checks/result.log:18:4"
    source_id = core.task_get(root, observation_id)["object"]["source_refs"][0]
    assert core.task_get(root, source_id)["object"]["locator"] == "checks/result.log:18:4"
    context, packet = _packet(emit())
    assert packet["unincorporated_total"] == 1
    assert packet["unincorporated"][0]["requirement_refs"] == ["R1", "R2"]
    assert context.count(observation_id) == context.count(handoff) == 1
    assert "handoff_id" not in packet["unincorporated"][0]
    assert "omitted handoff_id is observation_id before the dot" in context
    assert core.task_get(root, observation_id)["object"]["handoff_id"] == handoff
    assert all(emit() == "" for _ in range(15))

    codex_adapter.task_observe(root, None, handoff, writer, observation_json=json.dumps(_observation("new-result")))
    context, delta = _packet(emit())
    assert delta["unincorporated_total"] == 2 and "--evidence-offset" in delta["on_demand"]
    assert "new-result" in context and observation_id not in context
    assert not emit()

    child = _event(agent_id="fact-owner", agent_type="thaliris-investigator", turn_id="fact-owner-turn")
    message = _claims(_claim("supports", "This uses a candidate in place of a requirement.", "C_AUDIT"))
    lifecycle.handle_hook(root, "SubagentStop", _stop(child, message))
    _complete(root, child, message)
    _, delta = _packet(emit())
    finding, = delta["unincorporated"]
    assert finding["classification"] == "unclassified"
    assert finding["classification_reason"] == "candidate_used_as_requirement"
    assert finding["submitted_requirement"] == "C_AUDIT" and finding["requirement_refs"] == []
    assert "handoff_id" not in finding and finding["observation_id"].startswith(handoff + ".c")
    on_demand = core.task_status(root, view="full")["Evidence Continuity"]["unincorporated"]
    assert any(item.get("classification_reason") == "candidate_used_as_requirement"
               and item["handoff_id"] == handoff for item in on_demand)

    raw = lifecycle.handle_hook(root, "SessionStart", _event(source="compact"))
    context, packet = _packet(raw)
    assert json.loads(raw)["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "ACTIVE goal" in context and observation_id not in context and packet["unincorporated_total"] == 3
    assert packet["unincorporated"] == []
    assert f"--task-id {task_id} task-status --view judge" in packet["on_demand"]
    assert not emit()


def test_delivery_cursor_keeps_new_contradiction_visible_after_carry_overflow(evidence_task):
    root, _ = evidence_task
    _register_requirement(root)
    child, handoff = _spawn(root, "investigator", "cursor-fact-owner",
                            marker=_selected_message("C_AUDIT", ["R1"]))
    producer = "handoff:" + handoff
    old_ids = [f"legacy-{index}" for index in range(8)]
    old_observations = []
    for identifier in old_ids:
        source_id = "source-" + identifier
        old_observations.append({
            "id": identifier, "candidate": "C_AUDIT", "handoff_id": handoff,
            "requirement_refs": ["R1"], "source_refs": [source_id],
            "sources": [{"id": source_id, "kind": "local", "locator": "tests/legacy-result.md",
                         "summary": "Previously selected source"}],
            "text": "L" * 384,
        })
    core.task_observe(root, producer, {"observations": old_observations})
    task_authority.checkpoint(root)
    emit = lambda: lifecycle.handle_hook(root, "PostToolUse", _event(tool_name="Bash", tool_response={"exit_code": 0}))

    delivered = set()
    first = emit()
    assert first
    _, first_packet = _packet(first)
    delivered.update(item["observation_id"] for item in first_packet["unincorporated"])
    assert first_packet["changed_items_available_on_demand"]["unincorporated"] > 0
    for _ in range(4):
        following = emit()
        if not following:
            break
        _, packet = _packet(following)
        delivered.update(item["observation_id"] for item in packet["unincorporated"])
    assert set(old_ids) <= delivered

    claim_text = ("The selected result contradicts the candidate because the check observed a repeatable mismatch. " * 4)[:289]
    assert len(claim_text) == 289
    claims = _claims(_claim("contradicts", claim_text, "R1", "src/result.py:10"))
    assert lifecycle.handle_hook(root, "SubagentStop", _stop(child, claims)) == ""
    _complete(root, child, claims)
    state = core._load_state(root)
    contrary = next(item for item in state["evidence_continuity"]["observations"]
                    if item.get("claim", {}).get("polarity") == "contradicts")

    raw = lifecycle.handle_hook(root, "SessionStart", _event(source="compact"))
    context, packet = _packet(raw)
    visible = [item for item in packet["unincorporated"] if item["observation_id"] == contrary["id"]]
    assert len(visible) == 1
    assert visible[0]["handoff_id"] == handoff and "Full rows omit" not in context
    assert visible[0]["claim"]["polarity"] == "contradicts"
    assert visible[0]["excerpt"] == claim_text
    assert contrary["id"] in context and not packet.get("changed_items_available_on_demand", {}).get("unincorporated")
    assert not emit()


def test_oversize_adverse_delivery_is_bounded_stable_and_mutation_aware(evidence_task):
    root, _ = evidence_task
    refs = [f"R{index:02d}" + "X" * 61 for index in range(12)]
    requirements = root / "oversize-requirements.json"
    requirements.write_text(json.dumps({"requirements": [
        {"id": ref, "workchain_ref": f"opaque-{index}"} for index, ref in enumerate(refs)
    ]}), encoding="utf-8")
    registered = core.task_evidence_register(
        root, "controller", core.task_show(root)["state"]["revision"], str(requirements))
    assert registered["ok"] is True
    task_authority.checkpoint(root)

    child, handoff = _spawn(root, "investigator", "oversize-fact-owner",
                            marker=_selected_message("C_AUDIT", refs))
    state = core._load_state(root)
    handoff_record = next(item for item in state["evidence_continuity"]["handoffs"] if item["id"] == handoff)
    observation_id = str(uuid.uuid4())
    observation_text = "🧪" * 384
    claim_evidence = "🧪" * 300
    observation = {
        "id": observation_id,
        "candidate": handoff_record["candidate"],
        "handoff_id": handoff,
        "requirement_refs": refs,
        "source_refs": ["S-oversize"],
        "sources": [{"id": "S-oversize", "kind": "local", "locator": "tests/oversize-result.md",
                     "summary": "Selected oversize regression source"}],
        "text": observation_text,
        "claim": {"requirement": refs[0], "polarity": "unknown", "basis": "read", "evidence": claim_evidence},
    }
    # The trusted Core append path builds claim observations. This legal, adverse
    # record exercises the maximum retained requirement list plus multibyte text.
    appended = core._append_continuity_items(
        state, [("observations", handoff_record["producer"], observation)], trusted=True)
    assert appended == [observation_id]
    core._write_state(root, state)
    task_authority.checkpoint(root)

    rendered = recovery.canonical_json(recovery.grouped_evidence(core._load_state(root))[0][0])
    assert len(rendered) > 3200 and "🧪".encode("utf-8") in rendered
    stored = core.task_get(root, observation_id)["object"]
    assert stored["text"] == observation_text and stored["claim"]["evidence"] == claim_evidence

    emit = lambda: lifecycle.handle_hook(
        root, "PostToolUse", _event(tool_name="Bash", tool_response={"exit_code": 0}))
    first = emit()
    assert first
    context, packet = _packet(first)
    delivered, = [item for item in packet["unincorporated"] if item["observation_id"] == observation_id]
    assert delivered["summary_truncated"] is True
    assert delivered["claim"]["polarity"] == "unknown"
    assert delivered["on_demand"] == f"task-get {observation_id}"
    assert len(recovery.canonical_json(delivered)) <= 3200
    assert observation_id in context
    assert not emit()

    # A context reset clears model memory, not the session delivery cursor.
    compact = lifecycle.handle_hook(root, "SessionStart", _event(source="compact"))
    _, compact_packet = _packet(compact)
    assert compact_packet["unincorporated"] == []
    assert not emit()

    # A real persisted content change gets a new fingerprint. Once smaller, its
    # complete excerpt is delivered again instead of being hidden by the summary.
    smaller_text = "The updated observation is short and still adverse."
    state = core._load_state(root)
    stored = next(item for item in state["evidence_continuity"]["observations"] if item["id"] == observation_id)
    stored["text"] = smaller_text
    core._write_state(root, state)
    task_authority.checkpoint(root)
    changed = emit()
    assert changed
    changed_context, changed_packet = _packet(changed)
    changed_item, = [item for item in changed_packet["unincorporated"] if item["observation_id"] == observation_id]
    assert changed_item["excerpt"] == smaller_text
    assert "summary_truncated" not in changed_item and "on_demand" not in changed_item
    assert observation_id in changed_context and not emit()


def test_inbox_preserves_raw_delivery_across_real_capacity_refusal(evidence_task, capsys):
    root, predecessor_id = evidence_task
    _register_requirement(root)
    child, handoff = _spawn(root, "implementer", "overflow-child", marker=_selected_message("C_AUDIT"))
    state = core._load_state(root)
    producer = "handoff:" + handoff
    sources = [{"id": "source-hot", "kind": "local", "locator": "report.md", "summary": "Open evidence source"}]
    parts = [{"candidate": "C_AUDIT", "handoff_id": handoff, "requirement_refs": ["R1"], "source_refs": ["source-hot"],
              "id": f"hot-{i}", "text": "X" * 16_000} for i in range(31)]
    parts[0]["sources"] = sources
    core.task_observe(root, producer, {"observations": parts})
    task_authority.checkpoint(root)
    state = core._load_state(root)
    tail = {**parts[-1], "id": "open-tail", "text": "X"}
    core.append_observations(state, [(producer, tail)])
    residual = core.STATE_MAX_BYTES - len(core._serialize_state(state)) - 120
    assert 0 < residual < 16_000
    core.task_observe(root, producer, {**tail, "text": "X" * (residual + 1)})
    task_authority.checkpoint(root)
    baseline = core._state_path(root).read_bytes()
    assert 0 < core.STATE_MAX_BYTES - len(baseline) <= 120

    dispatch = _selected_message("deferred-candidate")
    assert "TASK_STATE_CAPACITY_EXCEEDED" in _decision(_dispatch(root, dispatch))
    dispatch_ref, = recovery.inbox_pending(root, predecessor_id)
    assert recovery.inbox_get(root, predecessor_id, dispatch_ref)["raw"]["message"] == dispatch

    with pytest.raises(core.ThalirisError) as rejected:
        codex_adapter.task_observe(root, None, handoff, lifecycle._identity_hash("overflow-child"),
                                   observation_json=json.dumps(_observation("overflow-fact")))
    assert rejected.value.code == "TASK_STATE_CAPACITY_EXCEEDED"
    observation_ref = rejected.value.details["inbox_ref"]
    assert recovery.inbox_get(root, predecessor_id, observation_ref)["raw"]["body"]["id"] == "overflow-fact"

    final = _claims(_claim("contradicts", "Z" * 300))
    assert lifecycle.handle_hook(root, "SubagentStop", _stop(child, final)) == ""
    assert core._state_path(root).read_bytes() == baseline
    snapshot = codex_adapter.task_recovery(root, OWNER)
    claims_ref, = [digest for digest in snapshot["inbox_refs"] if digest not in {observation_ref, dispatch_ref}]
    assert recovery.inbox_get(root, predecessor_id, claims_ref)["raw"]["message"] == final
    receipt_path = recovery._task_file(root, predecessor_id, f"inbox/{claims_ref}.json")
    assert subprocess.run(["git", "check-ignore", "--quiet", str(receipt_path)], cwd=root).returncode == 0
    code, retrieved = _run(root, predecessor_id, capsys, "task-recovery", "--controller-session-id-hash", OWNER,
                           "--inbox-ref", claims_ref)
    assert code == 0 and retrieved["receipt"]["handoff_id"] == handoff

    predecessor = {key: snapshot[key] for key in ("task_id", "revision", "state_sha256")}
    stale_input = write(root, "stale.json", {"capacity_continuation": {**predecessor, "state_sha256": "0" * 64}})
    with pytest.raises(ValueError, match="predecessor state hash changed"):
        core.task_start(root, "Invalid continuation", None, stale_input)
    assert core.selected_task(root) == predecessor_id
    continuation_input = write(root, "continue.json", {"capacity_continuation": predecessor})
    contract = write(root, "intent.json", task_authority.check(root)["contract"])
    successor = codex_adapter.task_start(root, "Continue open evidence", None, continuation_input,
                                           authority_contract=contract, session_id="continuation-controller")
    assert successor["ok"] and successor["task_id"] != predecessor_id
    owner = lifecycle._identity_hash("continuation-controller")
    link = codex_adapter.task_recovery(root, owner, predecessor=True)["continuation"]
    assert link["predecessor"] == predecessor and len(link["unresolved"]["observations"]) == 32
    assert set(link["unresolved"]["inbox_refs"]) == {claims_ref, observation_ref, dispatch_ref}
    assert codex_adapter.task_recovery(root, owner, predecessor=True, inbox_ref=claims_ref)["receipt"]["raw"]["message"] == final
    assert core._state_path(root, predecessor_id).read_bytes() == baseline
    with pytest.raises(core.ThalirisError, match="unfenced owning Controller"):
        codex_adapter.task_recovery(root, OWNER, predecessor=True, inbox_ref=claims_ref)


def test_controller_local_observation_inbox_survives_real_capacity_refusal(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    _, handoff = _spawn(root, "implementer", "controller-overflow-filler",
                        marker=_selected_message("C_AUDIT"))
    producer = "handoff:" + handoff
    source = {"id": "source-hot", "kind": "local", "locator": "report.md", "summary": "Open evidence source"}
    parts = [{"candidate": "C_AUDIT", "handoff_id": handoff, "requirement_refs": ["R1"],
              "source_refs": ["source-hot"], "id": f"hot-{index}", "text": "X" * 16_000}
             for index in range(31)]
    parts[0]["sources"] = [source]
    core.task_observe(root, producer, {"observations": parts})
    task_authority.checkpoint(root)
    state = core._load_state(root)
    tail = {**parts[-1], "id": "open-tail", "text": "X"}
    core.append_observations(state, [(producer, tail)])
    residual = core.STATE_MAX_BYTES - len(core._serialize_state(state)) - 120
    assert 0 < residual < 16_000
    core.task_observe(root, producer, {**tail, "text": "X" * (residual + 1)})
    task_authority.checkpoint(root)
    baseline = core._state_path(root).read_bytes()
    assert 0 < core.STATE_MAX_BYTES - len(baseline) <= 120

    raw_body = _observation("controller-overflow", candidate="C_AUDIT", requirement_refs=["R1"])
    raw_body["base_revision"] = core._load_state(root)["revision"]
    raw_body["text"] = "Y" * 16_000
    assert recovery.inbox_pending(root, task_id) == []
    with pytest.raises(ValueError, match="unfenced owning Controller"):
        codex_adapter.task_observe(root, "controller", None, None, observation_json=json.dumps(raw_body),
                                   controller_session_id_hash=lifecycle._identity_hash("not-the-owner"))
    assert recovery.inbox_pending(root, task_id) == []

    with pytest.raises(core.ThalirisError) as rejected:
        codex_adapter.task_observe(root, "controller", None, None, observation_json=json.dumps(raw_body),
                                   controller_session_id_hash=OWNER)
    assert rejected.value.code == "TASK_STATE_CAPACITY_EXCEEDED"
    inbox_ref = rejected.value.details["inbox_ref"]
    receipt = recovery.inbox_get(root, task_id, inbox_ref)
    assert receipt["handoff_id"] is None
    assert receipt["raw"]["body"] == raw_body
    assert recovery.inbox_pending(root, task_id) == [inbox_ref]
    assert core._state_path(root).read_bytes() == baseline
