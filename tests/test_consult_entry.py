"""Exercise Controller discovery and the command surface, with synthetic providers."""
import json
import shlex

import pytest

from thaliris import core
from thaliris_codex import cli, external_cli, external_roles, lifecycle, xhost
from tests.test_cross_host import ABI, task, hook_command
from tests.test_custom_roles import VALID, write
from tests.test_evidence_continuity_adapter import _event, _identity, evidence_task
from tests.test_external_cli import GEMINI, agy_events, stream
from tests.test_xhost_external_runner import _simulate


def request():
    return {"candidate": "C1", "requirement_refs": ["R1"], "work": "ideate",
            "external": {"provider": "antigravity", "model": GEMINI,
                         "prompt": "独立想一个意外结尾。Keep a $literal & a \\backslash."}}


@pytest.fixture(autouse=True)
def fake_providers(monkeypatch):
    def locate(provider, **kwargs):
        if provider != "antigravity":
            raise RuntimeError("absent")
        return "mock-agy"
    monkeypatch.setattr(external_cli, "executable", locate)
    monkeypatch.setattr(external_cli, "_invoke", lambda *a: pytest.fail("No discovery request during routing"))
    monkeypatch.setattr(external_cli, "command", lambda *a: pytest.fail("Unexpected provider call"))


@pytest.mark.parametrize("inline", [True, False])
def test_direct_consult_through_hook_and_cli(task, monkeypatch, capsys, inline):
    root, task_id = task
    raw = json.dumps(request(), ensure_ascii=False)
    if inline:
        command = "consult --json '" + raw + "'"
    else:
        packet = root / "brief.json"
        packet.write_text(raw, encoding="utf8")
        command = f"consult --input '{packet.as_posix()}'"
    decision = hook_command(root, command)
    assert decision["permissionDecision"] == "allow", decision
    line = decision["updatedInput"]["command"]
    if inline:
        assert "utf8-base64:" in line and "独立" not in line
    args = ["--root", str(root), "--task-id", task_id, "consult", *shlex.split(line.split(" consult ", 1)[1])]
    calls = _simulate(monkeypatch, f"""
import sys
assert sys.stdin.buffer.read().decode().endswith({request()["external"]["prompt"]!r})
sys.stdout.buffer.write({stream(agy_events())!r})
""")
    assert cli.main(args) == 0
    reply = json.loads(capsys.readouterr().out)
    assert reply["model"] == GEMINI and reply["provider"] == "antigravity"
    assert reply["text"] == "答复" and reply["revision"] == core._load_state(root)["revision"]
    assert reply["foreign"]["handoff_id"] == reply["external"]["handoff_id"]
    assert not xhost.live_handoffs(core._load_state(root))
    assert cli.main(args) != 0 and len(calls) == 1
    assert "TICKET" in capsys.readouterr().out


def test_command_is_limited_to_controller(task):
    root, _ = task
    command = "consult --json '" + json.dumps(request()) + "'"
    for actor in ({"session_id": "stranger"}, {"readonly": True}, {"fenced": True},
                  {"agent_id": "child", "agent_type": "thaliris-investigator"}):
        assert hook_command(root, command, **actor)["permissionDecision"] == "deny"
    assert hook_command(root, command + " --xhost-ticket fake")["permissionDecision"] == "deny"
    unpinned = _event(tool_name="Bash", tool_input={"command": "thaliris " + command})
    assert "deny" in lifecycle.handle_hook(root, "PreToolUse", unpinned, ABI)
    assert not xhost.live_handoffs(core._load_state(root))


def test_discovery_on_entry_resume_and_compact_only_for_the_owner(task):
    root, _ = task
    write(root, "colleague", VALID.replace("facts", "ideate") + f'provider="antigravity"\nmodel="{GEMINI}"')
    entry = _event(cwd=str(root), tool_name="Bash", tool_input={
        "command": f"thaliris --root '{root}' task-start demo"})
    for event, payload in [("PostToolUse", entry), *[("SessionStart", _event(source=mode, cwd=str(root)))
                                                       for mode in ("resume", "compact")]]:
        context = lifecycle.handle_hook(root, event, payload, ABI)
        assert "consult --json" in context and "invite Gemini" in context, context
        assert "colleague" in context and "external.provider" in context
        assert "Local-only excludes cloud profiles" in context
        assert "Claude Code" not in context and "Private guidance" not in context
        for actor in ({"session_id": "other"}, {"readonly": True}, _identity("reviewer", "child")):
            assert "consult --json" not in lifecycle.handle_hook(root, event, {**payload, **actor}, ABI)
    assert "consult --json" not in lifecycle.handle_hook(root, "PostToolUse",
        _event(tool_name="Bash", tool_input={"command": "git status"}), ABI)


def test_upgrade_reaches_already_running_controller_once(task, monkeypatch):
    root, _ = task
    monkeypatch.setattr(external_cli, "executable", lambda *args, **kwargs: "mock")
    message = _event(cwd=str(root), prompt="a private user message")
    context = lifecycle.handle_hook(root, "UserPromptSubmit", message, ABI)
    assert "consult --json" in context and "Gemini" in context and "Claude Code" in context
    assert "a private user message" not in context
    assert len(json.loads(context)["hookSpecificOutput"]["additionalContext"].encode()) <= 1280
    assert "consult --json" not in lifecycle.handle_hook(root, "UserPromptSubmit", message, ABI)


def test_no_offer_when_not_usable(tmp_path, monkeypatch):
    for contract in [{"execution_mode": "single-agent"}, {"execution_mode": "delegated", "execution_constraint": "luna-only"}, {}]:
        assert not external_roles.local_providers(tmp_path, contract)
    def missing(*args, **kwargs):
        raise OSError
    monkeypatch.setattr(external_cli, "executable", missing)
    write(tmp_path, "colleague", VALID + f'provider="antigravity"\nmodel="{GEMINI}"')
    write(tmp_path, "native")
    notice = lifecycle._role_notice(tmp_path, {"contract": {"execution_mode": "delegated"}})
    assert "native" in notice and "colleague" not in notice and "consult" not in notice
