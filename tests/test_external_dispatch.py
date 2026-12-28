"""Controller registration, foreign body, native transport and one-use launch."""
import json
import re

import pytest

from thaliris import core
from thaliris_codex import work_prompts, cli, codex_adapter, custom_roles, dispatch, external_roles, lifecycle, xhost, xhost_runner, task_authority
from tests.test_cross_host import ABI, task, hook_command
from tests.test_custom_roles import write, VALID
from tests.test_dispatch_by_work import register, updated
from tests.test_evidence_continuity_adapter import evidence_task, _identity, _event, _opaque_request
from tests.test_native_spawn_identity import ledger
from tests.test_work_prompts import correlate
from tests.test_dispatch_retry import _recover, _dispose_from_denial, OWNER
from tests.test_xhost_external_runner import _simulate
from tests.test_external_cli import agy_events, stream, claude_result

PROMPT = "Original shareable brief"
MODELS = {"antigravity": "gemini-4-neon-medium", "claude": "sonnet"}


def packet(provider="antigravity", work="reason"):
    return {"work": work, "external": {"provider": provider, "model": MODELS[provider], "prompt": PROMPT}}


@pytest.mark.parametrize("provider,role,model,observed", [
    ("antigravity", "antigravity", "gemini-4-neon-medium", "gemini-4-neon-medium"),
    ("antigravity", "antigravity", "gemini-4-neon-high", "gemini-4-neon-high"),
    ("claude", "claude-code", "sonnet", "claude-sonnet-4-6"),
    ("claude", "claude-code", "claude-opus-4-6", "claude-opus-4-6"),
])
def test_native_transport(task, provider, role, model, observed, monkeypatch):
    root, task_id = task
    selection = packet(provider)
    selection["external"]["model"] = model
    response = register(root, selection)
    selected = response["next_dispatch"]
    route = selected["external"]
    assert PROMPT not in str(response) and route["model"] == model
    assert selected["expected_agent_type"] == "thaliris-" + role
    assert response["dispatch_hint"]["model"] == model
    foreign = route["handoff_id"]
    state = core._load_state(root)
    assert PROMPT in core.foreign_body(root, state, foreign, "prompt")
    assert xhost.handoff_in(state, foreign)["executor_host"] == provider
    assert "XHOST_ROUTE_REFUSED" in lifecycle.handle_hook(root, "PreToolUse", _opaque_request(role, model="x"))
    request = _opaque_request(role)
    assert updated(root, request)["model"] == "gpt-6-luna"
    correlate(root, request)
    child = _identity(role, "recipient")
    output = lifecycle.handle_hook(root, "SubagentStart", child)
    command = response["dispatch_hint"]["relay_command"]
    assert command in json.loads(output)["hookSpecificOutput"]["additionalContext"]
    assert PROMPT not in output and PROMPT not in str(ledger(root, task_id))

    def run(cmd, **extra):
        return json.loads(lifecycle.handle_hook(root, "PreToolUse", {
            **child, "tool_name": "Bash", "tool_input": {"command": cmd}, **extra}, ABI))["hookSpecificOutput"]

    for invalid in (command + "; echo other", command.replace(foreign, "handoff-" + "b"*32), "Get-Content README.md"):
        assert run(invalid)["permissionDecision"] == "deny"
    for invalid in ({"fenced": True}, {"session_id": "stranger"}, {"agent_id": "other"}):
        assert run(command, **invalid)["permissionDecision"] == "deny"
    allowed = run(command)
    assert allowed["permissionDecision"] == "allow", allowed
    assert re.search(r"--launch-ticket [0-9a-f]{64}", allowed["updatedInput"]["command"])
    agent_hash = lifecycle._identity_hash("recipient")
    assert ledger(root, task_id)[xhost.DIRECT_RUNS][foreign]["transport_agent_id_hash"] == agent_hash
    events = agy_events()
    events[0]["init"]["model"] = model
    raw = stream(events) if provider == "antigravity" else claude_result(modelUsage={observed: {"outputTokens": 2}})
    calls = _simulate(monkeypatch, f"import sys; assert {PROMPT!r} in sys.stdin.read(); sys.stdout.buffer.write({raw!r})")
    ticket = allowed["updatedInput"]["command"].split()[-1]
    assert xhost_runner.run(root, foreign, ticket)["ok"]
    assert xhost.handoff_in(core._load_state(root), foreign)["transport_agent_id_hash"] == agent_hash
    receipt = xhost.result(root, foreign)
    assert receipt["usage"]["model"] == observed
    assert receipt["text"] == events[-1]["result"]["response"]
    recent, = codex_adapter.task_recovery(root, OWNER)["external_handoffs"]
    assert recent["handoff_id"] == foreign and recent["model"] == receipt["usage"]["model"]
    assert receipt["result_source"] == "foreign-runner" and "text" not in recent
    assert run(command)["permissionDecision"] == "deny" and len(calls) == 1
    assert calls[0][:2] == (provider, model)


