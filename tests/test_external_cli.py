"""No provider or login is used, including for discovery tests."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from thaliris_codex import external_cli as cli


GEMINI = "gemini-3.8-flash-medium"
CLAUDE = "claude-sonnet-4-6"


@pytest.fixture(autouse=True)
def fake_installation(monkeypatch, tmp_path):
    # Never resolve a provider executable on the developer's machine.
    monkeypatch.setattr(cli.shutil, "which", lambda name: str(tmp_path / name))


def agy_events():
    return [
        {"event": "init", "conversation_id": "one", "init": {"model": GEMINI, "permission_mode": "strict"}},
        {"event": "step_update", "step_update": {"conversation_id": "one", "step_type": "agent_response"}},
        {"event": "result", "result": {"conversation_id": "one", "status": "SUCCESS", "response": "答复",
                                       "usage": {"output_tokens": 2, "untrusted": "ignore"}}},
    ]


def stream(events):
    return "\r\n".join(json.dumps(event, ensure_ascii=False) for event in events).encode()


def claude_result(**changes):
    obj = {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1,
           "result": "答复", "modelUsage": {CLAUDE: {"outputTokens": 2}}, **changes}
    return json.dumps(obj).encode()


def test_discovery(monkeypatch):
    calls = []

    def models(argv, data, timeout):
        calls.append((Path(argv[0]).stem, argv[1:], data, timeout))
        return (f"Fetching available models...\n{GEMINI}\tGemini 3.8 Flash (Medium)\n"
                f" {GEMINI}\ngemini-pro-orchestrator\nclaude-opus-4-6    Claude Opus\n"
                "gpt-oss-120b\nError: gemini-pro\n").encode()

    monkeypatch.setattr(cli, "_invoke", models)
    assert set(cli.discover("claude")) == {"haiku", "opus", "sonnet", "fable"}
    assert not calls
    assert cli.discover("antigravity") == [GEMINI, "claude-opus-4-6", "gpt-oss-120b"]
    assert calls == [("agy", ["models"], b"", 30)]
    monkeypatch.setattr(cli, "_invoke", lambda *_: b"Error: login at secret-url")
    with pytest.raises(RuntimeError, match="agy models") as exc:
        cli.discover("antigravity")
    assert "secret-url" not in str(exc.value)


def test_absent_or_workspace_binary(monkeypatch, tmp_path):
    # Even when the CLI caller is outside --root, never launch a project copy.
    with pytest.raises(RuntimeError, match="PATH"):
        cli.discover("antigravity", root=tmp_path)
    for found in (None, str(Path.cwd() / "claude.exe")):
        monkeypatch.setattr(cli.shutil, "which", lambda name: found)
        with pytest.raises(RuntimeError, match="PATH"):
            cli.discover("claude")
    cli.validate_model("claude", CLAUDE)  # offline even without installation


@pytest.mark.parametrize("provider,model", [
    ("unknown", "opus"), ("claude", GEMINI), ("claude", "auto"), ("claude", "opusplan"),
    ("claude", "claude-sonnet"),
    ("claude", "--dangerously-skip-permissions"), ("antigravity", "gemini-pro-orchestrator"),
    ("antigravity", "gemini-a\n--server"), ("antigravity", "gemini-../a"), ("antigravity", None),
])
def test_reject_unsupported_model(provider, model):
    with pytest.raises(ValueError):
        cli.validate_model(provider, model)


@pytest.mark.parametrize("provider,model", [("antigravity", GEMINI), ("claude", "sonnet"), ("claude", CLAUDE)])
def test_one_text_only_call(provider, model):
    calls = []

    def invoke(argv, data, timeout):
        calls.append(argv)
        assert "问题" not in str(argv) and data.decode().endswith("问题") and timeout == 12
        assert argv[argv.index("--model") + 1] == model and "--disable-slash-commands" in argv
        settings = json.loads(argv[argv.index("--settings") + 1])
        if provider == "claude":
            assert argv[argv.index("--tools") + 1] == ""
            assert {"--strict-mcp-config", "--safe-mode", "--no-session-persistence", "mcp__*"} <= set(argv)
            assert settings["disableAllHooks"]
            return claude_result()
        assert "--no-server" in argv and "--print-timeout" in argv
        assert settings["toolPermission"] == "strict" and not settings["allowNonWorkspaceAccess"]
        return stream(agy_events())

    raw = invoke(cli.command(provider, model, 12), cli.encode_prompt("问题"), 12)
    result = cli.parse(provider, model, raw)
    assert len(calls) == 1 and result["response"] == "答复"
    assert result["model"] == (GEMINI if provider == "antigravity" else CLAUDE)
    if provider == "antigravity":
        assert result["usage"] == {"output_tokens": 2}


@pytest.mark.parametrize("index,changes", [
    (0, {"permission_mode": "auto"}), (0, {"model": "gemini-other"}),
    (1, {"step_type": "tool"}), (1, {"tool_name": "read"}), (1, {"subagent_info": {}}),
    (1, {"conversation_id": "two"}), (2, {"conversation_id": "two"}),
    (2, {"error": "secret-url"}), (2, {"status": "ERROR"}), (2, {"response": " "}),
])
def test_agy_rejects_unexpected_activity(index, changes):
    events = agy_events()
    event = events[index]
    event[event["event"]].update(changes)
    with pytest.raises(RuntimeError) as exc:
        cli.parse("antigravity", GEMINI, stream(events))
    assert "secret-url" not in str(exc.value)


@pytest.mark.parametrize("changes", [
    {"modelUsage": {}}, {"modelUsage": {"claude-opus-4": {}}},
    {"modelUsage": {CLAUDE: {}, "claude-haiku-4": {}}}, {"num_turns": 2},
    {"is_error": True}, {"permission_denials": [{"tool_name": "Read"}]}, {"result": None},
    {"result": "\ud800"},
])
def test_claude_rejects_errors_or_ambiguous_identity(changes):
    with pytest.raises(RuntimeError):
        cli.parse("claude", "sonnet", claude_result(**changes))
    with pytest.raises(RuntimeError, match="different model"):
        cli.parse("claude", "claude-sonnet-4-5", claude_result())


def test_invalid_inputs_or_output(monkeypatch):
    monkeypatch.setattr(cli, "_invoke", lambda *_: pytest.fail("unexpected launch"))
    for prompt, timeout in [("", 10), ("test", 0), ("test", True)]:
        with pytest.raises(ValueError):
            cli.encode_prompt(prompt)
            cli.command("claude", "opus", timeout)
    for output in (b"\xff", b"\n", b"{}", stream(agy_events()[:-1])):
        with pytest.raises(RuntimeError):
            cli.parse("antigravity", GEMINI, output)


def test_owned_process_isolated_and_removed(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "private")
    monkeypatch.setenv("THALIRIS_LAUNCH_TICKET", "private")
    script = ("import os,json,sys; print(json.dumps([os.getcwd(),os.listdir(),"
              "os.getenv('ANTHROPIC_API_KEY'),os.getenv('THALIRIS_LAUNCH_TICKET'),"
              "sys.stdin.buffer.read().decode()]))")
    output = cli._invoke([sys.executable, "-I", "-c", script], "问题".encode(), 10)
    cwd, files, key, ticket, prompt = json.loads(output)
    assert files == [] and not Path(cwd).exists() and prompt == "问题"
    assert key is ticket is None and os.environ["ANTHROPIC_API_KEY"] == "private"


def test_owned_process_failure_hides_diagnostics_and_does_not_retry(monkeypatch):
    from thaliris_codex import xhost_runner

    calls = []

    def timeout(*args):
        calls.append(args)
        raise subprocess.TimeoutExpired("secret command", 2)

    with pytest.raises(RuntimeError, match="code 7") as exc:
        cli._invoke([sys.executable, "-I", "-c", "import sys;sys.exit(7)"], b"", 10)
    assert "sys.exit" not in str(exc.value)
    with pytest.raises(RuntimeError, match="timed out"):
        cli._invoke([sys.executable, "-I", "-c", "import time;time.sleep(15)"], b"", 1)
    monkeypatch.setattr(xhost_runner, "_owned_process", timeout)
    with pytest.raises(RuntimeError, match="timed out") as exc:
        cli.discover("antigravity")
    assert len(calls) == 1 and "secret" not in str(exc.value)
