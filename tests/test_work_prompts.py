"""Exercise personal preferences on the actual managed Hook path."""
import hashlib
import json
import os

import pytest

from thaliris_codex import codex_app_server, dispatch, lifecycle, work_prompts
from tests.test_dispatch_by_work import register
from tests.test_evidence_continuity_adapter import (
    _event, _identity, _opaque_request, _register_requirement, evidence_task,
)
from tests.test_native_spawn_identity import CALL, CHILD, NAME, THREAD, TURN, NativeReader, activity, ledger


@pytest.fixture
def config():
    path = work_prompts._home() / ".thaliris" / "work-prompts.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({work: f"[private/{work}] 雪" for work in dispatch.WORK_ROLES}), encoding="utf-8")
    return path


def reserve(root, work):
    _register_requirement(root)
    result = register(root, {"work": work})
    assert "[private/" not in json.dumps(result)
    role = dispatch.WORK_ROLES[work]
    request = _opaque_request(role)
    raw = lifecycle.handle_hook(root, "PreToolUse", request)
    assert "[private/" not in raw
    if raw:
        assert json.loads(raw)["hookSpecificOutput"]["updatedInput"]["message"] == request["tool_input"]["message"]
    return request, _identity(role, "recipient")


def correlate(root, request):
    raw = lifecycle.handle_hook(root, "PostToolUse", {
        **request, "tool_response": {"agent_id": "recipient", "nickname": None}})
    assert "[private/" not in raw


def check_output(raw, event, work):
    output = json.loads(raw)["hookSpecificOutput"]
    assert output["hookEventName"] == event
    text = output["additionalContext"]
    assert json.loads(text.splitlines()[1])["work"] == work
    assert text.endswith(f"[private/{work}] 雪") and text.count("[private/") == 1
    assert "gAAAA" not in text
    return output


def read(child):
    return {**child, "tool_name": "Bash", "tool_input": {"command": "Get-Content README.md"}}


@pytest.mark.parametrize("work", list(dispatch.WORK_ROLES))
def test_bound_start_uses_only_verified_work_once(evidence_task, config, work):
    root, task_id = evidence_task
    request, child = reserve(root, work)
    correlate(root, request)
    out = check_output(lifecycle.handle_hook(root, "SubagentStart", child), "SubagentStart", work)
    assert set(out) == {"hookEventName", "additionalContext"}
    assert ledger(root, task_id)["children"][-1]["payload_hash"] == hashlib.sha256(
        request["tool_input"]["message"].encode()).hexdigest()
    for event in ("PreToolUse", "PostToolUse"):
        assert not lifecycle.handle_hook(root, event, read(child))
    assert "[private/" not in lifecycle.handle_hook(root, "SessionStart", _event(source="compact"))
    assert all(b"[private/" not in path.read_bytes() for path in (root / ".context").rglob("*") if path.is_file())


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse"])
def test_late_binding_only_exact_live_child_receives_preference(evidence_task, config, event):
    root, task_id = evidence_task
    request, child = reserve(root, "review")
    assert not lifecycle.handle_hook(root, "SubagentStart", child)
    assert not lifecycle.handle_hook(root, "PreToolUse", read(child))
    correlate(root, request)
    assert ledger(root, task_id)["children"][-1]["work_prompt_pending"]
    for invalid in ({"agent_id": "other"}, {"agent_type": "thaliris-implementer"}, {"fenced": True},
                    {"session_id": "other"}, {"turn_id": None}):
        assert "[private/" not in lifecycle.handle_hook(root, event, read({**child, **invalid}))
    denied = lifecycle.handle_hook(root, "PreToolUse", {**child, "tool_name": "Bash",
                                                        "tool_input": {"command": "Set-Content a b"}})
    assert "READONLY" in denied and "[private/" not in denied
    check_output(lifecycle.handle_hook(root, event, read(child)), event, "review")
    assert "work_prompt_pending" not in ledger(root, task_id)["children"][-1]
    assert not lifecycle.handle_hook(root, "PreToolUse", read(child))
    assert not lifecycle.handle_hook(root, "PostToolUse", read(child))
    assert "[private/" not in lifecycle.handle_hook(root, "SessionStart", _event(source="compact"))
    check_output(lifecycle.handle_hook(root, "SessionStart", {**child, "source": "compact"}), "SessionStart", "review")


def test_late_pretool_preserves_argument_update_and_excludes_nested_scanner(evidence_task, config):
    root, _ = evidence_task
    request, child = reserve(root, "implement")
    assert not lifecycle.handle_hook(root, "SubagentStart", child)
    correlate(root, request)
    scanner = {**_opaque_request("investigator"), **child}
    out = check_output(lifecycle.handle_hook(root, "PreToolUse", scanner), "PreToolUse", "implement")
    assert out["permissionDecision"] == "allow"
    assert "[private/" not in json.dumps(out["updatedInput"])
    assert out["updatedInput"]["message"] == scanner["tool_input"]["message"]
    assert "[private/" not in lifecycle.handle_hook(root, "PostToolUse",
        {**scanner, "tool_response": {"agent_id": "scanner", "nickname": None}})
    nested = _identity("investigator", "scanner")
    assert not lifecycle.handle_hook(root, "SubagentStart", nested)
    assert not lifecycle.handle_hook(root, "PreToolUse", read(nested))
    assert not lifecycle.handle_hook(root, "SessionStart", {**nested, "source": "compact"})


