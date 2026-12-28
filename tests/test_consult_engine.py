"""Exercise the one-command external route with synthetic CLI processes only."""
import pytest

from thaliris import core
from thaliris_codex import codex_adapter, external_cli, lifecycle, task_authority, xhost, xhost_runner
from tests.test_cross_host import RESULT, task
from tests.test_custom_roles import VALID, write
from tests.test_dispatch_by_work import register
from tests.test_evidence_continuity_adapter import evidence_task, _event
from tests.test_execution_constraint import constrained
from tests.test_external_cli import CLAUDE, GEMINI, agy_events, claude_result, stream
from tests.test_native_spawn_identity import ledger
from tests.test_task_authority import start, workspace
from tests.test_xhost_external_runner import _simulate, no_real_cli


def selection(**extra):
    return {"candidate": "C1", "requirement_refs": ["R1"], "work": "ideate",
            "external": {"provider": "antigravity", "model": GEMINI, "prompt": "selected brief 提问"}, **extra}


def ticket(root):
    return xhost.issue_reservation_ticket(root, _event(), consult=True)


def test_consult_one_call_is_bound_and_preserves_pending_native_selection(task, monkeypatch):
    root, task_id = task
    register(root, {"work": "facts"})
    before = ledger(root, task_id)
    events = agy_events()
    events[-1]["result"]["response"] = RESULT
    calls = _simulate(monkeypatch, f"""
import sys
assert sys.stdin.buffer.read().decode().endswith("selected brief 提问")
sys.stdout.buffer.write({stream(events)!r})
""")
    token = ticket(root)
    output = xhost.consult_from_hook(root, selection=selection(), ticket=token)
    handoff_id = output["foreign"]["handoff_id"]
    state = core._load_state(root)
    handoff, = state["evidence_continuity"]["handoffs"]
    assert output["revision"] == state["revision"] and output["task_id"] == task_id
    assert handoff_id == output["external"]["handoff_id"] == handoff["id"]
    assert handoff["producer"] == "reviewer" and handoff["transport_agent_id_hash"] == lifecycle._session_id_hash(_event())
    assert output["ok"] and output["text"] == RESULT == xhost.result(root, handoff_id)["text"]
    assert output["usage"] == handoff["usage"] and output["usage"]["output_tokens"] == 2
    assert output["model"] == output["requested_model"] == GEMINI
    assert output["provider"] == "antigravity" and output["foreign"]["result_source"] == "foreign-runner"
    assert state["evidence_continuity"]["observations"][0]["provenance"] == "foreign-runner"
    after = ledger(root, task_id)
    assert after["next_evidence_dispatch"] == before["next_evidence_dispatch"]
    assert not after["children"] and not after["pending_authorized_spawns"]
    assert "ticket_hash" not in after[xhost.DIRECT_RUNS][handoff_id]
    assert token not in str(after) and "selected brief" not in str((after, output))
    with pytest.raises(ValueError, match="XHOST_CONTROLLER_TICKET_REQUIRED"):
        xhost.consult_from_hook(root, selection=selection(), ticket=token)
    assert calls == [("antigravity", GEMINI, xhost_runner.TIMEOUTS["reviewer"])]


def test_consult_custom_role_requires_explicit_provider_and_returns_observed_model(task, monkeypatch):
    root, task_id = task
    write(root, "expert", VALID + 'provider="claude"\nmodel="sonnet"')
    request = {"candidate": "C1", "requirement_refs": ["R1"], "custom_role": "expert", "external": {"prompt": "ask"}}
    calls = _simulate(monkeypatch, f"""
import sys
prompt = sys.stdin.buffer.read().decode()
assert "Private guidance" in prompt and prompt.endswith("ask")
sys.stdout.buffer.write({claude_result()!r})
""")
    with pytest.raises(ValueError, match="provider"):
        xhost.consult_from_hook(root, selection=request, ticket=ticket(root))
    request["external"]["provider"] = "claude"
    revision = core._load_state(root)["revision"]
    output = xhost.consult_from_hook(root, selection=request, ticket=ticket(root), base_revision=revision)
    assert output["ok"] and output["requested_model"] == "sonnet" and output["model"] == CLAUDE
    assert output["external"]["custom_role"] == "expert" and output["external"]["work"] == "facts"
    assert "Private guidance" not in str((output, ledger(root, task_id)))
    assert "next_evidence_dispatch" not in ledger(root, task_id)
    assert calls == [("claude", "sonnet", xhost_runner.TIMEOUTS["investigator"])]