def test_cancel_and_retry(task):
    root, task_id = task
    result = register(root, packet())
    selected = result["next_dispatch"]
    command = result["dispatch_hint"]["relay_command"]
    assert codex_adapter.task_recovery(root, OWNER)["next_dispatch"]["relay_command"] == command
    updated(root, _opaque_request("antigravity", task_name="first"))
    native, = [row for row in _recover(root) if row.get("role") == "antigravity"]
    retry = _dispose_from_denial(root, native["dispose_if_abandoned"], "failed native call")["retry_available"]
    assert retry["external"] == selected["external"]
    assert codex_adapter.task_recovery(root, OWNER)["dispatch_retries"][0]["relay_command"] == command
    revision = core._load_state(root)["revision"]
    replacement = register(root, {"work": "facts"}, cancel_next_dispatch={"task_name": retry["task_name"], "reason": "withdraw"})
    assert replacement["revision"] == revision + 1
    assert not xhost.live_handoffs(core._load_state(root))
    assert "external" not in ledger(root, task_id)["next_evidence_dispatch"]


def test_custom_brief_requires_explicit_provider(task):
    root, _ = task
    write(root, "concept", VALID.replace("facts", "ideate") + 'provider="antigravity"\nmodel="gemini-4-neon-medium"')
    assert "external=antigravity/gemini-4-neon-medium" in custom_roles.notice(root)
    with pytest.raises(ValueError, match="external.provider"):
        register(root, {"custom_role": "concept"})
    with pytest.raises(ValueError, match="provider"):
        register(root, {"custom_role": "concept", "external": {"provider":"claude","prompt":PROMPT}})
    result = register(root, {"custom_role":"concept","external":{"provider":"antigravity","prompt":PROMPT}})
    assert "Private guidance" not in str(result)
    foreign = result["next_dispatch"]["external"]["handoff_id"]
    assert "Private guidance" in core.foreign_body(root, core._load_state(root), foreign, "prompt")


@pytest.mark.parametrize("bad", [packet("claude", "creative"), packet("claude", "ideate"),
    packet("antigravity", "operate"), {"role": "claude-code"}, {"work":"reason","external": {}},
    {**packet(), "role": "implementer"}, {**packet(), "model":"sonnet"}])
def test_bad_routes_do_not_reserve(task, bad):
    root, _ = task
    with pytest.raises(ValueError):
        register(root, bad)
    assert not xhost.live_handoffs(core._load_state(root))