def test_no_role_or_message_inference_and_no_child_planting(evidence_task, config):
    root, _ = evidence_task
    _register_requirement(root)
    register(root, {"role": "implementer"})
    request = _opaque_request(message="work=implement")
    assert "[private/" not in lifecycle.handle_hook(root, "PreToolUse", request)
    correlate(root, request)
    child = _identity("implementer", "recipient")
    raw = lifecycle.handle_hook(root, "SubagentStart", child)
    assert "requirement_refs" in raw and "[private/" not in raw
    assert not lifecycle.handle_hook(root, "PreToolUse", read(child))
    assert "CONTROL_STATE" in lifecycle.handle_hook(root, "PreToolUse", {
        **child, "tool_name": "Bash", "tool_input": {"command": f"Set-Content '{config}' forged"}})
    assert not lifecycle.handle_hook(root, "SubagentStart", _identity("worker", "generic"))


@pytest.mark.parametrize("call", [CALL, "wrong-call"])
def test_v2_opaque_spawn_needs_exact_native_activity(evidence_task, config, monkeypatch, call):
    root, _ = evidence_task
    _register_requirement(root)
    register(root, {"work": "design"})
    request = {**_opaque_request("focused-implementer"), "tool_name": "collaborationspawn_agent", "tool_use_id": CALL}
    assert "[private/" not in lifecycle.handle_hook(root, "PreToolUse", request)
    child = _identity("focused-implementer", CHILD)
    assert not lifecycle.handle_hook(root, "SubagentStart", child)
    reader = NativeReader([{"data": [activity(id=call)]}])
    monkeypatch.setattr(codex_app_server, "_native_lifecycle_client", lambda _home: reader)
    native = codex_app_server.native_spawn_identity
    monkeypatch.setattr(codex_app_server, "native_spawn_identity", lambda home, payload, name, **kwargs:
        native(home, {**payload, "session_id": THREAD, "turn_id": TURN}, name, **kwargs))
    raw = lifecycle.handle_hook(root, "PostToolUse", {**request, "tool_response": {"task_name": NAME}})
    assert "[private/" not in raw
    child_output = lifecycle.handle_hook(root, "PreToolUse", read(child))
    if call == CALL:
        check_output(child_output, "PreToolUse", "design")
    else:
        assert not child_output


@pytest.mark.parametrize("data", [
    b"{", b"[]", b"\xff", b'{"design":"a","design":"b"}', b'{"*":"b"}',
    b'[["design","a"]]', b'{"design":"a","review":NaN}', b'{"design":"a"} trailing',
    b'{"design":"   "}', b'{"design":1}', b'{"design":"\\ud800"}', b'{"design":"a\\u0000b"}',
    b'{"design":"' + b"x" * 2049 + b'"}', b'{"design":"a"}' + b" " * 32768,
])
def test_invalid_preferences_are_silent(tmp_path, config, data):
    config.write_bytes(data)
    assert not work_prompts.context(tmp_path, "design")


@pytest.mark.parametrize("entry", [
    '"*":"private"', '"design":"private","design":"second","design":"third"',
    '"design":null,"de\\u0073ign":"private"', '"design":"private","design":null',
    '"design":"   "', '"design":"\\ud800"', '"design":"a\\u0000b"', '"design":' + "9" * 4500,
    '"design":"' + "雪" * 683 + '"', '"design":{"review":"private"}', '"design":["private"]',
])
def test_bad_entry_does_not_hide_other_work(tmp_path, config, entry):
    config.write_text('{' + entry + ',"review":"valid"}', encoding="utf-8")
    assert work_prompts.context(tmp_path, "review").endswith("\nvalid")
    assert not work_prompts.context(tmp_path, "design")
    assert not work_prompts.context(tmp_path, "*")


def test_owner_notice_is_actionable_and_private(tmp_path, config):
    assert not work_prompts.owner_notice(tmp_path)
    config.write_bytes(b'{"review":"private","secret":"private"}')
    notice = work_prompts.owner_notice(tmp_path)
    assert "entry 2, unknown work key" in notice
    assert all(text not in notice for text in ("secret", "private", "review", "\n", str(config)))
    config.write_bytes(b'{"review":"private"')
    assert "expected UTF-8 JSON" in work_prompts.owner_notice(tmp_path)
    config.write_bytes(b" " * (work_prompts.MAX_FILE_BYTES + 1))
    assert "32 KiB" in work_prompts.owner_notice(tmp_path)
    config.unlink()
    assert not work_prompts.owner_notice(tmp_path)


def test_mixed_file_separates_child_text_and_owner_diagnostic(evidence_task, config):
    root, _ = evidence_task
    config.write_text('{"review":"[private/review] 雪","secret-name":"[private/unknown]"}', encoding="utf-8")
    request, child = reserve(root, "review")
    correlate(root, request)
    raw = lifecycle.handle_hook(root, "SubagentStart", child)
    check_output(raw, "SubagentStart", "review")
    assert "work-prompts.json" not in raw and "secret-name" not in raw
    owner = lifecycle.handle_hook(root, "SessionStart", _event(source="resume"))
    assert "entry 2, unknown work key" in owner
    assert "[private/" not in owner and "secret-name" not in owner


def test_only_user_home_regular_file(tmp_path, config, monkeypatch):
    other = tmp_path / ".thaliris" / config.name
    other.parent.mkdir()
    other.write_bytes(config.read_bytes())
    monkeypatch.setenv("THALIRIS_HOME", str(other.parent))
    monkeypatch.setenv("CODEX_HOME", str(other.parent))
    config.unlink()
    assert not work_prompts.context(tmp_path, "review")
    os.link(other, config)
    assert not work_prompts.context(tmp_path, "review")
    assert "permissions" in work_prompts.owner_notice(tmp_path)
    monkeypatch.setattr(work_prompts, "_home", lambda: tmp_path)
    config.unlink()
    assert not work_prompts.context(tmp_path, "review")