def test_consult_cannot_exchange_tickets_or_reuse_a_stale_revision(task):
    root, _ = task
    revision = core._load_state(root)["revision"]
    reserve = xhost.issue_reservation_ticket(root, _event())
    token = ticket(root)
    with pytest.raises(ValueError, match="XHOST_CONTROLLER_TICKET_REQUIRED"):
        xhost.consult_from_hook(root, selection=selection(), ticket=reserve)
    with pytest.raises(ValueError, match="XHOST_CONTROLLER_TICKET_REQUIRED"):
        xhost.reserve_from_hook(root, role="reviewer", base_revision=revision, input_file="unused", ticket=token)
    with pytest.raises(core.ThalirisError, match="revision"):
        xhost.consult_from_hook(root, selection=selection(), ticket=token, base_revision=revision - 1)
    with pytest.raises(ValueError, match="XHOST_CONTROLLER_TICKET_REQUIRED"):
        xhost.consult_from_hook(root, selection=selection(), ticket=token)
    assert core._load_state(root)["revision"] == revision


def test_consult_denies_non_owners_and_native_overrides(task):
    root, _ = task
    for actor in ({"agent_id": "child"}, {"agent_type": "controller"}, {"session_id": "unknown"},
                  {"session_id": None}, {"readonly": True}, {"fenced": True}):
        with pytest.raises(ValueError, match="XHOST_CONTROLLER_REQUIRED"):
            xhost.issue_reservation_ticket(root, _event(**actor), consult=True)
    for bad in (None, {"next_dispatch": selection()}, selection(role="reviewer"), selection(work="implement"),
                selection(external={"provider": "claude", "model": "opus", "prompt": "private"})):
        with pytest.raises(ValueError):
            xhost.consult_from_hook(root, selection=bad, ticket=ticket(root))
    assert not xhost.live_handoffs(core._load_state(root))


def test_consult_refuses_frozen_constraint(constrained):
    root, _ = constrained
    with pytest.raises(ValueError, match="XHOST_ROUTE_REFUSED"):
        xhost.issue_reservation_ticket(root, _event(session_id="root"), consult=True)


def test_consult_refuses_single_agent(workspace):
    start(workspace, "single-agent")
    with pytest.raises(ValueError, match="XHOST_ROUTE_REFUSED"):
        xhost.issue_reservation_ticket(workspace, _event(session_id="first"), consult=True)


def test_consult_ticket_does_not_survive_closure(task):
    root, _ = task
    token = ticket(root)
    assert codex_adapter.task_close(root, core._load_state(root)["revision"])["ok"]
    with pytest.raises((ValueError, core.ThalirisError), match="XHOST_CONTROLLER_REQUIRED|not ACTIVE"):
        xhost.consult_from_hook(root, selection=selection(), ticket=token)
    assert not xhost.live_handoffs(core._load_state(root))


def test_consult_prebind_failure_leaves_no_reservation(task, monkeypatch):
    root, task_id = task
    monkeypatch.setattr(core, "bind_foreign_session", lambda *_: (None, False))
    with pytest.raises(ValueError, match="XHOST_FOREIGN_PREBIND_FAILED"):
        xhost.consult_from_hook(root, selection=selection(), ticket=ticket(root))
    assert not xhost.live_handoffs(core._load_state(root))
    assert not ledger(root, task_id).get(xhost.DIRECT_RUNS)


def test_consult_provider_failure_settles_without_disclosing_output(task, monkeypatch):
    root, _ = task
    calls = _simulate(monkeypatch, "import sys; sys.stdin.buffer.read(); print('secret'); sys.exit(7)")
    output = xhost.consult_from_hook(root, selection=selection(), ticket=ticket(root))
    state = core._load_state(root)
    assert len(calls) == 1 and not output["ok"] and "code 7" in output["diagnostic"]
    assert output["revision"] == state["revision"] and output["foreign"]["run_state"] == "cancelled"
    assert "text" not in output and "secret" not in str(output) and not xhost.live_handoffs(state)
    assert lifecycle.native_execution_closed(root)


def test_consult_disposal_suppresses_late_text_and_returns_current_revision(task, monkeypatch):
    root, task_id = task
    raw = stream(agy_events())
    _simulate(monkeypatch, f"import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write({raw!r})")
    parse = external_cli.parse

    def dispose_and_parse(*args):
        state = core._load_state(root)
        handoff, = xhost.live_handoffs(state)
        assert handoff["run_state"] == "bound"
        digest = task_authority.digest(lifecycle._lifecycle_path(root, task_id))
        assert lifecycle.task_dispose_dependency(root, handoff["id"], state["revision"], digest, "cancel this request")["ok"]
        return parse(*args)

    monkeypatch.setattr(external_cli, "parse", dispose_and_parse)
    output = xhost.consult_from_hook(root, selection=selection(), ticket=ticket(root))
    assert not output["ok"] and output["diagnostic"] == "cancelled" and "text" not in output
    assert output["revision"] == core._load_state(root)["revision"]
