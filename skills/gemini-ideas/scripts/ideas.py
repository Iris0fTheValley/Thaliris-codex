"""Send one UTF-8 text brief to a signed-in Antigravity CLI."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import UUID


PREFIX = ("Text ideation only. Answer directly from the brief. "
          "Do not use tools, files, links, external context or subagents.\n\n")
DEFAULT_TIMEOUT = 300


def conversation_id(value):
    if str(UUID(value)) != value:
        raise ValueError("Expected a canonical conversation UUID")
    return value


def parse_run(output, model, conversation):
    events = [json.loads(line) for line in output.splitlines() if line.strip()]
    if len(events) < 2 or events[0]["event"] != "init" or events[-1]["event"] != "result":
        raise ValueError
    init = events[0]["init"]
    if init["permission_mode"] != "strict" or init["model"] != model:
        raise RuntimeError("Unexpected model or permission mode. Discarding response.")
    for event in events[1:-1]:
        step = event.get("step_update", {})
        if (event["event"] != "step_update" or "tool_name" in step or "tool_info" in step
                or "subagent_info" in step or step.get("conversation_id") != events[0]["conversation_id"]
                or step["step_type"] not in {"user_input", "agent_response", "system_message", "checkpoint"}):
            raise RuntimeError("Unexpected activity in text-only run. Discarding response.")
    result = events[-1]["result"]
    if result["status"] != "SUCCESS" or result.get("error"):
        raise RuntimeError("Gemini did not complete the turn. Check agy sign-in and quota.")
    cid = conversation_id(result["conversation_id"])
    if cid != events[0]["conversation_id"] or (conversation and conversation != cid):
        raise RuntimeError("Conversation mismatch. Discarding response.")
    if not isinstance(result["response"], str) or not result["response"].strip():
        raise ValueError
    return {"model": model, "conversation_id": cid, "response": result["response"],
            "usage": result.get("usage"), "duration_seconds": result.get("duration_seconds")}


def ask(brief, model, conversation=None, timeout=DEFAULT_TIMEOUT):
    executable = shutil.which("agy.exe" if sys.platform == "win32" else "agy")
    if not executable:
        raise RuntimeError("Antigravity CLI (agy) is missing from PATH.")
    command = [
        executable, "--no-server", "--disable-slash-commands",
        "--settings", '{"toolPermission":"strict","allowNonWorkspaceAccess":false}',
        "--model", model, "--output-format", "stream-json", "--print-timeout", f"{timeout}s",
    ]
    if conversation:
        command.extend(["--conversation", conversation])
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="ideas-") as folder:
        run = subprocess.run(command, cwd=folder, input=(PREFIX + brief).encode("utf-8"),
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout + 15)
    if run.returncode:
        raise RuntimeError(f"agy exited with code {run.returncode}. Check CLI version, model and login.")
    reply = parse_run(run.stdout, model, conversation)
    reply["elapsed_seconds"] = round(time.monotonic() - start, 3)
    return reply


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Gemini model ID from agy models")
    parser.add_argument("--conversation", type=conversation_id, help="ID from this brief's earlier reply")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="Turn timeout in seconds (1-600)")
    args = parser.parse_args()
    if not re.fullmatch(r"gemini-[a-z0-9-]+", args.model) or "orchestrator" in args.model:
        parser.error("Supply a non-orchestrator Gemini model ID.")
    if not 1 <= args.timeout <= 600:
        parser.error("Timeout must be 1-600 seconds.")
    if sys.stdin.isatty():
        parser.error("Pipe a UTF-8 brief to stdin.")
    try:
        data = sys.stdin.buffer.read(65537)
        brief = data.decode("utf-8-sig")
        if len(data) > 65536 or not brief.strip():
            parser.error("Supply 1-65536 bytes of nonblank UTF-8 text.")
        reply = ask(brief, args.model, args.conversation, args.timeout)
        sys.stdout.buffer.write((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
    except subprocess.TimeoutExpired:
        sys.exit("agy exceeded the time limit. Remote completion unknown. No automatic retry.")
    except OSError:
        sys.exit("Local I/O failed. Check agy and temporary directory access.")
    except RuntimeError as exc:
        sys.exit(str(exc))
    except (KeyError, TypeError, AttributeError, ValueError):
        sys.exit("Invalid UTF-8 brief or unexpected agy event stream.")


if __name__ == "__main__":
    main()
