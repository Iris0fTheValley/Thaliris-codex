"""Recover installed defaults without migrating a running task or replaying bootstrap."""
import io
import json
import sys

import pytest

from thaliris import core
from thaliris_codex import cli, controller_instructions, dispatch, lifecycle, recovery_context
from tests.test_dispatch_by_work import register, updated
from tests.test_evidence_continuity_adapter import (
    evidence_task, _event, _opaque_request, _protected_evidence_bytes, _register_requirement, _spawn,
)
from tests.test_execution_constraint import constrained


def _prompt(root, **extra):
    return lifecycle.handle_hook(root, "UserPromptSubmit", _event(cwd=str(root), prompt="private prompt", **extra))


def _context(raw):
    return json.loads(raw)["hookSpecificOutput"]["additionalContext"]


def test_hook_cli_reentry_and_live_change_preserve_existing_work(evidence_task, monkeypatch, capsys):
    root, task_id = evidence_task
    _register_requirement(root)
    _spawn(root, "investigator", "existing-child")
    register(root, {"work": "operate"})
    instructions = root / "AGENTS.md"
    original = instructions.read_bytes()
    before = _protected_evidence_bytes(root, task_id)
    monkeypatch.chdir(root)

    def hook(event, **fields):
        payload = _event(hook_event_name=event, cwd=str(root), model="gpt-6.2-sol",
                         permission_mode="default", transcript_path=None, **fields)
        if event == "SessionStart":
            del payload["turn_id"]
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode())))
        assert cli.main(["audit-hook", event, "--managed-hook-abi", lifecycle.MANAGED_HOOK_ABI]) == 0
        output = capsys.readouterr().out
        if not output:
            return ""
        assert json.loads(output)["hookSpecificOutput"]["hookEventName"] == event
        return _context(output)

    for source in ("resume", "compact", "resume"):
        result = hook("SessionStart", source=source)
        assert task_id in result and "ACTIVE goal" in result
        assert "THALIRIS CONTROLLER GUIDANCE BEGIN" not in result
        assert "new, unreserved work only" in result and "project design" in result
        assert "ideate=reviewer" in result and "operate=implementer" in result
        assert "gpt-6.1-terra/medium operate=implementer, verify=verifier" in result
        assert "replaces stale Thaliris defaults" in result
        assert "Sol/high if complex" in result and "review technical judgment" in result
        assert "Reassess effort" in result and "Reserve xhigh for specific unresolved risks" in result
        assert not hook("UserPromptSubmit", prompt="continue")
    monkeypatch.setitem(dispatch._WORK_DEFAULTS, "facts", ("gpt-test", "medium"))
    # An intervening metadata snapshot must not count as delivery of the new policy.
    hook("SessionStart", source="startup")
    result = hook("UserPromptSubmit", prompt="private prompt")
    assert "gpt-test/medium facts=investigator" in result and "private prompt" not in result
    assert not hook("UserPromptSubmit", prompt="another turn")
    assert instructions.read_bytes() == original
    core.select_task(root, task_id)
    assert _protected_evidence_bytes(root, task_id) == before
    assert updated(root, _opaque_request())["model"] == "gpt-6.1-terra"


def test_legacy_prompt_and_changed_policy_never_reprice_reservation(evidence_task, monkeypatch):
    root, task_id = evidence_task
    _register_requirement(root)
    register(root, {"work": "facts"})
    assert updated(root, _opaque_request("investigator"))["model"] == "gpt-6.2-sol"
    before = _protected_evidence_bytes(root, task_id)
    first = _context(_prompt(root))
    assert len(first.encode()) <= 1280
    assert "gpt-6.2-sol/medium facts=investigator" in first
    assert not _prompt(root)
    monkeypatch.setitem(dispatch._WORK_DEFAULTS, "facts", ("gpt-test", "high"))
    assert "gpt-test/high facts=investigator" in _context(_prompt(root))
    assert not _prompt(root)
    for source in ("resume", "compact"):
        context = _context(lifecycle.handle_hook(root, "SessionStart", _event(source=source)))
        assert "gpt-test/high facts=investigator" in context
    assert _protected_evidence_bytes(root, task_id) == before
    runtime = (lifecycle._session_dir(root, _event()) / "runtime.json").read_text(encoding="utf-8")
    assert "private prompt" not in runtime and "gpt-test" not in runtime


