"""Single-turn text workers. Authentication stays with each installed CLI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


_ALIASES = ("sonnet", "opus", "haiku", "fable")
_AGY_ID = re.compile(r"(?:gemini|claude|gpt)-[a-z0-9]+(?:[.-][a-z0-9]+)*")
_CLAUDE_ID = re.compile(r"claude-(?=[a-z0-9-]*[0-9])[a-z0-9]+(?:-[a-z0-9]+)*")
_ENV_KEYS = (
    "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "LOCALAPPDATA", "APPDATA",
    "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
)
_PREFIX = "Answer from the supplied text only. Do not use tools, files, links or subagents.\n\n"


def _name(provider: str) -> str:
    if provider == "antigravity":
        return "agy"
    if provider == "claude":
        return "claude"
    raise ValueError("Expected antigravity or claude.")


def executable(provider: str, *, root: Path | None = None) -> str:
    name = _name(provider)
    found = shutil.which(name + ".exe" if os.name == "nt" else name)
    if found:
        path = Path(found).resolve()
        if (not path.is_relative_to(Path.cwd()) and (root is None or not path.is_relative_to(root.resolve()))
                and (os.name != "nt" or path.suffix.lower() == ".exe")):
            return str(path)
    raise RuntimeError(f"Install the native {name} CLI on PATH outside the working directory.")


def validate_model(provider: str, model: str) -> None:
    _name(provider)
    if isinstance(model, str) and len(model) <= 128:
        if provider == "antigravity":
            if _AGY_ID.fullmatch(model) and "orchestrator" not in model:
                return
        elif model in _ALIASES or _CLAUDE_ID.fullmatch(model):
            return
    raise ValueError(f"Invalid {provider} model. Select a single model ID or supported alias.")


def environment() -> dict[str, str]:
    return {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}


def encode_prompt(prompt: str) -> bytes:
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Supply a nonblank text prompt.")
    return (_PREFIX + prompt).encode("utf-8")


def _invoke(argv: list[str], data: bytes, timeout: int) -> bytes:
    # Reuse process-tree cleanup, including embedded language servers on timeout.
    from .xhost_runner import _owned_process

    name = Path(argv[0]).name
    try:
        with tempfile.TemporaryDirectory(prefix="thaliris-text-") as cwd:
            with _owned_process(argv, cwd, environment()) as process:
                output, _ = process.communicate(data, timeout=timeout)
                if process.returncode:
                    raise RuntimeError(
                        f"{name} exited with code {process.returncode}. Check CLI version, "
                        "sign-in, account eligibility, model access and quota."
                    )
        return output
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{name} timed out. Remote completion unknown. No retry attempted.") from None
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError(f"Check {name} installation and temporary directory access.") from None


def discover(provider: str, *, root: Path | None = None) -> list[str]:
    """Claude aliases are offline choices only. Never probe Claude for discovery."""
    program = executable(provider, root=root)
    if provider == "claude":
        return list(_ALIASES)
    try:
        output = _invoke([program, "models"], b"", 30).decode("utf-8-sig")
    except UnicodeError:
        raise RuntimeError("Expected UTF-8 output from agy models. Check CLI version.") from None
    models = {}
    for line in output.splitlines():
        if line.strip():
            model = line.split(maxsplit=1)[0]
            try:
                validate_model(provider, model)
            except ValueError:
                continue
            models[model] = None
    if not models:
        raise RuntimeError("No supported individual model IDs found. Check agy models and account eligibility.")
    return list(models)


def _antigravity(output: str, model: str) -> tuple[str, str, dict | None]:
    first, *steps, last = [json.loads(line) for line in output.split("\n") if line.strip()]
    if first["event"] != "init" or last["event"] != "result":
        raise ValueError
    init, result = first["init"], last["result"]
    cid = first["conversation_id"]
    if init["model"] != model or init["permission_mode"] != "strict":
        raise RuntimeError("agy reported a different model or permission mode. Response discarded.")
    if not isinstance(cid, str) or not cid or result["conversation_id"] != cid:
        raise ValueError
    for event in steps:
        step = event.get("step_update", {})
        if (event["event"] != "step_update" or step.get("conversation_id") != cid
                or step.get("step_type") not in {"user_input", "agent_response", "system_message", "checkpoint"}
                or {"tool_name", "tool_info", "subagent_info"}.intersection(step)):
            raise RuntimeError("Unexpected activity in text-only agy run. Response discarded.")
    if result["status"] != "SUCCESS" or result.get("error") or result.get("num_turns", 1) != 1:
        raise RuntimeError("agy did not complete one turn. Check sign-in, account eligibility and quota.")
    return init["model"], result["response"], result.get("usage")


def _claude(output: str, model: str) -> tuple[str, str, dict | None]:
    result = json.loads(output)
    if (result["type"] != "result" or result["subtype"] != "success" or result["is_error"] is not False
            or result.get("permission_denials") or result.get("num_turns", 1) != 1):
        raise RuntimeError("Claude did not complete one text-only turn. Check sign-in, model access and quota.")
    usage = result["modelUsage"]
    if not isinstance(usage, dict) or len(usage) != 1:
        raise RuntimeError("Claude reported no single model. Response discarded.")
    observed = next(iter(usage))
    if len(observed) > 128 or not _CLAUDE_ID.fullmatch(observed) or not (
        observed == model or (model in _ALIASES and observed.startswith(f"claude-{model}-"))
    ):
        raise RuntimeError("Claude reported a different model. Response discarded.")
    return observed, result["result"], result.get("usage")


def command(provider: str, model: str, timeout: int = 300) -> list[str]:
    validate_model(provider, model)
    if type(timeout) is not int or not 1 <= timeout <= 3600:
        raise ValueError("Timeout must be 1–3600 seconds.")
    args = [executable(provider), "--model", model, "--disable-slash-commands"]
    if provider == "antigravity":
        args += ["--no-server", "--settings",
                 '{"toolPermission":"strict","allowNonWorkspaceAccess":false}',
                 "--output-format", "stream-json", "--print-timeout", f"{timeout}s"]
    else:
        args += ["-p", "--tools", "", "--strict-mcp-config", "--disallowedTools", "mcp__*",
                 "--safe-mode", "--settings", '{"disableAllHooks":true}', "--permission-mode", "dontAsk",
                 "--no-session-persistence", "--max-turns", "1", "--output-format", "json"]
    return args


def parse(provider: str, model: str, stdout: bytes) -> dict:
    validate_model(provider, model)
    parser = _antigravity if provider == "antigravity" else _claude
    try:
        observed, response, usage = parser(stdout.decode("utf-8-sig"), model)
        if not isinstance(response, str) or not response.strip():
            raise ValueError
        response.encode("utf-8")  # Reject escaped lone surrogates before the caller persists the reply.
        reply = {"response": response, "model": observed}
        if isinstance(usage, dict):
            reply["usage"] = {key: value for key, value in usage.items()
                              if key.endswith("_tokens") and type(value) is int and value >= 0}
        return reply
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        raise RuntimeError(f"Unexpected {provider} response. Check the CLI version and output format.") from None
