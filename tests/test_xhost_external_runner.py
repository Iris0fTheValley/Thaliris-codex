"""Exercise the foreign runner with real pipes and synthetic provider protocols."""
from pathlib import Path
import sys

import pytest

from thaliris import core
from thaliris_codex import external_cli, lifecycle, task_authority, xhost, xhost_runner
from tests.test_cross_host import RESULT, evidence_task, task
from tests.test_evidence_continuity_adapter import _event
from tests.test_external_cli import CLAUDE, GEMINI, agy_events, claude_result, stream


@pytest.fixture(autouse=True)
def no_real_cli(monkeypatch):
    monkeypatch.setattr(external_cli, "executable", lambda *_, **kw: pytest.fail("unexpected CLI lookup"))
    monkeypatch.setattr(xhost_runner, "_claude_executable", lambda *_: pytest.fail("unexpected legacy launch"))


def _reservation(root, provider="antigravity", model=GEMINI):
    selection = {"work": "facts", "requirement_refs": ["R1"], "candidate": "text",
                 "external": {"provider": provider, "model": model, "prompt": "selected brief 提问"}}
    result = xhost.reserve(root, role="investigator", base_revision=core._load_state(root)["revision"],
                           selection=selection, owner_hash=lifecycle._session_id_hash(_event()))
    handoff = result["foreign"]["handoff_id"]
    return handoff, xhost.issue_launch_ticket(root, handoff, _event())


def _simulate(monkeypatch, script):
    calls = []

    def command(provider, model, timeout):
        calls.append((provider, model, timeout))
        return [sys.executable, "-I", "-c", script]

    monkeypatch.setattr(external_cli, "command", command)
    return calls


@pytest.fixture(params=["ordinary", "locked"])
def workspace_cleanup(request, monkeypatch, caplog):
    if request.param == "locked":
        cleanup = xhost_runner.tempfile.TemporaryDirectory.cleanup

        def locked(directory):
            cleanup(directory)  # Don't actually leave a test directory behind.
            if Path(directory.name).name.startswith("thaliris-xhost-"):
                raise PermissionError("private path")

        monkeypatch.setattr(xhost_runner.tempfile.TemporaryDirectory, "cleanup", locked)
    yield
    messages = [item.getMessage() for item in caplog.get_records("call")]
    assert ("External CLI temporary directory cleanup failed." in messages) == (request.param == "locked")
    assert "private path" not in str(messages)


def test_text_workspace_retries_only_removal_after_sharing_violation(monkeypatch, caplog):
    cleanup = xhost_runner.tempfile.TemporaryDirectory.cleanup
    attempts = []

    def busy_once(directory):
        attempts.append(directory.name)
        if len(attempts) == 1:
            error = PermissionError()
            error.winerror = 32
            raise error
        cleanup(directory)

    monkeypatch.setattr(xhost_runner.tempfile.TemporaryDirectory, "cleanup", busy_once)
    with pytest.raises(OSError, match="process shutdown"):
        with xhost_runner._text_workspace() as cwd:
            raise OSError("process shutdown")
    assert attempts == [cwd, cwd] and not Path(cwd).exists()
    assert "cleanup failed" not in caplog.text


@pytest.mark.parametrize("provider,model,observed", [("antigravity", GEMINI, GEMINI), ("claude", "sonnet", CLAUDE)])
def test_text_only_result_and_one_shot_transport(task, monkeypatch, provider, model, observed, workspace_cleanup):
    root, task_id = task
    handoff, ticket = _reservation(root, provider, model)
    text = " 答复\r\n" + RESULT + "\n"
    usage = {"output_tokens": 7, "input_tokens": core.LANE_COUNTER_MAX + 1}
    events = agy_events()
    events[-1]["result"].update(response=text, usage=usage)
    raw = stream(events) if provider == "antigravity" else claude_result(result=text, usage=usage)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "private")
    monkeypatch.setenv("THALIRIS_LAUNCH_TICKET", "private")
    calls = _simulate(monkeypatch, f"""
import os, sys
assert not os.listdir()
assert 'THALIRIS_LAUNCH_TICKET' not in os.environ and 'ANTHROPIC_API_KEY' not in os.environ
prompt = sys.stdin.buffer.read().decode()
assert prompt.endswith('selected brief 提问') and 'provider' not in prompt
sys.stdout.buffer.write({raw!r})
""")
    summary = xhost_runner.run(root, handoff, ticket)
    assert summary["ok"] and summary["text"] == text == xhost.result(root, handoff)["text"]
    assert summary["provider"] == provider and summary["model"] == observed and summary["requested_model"] == model
    assert summary["foreign"]["result_source"] == "foreign-runner"
    state = core._load_state(root)
    foreign = xhost.handoff_in(state, handoff)
    assert foreign["transport_agent_id_hash"] == lifecycle._session_id_hash(_event())
    assert state["evidence_continuity"]["observations"][0]["provenance"] == "foreign-runner"
    assert summary["usage"] == foreign["usage"]
    assert foreign["usage"]["output_tokens"] == 7 and foreign["usage"]["input_tokens"] is None
    assert foreign["usage"]["model"] == observed and foreign["usage"]["cost_usd"] is None
    with pytest.raises(ValueError, match="XHOST_LAUNCH_TICKET_REQUIRED"):
        xhost_runner.run(root, handoff, ticket)
    assert calls == [(provider, model, xhost_runner.TIMEOUTS["investigator"])]
    assert task_authority.check(root)["task_id"] == task_id


