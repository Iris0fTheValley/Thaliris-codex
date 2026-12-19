"""Replays of selected audit failures with exact fixture binding and source assertions."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import threading
import tomllib

import pytest

from thaliris import core
from thaliris_codex import cli, codex_adapter, lifecycle, observation_transport, task_authority
from tests.test_controller_ergonomics import _revision, _run
from tests.test_evidence_continuity_adapter import (
    evidence_task, _event, _identity, _observation, _opaque_request, _preselect, _register_requirement, _selected_message, _spawn,
)
from tests.test_observation_shell_transport import _literal, _request, _route, _shell_entry
from tests.test_verification_first_adapter import _check, _declare


AUDIT = json.loads((Path(__file__).parent / "fixtures/session_audit_evidence_20261124.json").read_text(encoding="utf-8"))["cases"]
OWNER = lifecycle._identity_hash("evidence-controller-session")


def _bound(root, role, name):
    child, handoff = _spawn(root, role, name, marker=_selected_message("C1"))
    return child, handoff, lifecycle._identity_hash(name)


def _run_hook(root, child, capsys, command):
    request = _request(child, f'thaliris --root "{root}" {command}', "bash")
    request["readonly"] = "agent_id" in child
    updated = _route(root, request)
    capsys.readouterr()
    status = cli.main(shlex.split(updated)[1:])
    return status, json.loads(capsys.readouterr().out)


def _local_body(revision, identifier="O-controller"):
    return {**_observation(identifier), "base_revision": revision, "candidate": "C1", "requirement_refs": ["R1"]}


def _local_append(root, body):
    return codex_adapter.task_observe(root, None, None, None, observation_json=json.dumps(body),
                                     controller_session_id_hash=OWNER)


@pytest.mark.parametrize("case", ["implementer-empty", "focused-empty"])
def test_audit_missing_payload_ids_and_omit_role_on_bound_operations(evidence_task, capsys, case):
    root, task_id = evidence_task
    _register_requirement(root)
    assert _declare(root, task_id, capsys, _check())[0] == 0
    observed = AUDIT[case]
    role = observed["legacy_argv"][2]
    child, handoff, agent_hash = _bound(root, role, "bound-author")
    identity = ("--handoff-id", handoff, "--agent-id-hash", agent_hash)
    revision = _revision(root)
    code, rejected = _run(root, task_id, capsys, *observed["legacy_argv"], *identity)
    assert code == 2 and rejected["code"] == observed["code"]
    assert _revision(root) == revision

    bare = AUDIT["omit-role-bare"]["command_excerpt"]
    code, result = _run_hook(root, child, capsys, bare + " --text 'Selected result' --source-path 'checks/result.log:18'")
    assert code == 0, result
    entry = core.task_get(root, result["appended"][0])["object"]
    assert entry["handoff_id"] == handoff and entry["native_actor"] == agent_hash
    assert entry["producer"] == f"handoff:{handoff}"
    assert entry["candidate"] == "C1" and entry["requirement_refs"] == ["R1"]
    assert result["appended"][0].startswith(f"{handoff}.O") and len(result["appended"][0]) <= 64
    assert "evidence" not in result and "Verification" not in result

    code, result = _run_hook(root, child, capsys, "task-verify --check C1")
    assert code == 0 and result["result"]["status"] == "green"
    assert core.task_get(root, result["result"]["id"])["object"]["observed_by"] == f"handoff:{handoff}"
    # Adapter-only invocation may omit role when the entire native binding is exact.
    code, result = _run(root, task_id, capsys, "task-observe", "--text", "Another fact", "--source-path", "checks/result.log:18", *identity)
    assert code == 0 and core.task_get(root, result["appended"][0])["object"]["source_refs"] == entry["source_refs"]


def test_readonly_reviewer_can_use_the_rendered_evidence_example(evidence_task, capsys):
    root, _ = evidence_task
    _register_requirement(root)
    child, handoff, agent = _bound(root, "reviewer", "profile-reader")
    profile = Path(".codex/agents/thaliris-reviewer.toml")
    prompt = tomllib.loads(profile.read_text(encoding="utf-8"))["developer_instructions"]
    assert "task-observe" in prompt and "--root" in prompt
    # The runnable example lives with the on-demand evidence procedure.
    guide = Path("docs/thaliris-role-packs.md").read_text(encoding="utf-8")
    example, = (part for part in guide.split("`") if part.startswith("task-observe --text "))
    command = example.replace("'fact'", "'Observed change'").replace("'file:line'", "'src/main.py:7'")
    code, result = _run_hook(root, child, capsys, command)
    assert code == 0, result
    row = core.task_get(root, result["appended"][0])["object"]
    assert row["handoff_id"] == handoff and row["native_actor"] == agent
    assert row["text"] == "Observed change" and row["requirement_refs"] == ["R1"]
    assert core.task_get(root, row["source_refs"][0])["object"]["locator"] == "src/main.py:7"


def test_missing_binding_and_explicit_role_conflict_do_not_observe_or_run(evidence_task, capsys):
    root, task_id = evidence_task
    _register_requirement(root)
    assert _declare(root, task_id, capsys, _check())[0] == 0
    child, handoff, agent_hash = _bound(root, "implementer", "role-conflict")
    revision = _revision(root)
    text = ("task-observe", "--text", "Unverified fact", "--source-path", "tests/result.log")
    for argv in [text, ("task-verify", "--check", "C1")]:
        # In a compound shell statement the native hook cannot supply identity.
        # Adding task ID and role manually must not turn this into a valid append.
        for args in (argv, ("--task-id", task_id, *argv),
                     ("--task-id", task_id, *argv, "--role", "implementer")):
            capsys.readouterr()
            assert cli.main(["--root", str(root), *args]) == 2
            failure = json.loads(capsys.readouterr().out)
            assert failure["code"] == "THALIRIS_EVIDENCE_IDENTITY_UNKNOWN"
            assert "separate tool call" in failure["recovery"] and "FINAL" in failure["recovery"]
            assert failure["details"]["identity"] == "UNKNOWN"
            assert "evidence" not in failure
        assert _revision(root) == revision
        for wrong in ("reviewer", "controller"):
            code, conflict = _run(root, task_id, capsys, *argv, "--role", wrong, "--handoff-id", handoff, "--agent-id-hash", agent_hash)
            assert code == 2 and conflict["code"] == "THALIRIS_EVIDENCE_PRODUCER_CONFLICT"
            rejected = json.loads(lifecycle.handle_hook(root, "PreToolUse", _request(
                child, f'thaliris --root "{root}" {shlex.join(argv)} --role {wrong}', "bash")))
            assert rejected["hookSpecificOutput"]["permissionDecision"] == "deny"
            assert "THALIRIS_EVIDENCE_PRODUCER_CONFLICT" in rejected["hookSpecificOutput"]["permissionDecisionReason"]
    probe = AUDIT["omit-role-probe"]["command_excerpt"].split()
    code, invalid = _run(root, task_id, capsys, *probe, "--text", "Fact", "--source-path", "test.log")
    assert code == 2 and "unrecognized arguments: --tool-source" in invalid["error"]
    assert _revision(root) == revision

    code, result = _run_hook(root, _event(), capsys, "task-verify --check C1")
    assert code == 0, result
    assert core.task_get(root, result["result"]["id"])["object"]["observed_by"] == "controller"
    code, result = _run_hook(root, _event(), capsys, "task-observe --observation-json " + shlex.quote(json.dumps(_local_body(_revision(root)))))
    assert code == 0 and result["appended"] == ["O-controller"]
    assert core.task_get(root, "O-controller")["object"]["provenance"] == "controller-local"


def test_audit_dangling_refs_are_rejected_and_shorthand_reuses_qualified_source(evidence_task, capsys):
    root, task_id = evidence_task
    _register_requirement(root)
    child, handoff, agent_hash = _bound(root, "implementer", "source-author")
    case = AUDIT["dangling-source"]
    identity = ("--handoff-id", handoff, "--agent-id-hash", agent_hash)
    code, rejected = _run(root, task_id, capsys, *case["legacy_argv"], "--observation-json", json.dumps(case["reconstructed_body"]), *identity)
    assert code == 2 and rejected["code"] == case["code"]
    code, rejected = _run(root, task_id, capsys, *case["legacy_argv"], "--observation-json", json.dumps(_observation("O" * 24 + "!")), *identity)
    assert code == 2 and rejected["code"] == "CONTINUITY_INVALID"
    assert rejected["error"] == "invalid observation id"

    command = "task-observe --text 'Observed signal' --source-path 'checks/exact result.txt:5' --uncertainty 'Repeatability unknown'"
    entries = []
    for _ in range(2):
        code, result = _run_hook(root, child, capsys, command)
        assert code == 0, result
        entries.append(core.task_get(root, result["appended"][0])["object"])
    assert entries[0]["id"] != entries[1]["id"]
    assert entries[0]["source_refs"] == entries[1]["source_refs"]
    assert entries[0]["text"] == "Observed signal\n\nUncertainty: Repeatability unknown"
    source_id, = entries[0]["source_refs"]
    assert source_id.startswith(handoff + ".S") and len(source_id) <= 64
    source = core.task_get(root, source_id)["object"]
    assert source["kind"] == "local" and source["locator"] == "checks/exact result.txt:5"
    state = core._load_state(root)
    assert len(state["evidence_refs"]) == 1


def test_powershell_shorthand_preserves_command_data_and_never_hides_shell_syntax(evidence_task, monkeypatch):
    pwsh = shutil.which("pwsh")
    if os.name != "nt" or pwsh is None:
        pytest.skip("Windows PowerShell/.cmd boundary")
    root, _ = evidence_task
    _register_requirement(root)
    child, handoff, _ = _bound(root, "implementer", "shell-audit")
    runner, _ = _shell_entry(root, monkeypatch)
    text = '雪 Native\'s "quoted" value > output | select --role controller; $(New-Item escaped) %PATH%'
    source = '--role=controller'
    literal = f"& '{runner}' --root '{root}' task-observe --text {_literal(text, 'powershell')} --source-command \"{source}\""
    routed = _route(root, _request(child, literal))
    assert routed.count(observation_transport.PREFIX) == 2 and "--role implementer" in routed
    for suffix in (" > escaped", "; New-Item escaped", " | Out-File escaped", "$(New-Item escaped)"):
        result = lifecycle.handle_hook(root, "PreToolUse", _request(child, literal + suffix))
        assert result and json.loads(result)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert not (root / "escaped").exists()
    result = subprocess.run([pwsh, "-NoProfile", "-NonInteractive", "-Command", routed], cwd=root,
                            env={**os.environ, "PYTHONUTF8": "1"}, capture_output=True, text=True, encoding="utf-8", check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)
    entry = core.task_get(root, json.loads(result.stdout)["appended"][0])["object"]
    assert entry["text"] == text and entry["handoff_id"] == handoff
    assert core.task_get(root, entry["source_refs"][0])["object"]["locator"] == source
    assert not (root / "escaped").exists()


def test_proved_sibling_append_interval_accepts_self_contained_controller_append(evidence_task):
    root, task_id = evidence_task
    _register_requirement(root)
    children = [_bound(root, "implementer", "parallel-author"), _bound(root, "focused-implementer", "parallel-focused")]
    base = _revision(root)
    start = threading.Barrier(len(children))

    def append(handoff, agent_hash):
        core.select_task(root, task_id)
        start.wait(timeout=10)
        return codex_adapter.task_observe(root, None, handoff, agent_hash, observation_json=json.dumps(_observation("O-siblings")))

    with ThreadPoolExecutor(max_workers=len(children)) as pool:
        results = [pool.submit(append, handoff, agent_hash) for _, handoff, agent_hash in children]
        assert all(result.result()["ok"] for result in results)
    gap = AUDIT["controller-append-race"]["revision_gap"]
    assert _revision(root) == base + len(children) * gap
    for _, handoff, _ in children:
        assert core.task_get(root, f"{handoff}.O-siblings")["object"]["source_refs"] == [f"{handoff}.S-O-siblings"]
    assert _local_append(root, _local_body(base))["ok"]
    assert core.task_get(root, "O-controller")["object"]["provenance"] == "controller-local"


def test_audit_dispatch_selection_revalidates_current_ledger_across_child_append(evidence_task, capsys):
    root, task_id = evidence_task
    _register_requirement(root)
    _, handoff, agent_hash = _bound(root, "implementer", "dispatch-race")
    base = _revision(root)
    codex_adapter.task_observe(root, None, handoff, agent_hash, observation_json=json.dumps(_observation("O-dispatch")))
    assert _revision(root) - base == AUDIT["dispatch-append-race"]["revision_gap"]
    selection = {"next_dispatch": {"role": "reviewer", "expected_agent_type": "thaliris-reviewer",
                                   "candidate": "C1", "requirement_refs": ["R1"]}}
    argv = ("task-evidence-register", "--role", "controller", "--controller-session-id-hash", OWNER)
    code, denied = _run(root, task_id, capsys, *argv, "--base-revision", str(base), "--json",
                        json.dumps({**selection, "requirements": [{"id": "R2", "workchain_ref": "new"}]}))
    assert code == 2 and denied["code"] == "TASK_REVISION_CONFLICT"
    code, selected = _run(root, task_id, capsys, *argv, "--base-revision", str(base), "--json", json.dumps(selection))
    assert code == 0 and selected["next_dispatch"] == selection["next_dispatch"]
    after = _revision(root)
    codex_adapter.task_observe(root, None, handoff, agent_hash, observation_json=json.dumps(_observation("O-next-dispatch")))
    code, pending = _run(root, task_id, capsys, *argv, "--base-revision", str(after), "--json", json.dumps(selection))
    assert code == 2 and pending["code"] == "EVIDENCE_DISPATCH_PENDING"


@pytest.mark.parametrize("exact", [True, False])
def test_controller_registration_retires_only_exact_consumed_reservation(evidence_task, exact):
    root, task_id = evidence_task
    _register_requirement(root)
    _preselect(root, "implementer")
    request = _opaque_request("implementer")
    assert "deny" not in lifecycle.handle_hook(root, "PreToolUse", request)
    child = _identity("implementer", "reservation-consumer")
    lifecycle.handle_hook(root, "PostToolUse", {**request, "tool_response": {"agent_id": child["agent_id"], "nickname": None}})
    path = lifecycle._lifecycle_path(root, task_id)
    reservation, = lifecycle._pending_reservations(lifecycle._load_lifecycle(path, task_id))
    assert lifecycle._record_subagent_start(root, child)
    with task_authority._lock(root):
        ledger = lifecycle._load_lifecycle(path, task_id)
        assert not lifecycle._pending_reservations(ledger)
        # Reconstruct a stale slot left by a historical writer. The exact
        # matching native consumer is already persisted in this ledger.
        stale = dict(reservation)
        if not exact:
            stale["payload_hash"] = "1" * 64
        lifecycle._set_pending_reservations(ledger, [stale])
        lifecycle._write_capture(path, ledger)
    if exact:
        selected = _preselect(root, "reviewer")
        assert selected["ok"]
        after = lifecycle._load_lifecycle(path, task_id)
        assert not lifecycle._pending_reservations(after) and after["next_evidence_dispatch"]["role"] == "reviewer"
    else:
        before = path.read_bytes()
        with pytest.raises(core.ThalirisError) as failure:
            _preselect(root, "reviewer")
        assert failure.value.code == "EVIDENCE_DISPATCH_PENDING" and path.read_bytes() == before


def test_exact_interval_never_rebases_control_or_source_dependent_writes(evidence_task, capsys):
    root, task_id = evidence_task
    _register_requirement(root)
    _, handoff, agent_hash = _bound(root, "implementer", "cas-author")
    base = _revision(root)
    codex_adapter.task_observe(root, None, handoff, agent_hash, observation_json=json.dumps(_observation("O-child-source")))
    old_source_assumption = _local_body(base)
    old_source_assumption.pop("sources")
    old_source_assumption["source_refs"] = [f"{handoff}.S-O-child-source"]
    with pytest.raises(core.ThalirisError) as failure:
        _local_append(root, old_source_assumption)
    assert failure.value.code == "TASK_REVISION_CONFLICT"
    judgment = {"id": "J1", "candidate": "C1", "requirement_ref": "R1", "outcome": "satisfied",
                "observation_refs": [f"{handoff}.O-child-source"], "reasoning": "Selected fact."}
    code, conflict = _run(root, task_id, capsys, "task-judge", "--role", "controller", "--base-revision", str(base), "--json", json.dumps(judgment))
    assert code == 2 and conflict["code"] == "TASK_REVISION_CONFLICT"
    first_child_revision = _revision(root)
    assert _run(root, task_id, capsys, "task-update", "--role", "controller", "--base-revision", str(first_child_revision),
                "--json", '{"pending_results":["control change"]}')[0] == 0
    codex_adapter.task_observe(root, None, handoff, agent_hash, observation_json=json.dumps(_observation("O-last-append")))
    with pytest.raises(core.ThalirisError) as failure:
        _local_append(root, _local_body(first_child_revision))
    assert failure.value.code == "TASK_REVISION_CONFLICT"


def test_nested_external_source_requires_current_revision(evidence_task):
    root, _ = evidence_task
    _register_requirement(root)
    _, handoff, agent_hash = _bound(root, "implementer", "nested-source-author")
    base = _revision(root)
    codex_adapter.task_observe(root, None, handoff, agent_hash, observation_json=json.dumps(_observation("O-child-source")))
    current = _revision(root)
    linked = _local_body(base, "O-linked")
    linked["sources"][0]["source_refs"] = [f"{handoff}.S-O-child-source"]
    before = core._state_path(root).read_bytes()
    with pytest.raises(core.ThalirisError) as failure:
        _local_append(root, linked)
    assert failure.value.code == "TASK_REVISION_CONFLICT"
    assert core._state_path(root).read_bytes() == before
    assert _local_append(root, {**linked, "base_revision": current})["ok"]
    stored = core.task_get(root, "S-O-linked")["object"]
    assert stored["source_refs"] == [f"{handoff}.S-O-child-source"]


def test_nested_embedded_source_can_cross_independent_child_append(evidence_task):
    root, _ = evidence_task
    _register_requirement(root)
    _, handoff, agent_hash = _bound(root, "implementer", "local-chain-author")
    base = _revision(root)
    codex_adapter.task_observe(root, None, handoff, agent_hash, observation_json=json.dumps(_observation("O-child-source")))
    linked = _local_body(base, "O-linked")
    original = linked["sources"][0]
    linked["sources"] = [{**original, "id": "S-basis"}, {**original, "source_refs": ["S-basis"]}]
    assert _local_append(root, linked)["ok"]
    assert core.task_get(root, "S-O-linked")["object"]["source_refs"] == ["S-basis"]


def test_state_digest_mismatch_withholds_proof_and_unanchored_writes(evidence_task):
    root, _ = evidence_task
    _register_requirement(root)
    _, handoff, agent_hash = _bound(root, "implementer", "sealing-author")
    base = _revision(root)
    codex_adapter.task_observe(root, None, handoff, agent_hash, observation_json=json.dumps(_observation("O-anchored")))
    path = core._state_path(root)
    changed = path.read_bytes() + b"\n"
    path.write_bytes(changed)
    with pytest.raises(ValueError, match="TASK_AUTHORITY_STATE_CHANGED"):
        _local_append(root, _local_body(base))
    assert path.read_bytes() == changed
    # Represent an otherwise legitimate checkpoint that wrote different bytes
    # at the same revision. The previous child interval no longer proves them.
    task_authority.checkpoint(root)
    with pytest.raises(core.ThalirisError) as failure:
        _local_append(root, _local_body(base))
    assert failure.value.code == "TASK_REVISION_CONFLICT" and path.read_bytes() == changed


def test_child_interval_failure_rolls_back_state_authority_and_lifecycle(evidence_task, monkeypatch):
    root, task_id = evidence_task
    _register_requirement(root)
    _, handoff, agent_hash = _bound(root, "implementer", "rollback-author")
    paths = (core._state_path(root), task_authority.path(root), lifecycle._lifecycle_path(root, task_id))
    before = [path.read_bytes() for path in paths]

    def fail(*args, **kwargs):
        raise OSError("simulated child proof write failure")

    monkeypatch.setattr(lifecycle, "_write_capture", fail)
    with pytest.raises(OSError, match="simulated child proof write failure"):
        codex_adapter.task_observe(root, None, handoff, agent_hash, observation_json=json.dumps(_observation("O-uncommitted")))
    assert [path.read_bytes() for path in paths] == before
    assert task_authority.check(root) is not None


@pytest.mark.parametrize("strict_revision", [False, True])
def test_verification_append_revalidates_after_independent_child_observation(evidence_task, capsys, monkeypatch, strict_revision):
    root, task_id = evidence_task
    _register_requirement(root)
    assert _declare(root, task_id, capsys, _check())[0] == 0
    _, handoff, agent_hash = _bound(root, "implementer", "verification-race")
    revision = _revision(root)
    run_check = core._run_declared_check

    def append_during_check(checked_root, declaration):
        result = run_check(checked_root, declaration)
        assert codex_adapter.task_observe(root, None, handoff, agent_hash, observation_json=json.dumps(_observation("O-check-race")))["ok"]
        return result

    monkeypatch.setattr(core, "_run_declared_check", append_during_check)
    argv = ("task-verify", "--check", "C1", "--handoff-id", handoff, "--agent-id-hash", agent_hash)
    if strict_revision:
        code, result = _run(root, task_id, capsys, *argv, "--base-revision", str(revision))
        assert code == 2 and result["code"] == "TASK_REVISION_CONFLICT"
        assert not core._load_state(root)["verification_results"]
    else:
        code, result = _run(root, task_id, capsys, *argv)
        assert code == 0 and result["result"]["status"] == "green"
    assert core.task_get(root, f"{handoff}.O-check-race")["object"]["handoff_id"] == handoff