def test_direct_and_native_guards(task):
    root, _ = task
    assert "XHOST_SELECTION_REQUIRED" in lifecycle.handle_hook(root, "PreToolUse", _opaque_request("antigravity"))
    with pytest.raises(ValueError, match="CONSTRAINT"):
        dispatch.hint(root, dispatch.resolve({**packet(), "candidate":"C1","requirement_refs":["R1"]}, root=root), "luna-only")
    result = xhost.reserve(root, role="reasoning-specialist", base_revision=core._load_state(root)["revision"],
        selection={**packet(), "candidate":"C1","requirement_refs":["R1"]}, owner_hash=lifecycle._session_id_hash(_event()))
    assert result["foreign"]["executor_host"] == "antigravity"
    assert hook_command(root, " ".join(result["launch_args"]))["permissionDecision"] == "allow"


def test_catalog_entrypoint_never_invokes_claude(task, monkeypatch, capsys):
    root, _ = task
    monkeypatch.setattr(external_roles.external_cli, "executable", lambda provider, **kw: "/trusted/" + provider)
    monkeypatch.setattr(external_roles.external_cli, "_invoke", lambda *a: pytest.fail("unexpected CLI start"))
    assert cli.main(["--root",str(root),"xhost-models","--provider","claude"]) == 0
    result = json.loads(capsys.readouterr().out)["providers"]["claude"]
    assert result["source"] == "offline-aliases" and "sonnet" in result["models"]


def test_cli_hint_never_grants_a_ticket(task, monkeypatch):
    root, _ = task
    monkeypatch.setattr(lifecycle, "_trusted_installed_runner", lambda _: None)
    command = register(root, packet())["dispatch_hint"]["relay_command"]
    assert lifecycle.HOST_RUN_SCRIPT_NAME in command
    assert not xhost.pinned_controller_command(_event(tool_name="Bash", tool_input={"command": command}))


@pytest.mark.parametrize("terminal", ["dispose", "interrupted", "completed"])
def test_bound_abandoned_relay_ends_unlaunched_run(task, terminal):
    root, task_id = task
    result = register(root, packet())
    foreign = result["next_dispatch"]["external"]["handoff_id"]
    request = _opaque_request("antigravity")
    updated(root, request)
    correlate(root, request)
    actor = _identity("antigravity", "recipient")
    lifecycle.handle_hook(root, "SubagentStart", actor)
    state = ledger(root, task_id)
    child, = state["children"]
    path = lifecycle._lifecycle_path(root, task_id)
    if terminal == "dispose":
        lifecycle.task_dispose_dependency(root, child["handoff_id"], core._load_state(root)["revision"],
                                          task_authority.digest(path), "abandon the bound relay")
    else:
        lifecycle._record_native_terminal(state, child, terminal, "list_agents")
        staged, projected = lifecycle._record_child_results(root, task_id, state, [(child, None, False, None)], "list_agents")
        lifecycle._write_child_result(root, staged, path, state, child, projected=projected)
    assert xhost.handoff_in(core._load_state(root), foreign)["run_state"] == "cancelled"
    assert not xhost.live_handoffs(core._load_state(root))

def test_project_override_and_retry_do_not_retarget_an_external_brief(task):
    root, _ = task
    write(work_prompts._home(), "consult", VALID + 'provider="claude"\nmodel="opus"')
    path = write(root, "consult", VALID + 'provider="antigravity"\nmodel="gemini-4-neon-high"')
    selection = {"custom_role": "consult", "external": {"provider": "antigravity", "prompt": PROMPT}}
    result = register(root, selection)
    route = result["next_dispatch"]["external"]
    assert route["model"] == "gemini-4-neon-high"
    updated(root, _opaque_request("antigravity", task_name="project_consult"))
    path.unlink()
    assert custom_roles.lookup(root, "consult")["provider"] == "claude"
    native, = [row for row in _recover(root) if row.get("role") == "antigravity"]
    retry = _dispose_from_denial(root, native["dispose_if_abandoned"], "retry the original")["retry_available"]
    assert retry["external"] == route
    updated(root, _opaque_request("antigravity", task_name=retry["task_name"]))
    assert xhost.live_handoffs(core._load_state(root))[0]["id"] == route["handoff_id"]