@pytest.mark.parametrize("denied", [
    {"agent_id": "worker"}, {"agent_type": "thaliris-investigator"}, {"agentType": "worker"},
    {"session_id": "other"}, {"readonly": True}, {"fenced": True}, {"session_id": None},
])
def test_no_controller_routes_or_cursor_for_excluded_actors(evidence_task, denied):
    root, task_id = evidence_task
    if denied.get("session_id") == "other":
        lifecycle._write_session_association(root, task_id, lifecycle._identity_hash("other"))
    for source in ("resume", "compact"):
        result = lifecycle.handle_hook(root, "SessionStart", _event(source=source, **denied))
        assert "Installed routing" not in result and "ACTIVE goal" not in result
    assert not _prompt(root, **denied)
    assert "Installed routing" in _context(_prompt(root))


def test_foreign_and_damaged_authority_cannot_get_owner_refresh(evidence_task, monkeypatch):
    root, task_id = evidence_task
    with monkeypatch.context() as patch:
        patch.setenv("AGENT_BRIDGE_DEPTH", "1")
        assert "Installed routing" not in lifecycle.handle_hook(root, "SessionStart", _event(source="resume"))
        assert not _prompt(root)
    ledger = lifecycle._lifecycle_path(root, task_id)
    ledger.write_bytes(ledger.read_bytes() + b" ")
    assert not _prompt(root)
    assert "Installed routing" not in lifecycle.handle_hook(root, "SessionStart", _event(source="resume"))


def test_prompt_telemetry_failure_neither_blocks_nor_advances_delivery(evidence_task, monkeypatch):
    root, _ = evidence_task

    def failed(*args):
        raise RuntimeError("audit unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(lifecycle, "_record_prompt_telemetry", failed)
        assert not _prompt(root)
    assert "Installed routing" in _context(_prompt(root, agent_id=None, agent_type=None))
    assert not _prompt(root)


def test_constraint_never_suggests_incompatible_routes(constrained):
    root, _ = constrained
    result = _context(_prompt(root, session_id="root"))
    assert "luna-only" in result and "operate=implementer" in result
    assert not any(model in result.lower() for model in ("astra", "terra", "sol/"))
    assert all(f"{key}=" not in result for key in dispatch.GUARDED_WORK)


def test_installed_registry_is_the_source_for_every_work_default():
    assert not recovery_context.routing_refresh("unknown", None)
    result = recovery_context.routing_refresh("delegated", None)
    for work, role in dispatch.WORK_ROLES.items():
        expected = "/".join(dispatch.defaults(role, work))
        assert any(expected in group and f"{work}={role}" in group for group in result.split(". "))


@pytest.mark.parametrize("mode", ["delegated", "adaptive", "controller-direct", "single-agent"])
def test_ideation_follows_review_permission_and_constraint(mode):
    result = recovery_context.routing_refresh(mode, None)
    assert ("ideate=reviewer" in result) == (mode != "single-agent")
    if mode == "controller-direct":
        assert "ideate/critique" in result and "creative=" not in result
    frozen = recovery_context.routing_refresh(mode, "luna-only")
    assert "luna-only" in frozen and "astra" not in frozen and "ideate" not in frozen
    assert ("next_dispatch" not in frozen) == (mode == "single-agent")


@pytest.mark.parametrize("section", ["route", "creative-workflow"])
def test_guidance_only_upgrade_refreshes_once(evidence_task, monkeypatch, section):
    root, _ = evidence_task
    assert _prompt(root)
    assert not _prompt(root)
    heading = "## " + controller_instructions.SECTIONS[section] + "\n"
    rendered = controller_instructions.render().replace(heading, heading + "New guidance.\n")
    monkeypatch.setattr(controller_instructions, "render", lambda: rendered)
    result = _context(_prompt(root))
    assert f"--section {section}" in result and "Recheck applicable sections" in result
    assert "New guidance." not in result
    assert not _prompt(root)