@pytest.mark.parametrize("script,diagnostic", [
    ("import sys; print('secret'); sys.exit(7)", "code 7"),
    ("print('secret')", "Unexpected"),
    ("print('secret' * 1000)", "output limit"),
    ("import time; time.sleep(30)", "timeout"),
])
def test_text_failure_never_publishes_unverified_output(task, monkeypatch, script, diagnostic, workspace_cleanup):
    root, _ = task
    handoff, ticket = _reservation(root)
    calls = _simulate(monkeypatch, "import sys; sys.stdin.buffer.read(); " + script)
    monkeypatch.setattr(xhost_runner, "_TEXT_STREAM_LIMIT", 512)
    monkeypatch.setitem(xhost_runner.TIMEOUTS, "investigator", 1)
    summary = xhost_runner.run(root, handoff, ticket)
    assert len(calls) == 1 and not summary["ok"] and diagnostic in summary["diagnostic"]
    foreign = xhost.handoff_in(core._load_state(root), handoff)
    assert foreign["run_state"] == "cancelled" and "result_sha256" not in foreign
    assert "secret" not in str((summary, foreign)) and "text" not in summary


def test_text_provider_must_match_handoff(task, monkeypatch):
    root, _ = task
    handoff, ticket = _reservation(root)
    monkeypatch.setattr(core, "foreign_body", lambda *_: '{"provider":"claude","model":"sonnet"}\nbrief')
    with pytest.raises(ValueError, match="XHOST_FOREIGN_PROMPT_INVALID"):
        xhost_runner.run(root, handoff, ticket)
    assert xhost.handoff_in(core._load_state(root), handoff)["run_state"] == "reserved"


def test_text_rejects_project_binary(task, monkeypatch):
    root, _ = task
    handoff, ticket = _reservation(root)
    path = root / "agy.exe"
    path.touch()
    monkeypatch.setattr(external_cli, "command", lambda *_: [str(path)])
    monkeypatch.setattr(xhost_runner, "_owned_process", lambda *_: pytest.fail("project binary launch"))
    summary = xhost_runner.run(root, handoff, ticket)
    assert not summary["ok"] and "untrusted" in summary["diagnostic"]


@pytest.mark.parametrize("provider,model", [("claude", "sonnet"), ("antigravity", GEMINI)])
def test_text_disposal_before_commit_suppresses_late_reply(task, monkeypatch, provider, model, workspace_cleanup):
    root, task_id = task
    handoff, ticket = _reservation(root, provider, model)
    raw = stream(agy_events()) if provider == "antigravity" else claude_result()
    _simulate(monkeypatch, f"import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write({raw!r})")
    parse = external_cli.parse

    def dispose_and_parse(*args):
        digest = task_authority.digest(lifecycle._lifecycle_path(root, task_id))
        revision = core._load_state(root)["revision"]
        assert lifecycle.task_dispose_dependency(root, handoff, revision, digest, "cancel this request")["ok"]
        return parse(*args)

    monkeypatch.setattr(external_cli, "parse", dispose_and_parse)
    summary = xhost_runner.run(root, handoff, ticket)
    assert not summary["ok"] and summary["diagnostic"] == "cancelled" and "text" not in summary
    assert "result_sha256" not in xhost.handoff_in(core._load_state(root), handoff)


def test_result_model_and_body_survive_archive(task, monkeypatch):
    root, task_id = task
    handoff, ticket = _reservation(root, "antigravity", GEMINI)
    events = agy_events()
    # A handoff with missing claims is retained in Core's diagnostics window.
    events[-1]["result"]["response"] += (
        '\n```thaliris-claims\n{"claims":[{"requirement":"R1","polarity":"supports",'
        '"text":"ok","evidence":"brief","basis":"read"}]}\n```\n')
    raw = stream(events)
    _simulate(monkeypatch, f"import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write({raw!r})")
    assert xhost_runner.run(root, handoff, ticket)["ok"]
    expected = xhost.result(root, handoff)
    # Make this run old enough to fall outside Core's recent-handoff window.
    with task_authority._lock(root):
        state = core._load_state(root, active=True)
        for i in range(20):
            item = {"id": f"later{i}", "parent_handoff_id": None, "candidate": "later",
                    "producer": "reviewer", "requirement_refs": ["R1"]}
            core._register_evidence_handoff(state, item)
            core.set_handoff_usage(state, item["id"], {"model": "m", "outcome": "completed"})
        monkeypatch.setattr(core, "STATE_ARCHIVE_HIGH_WATER_BYTES", 0)
        monkeypatch.setattr(core, "STATE_ARCHIVE_MIN_SAVINGS_BYTES", 0)
        lifecycle._write_evidence_reservation(root, state, lifecycle._lifecycle_path(root, task_id), None)
    assert handoff in core._index_map(core._load_state(root))["handoffs"]
    assert xhost.result(root, handoff) == expected
    assert handoff in core._index_map(core._load_state(root))["handoffs"]
