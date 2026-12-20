"""Offline tests using the agy stream-json protocol."""

import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ideas
sys.path.pop(0)


MODEL = "gemini-test-high"
CID = "92b659c2-25bf-4781-9c71-a2bc34d0e796"
BRIEF = "/edit\n一滴雨 $(echo test)"


def stream(*steps, **overrides):
    result = dict(conversation_id=CID, status="SUCCESS", response="纸船")
    result.update(overrides)
    events = [
        dict(event="init", conversation_id=CID, init=dict(model=MODEL, permission_mode="strict")),
        *(dict(event="step_update", step_update={"conversation_id": CID, **step}) for step in steps),
        dict(event="result", result=result),
    ]
    return b"\n".join(json.dumps(event).encode() for event in events)


class IdeasTests(unittest.TestCase):
    def test_text_is_stdin_and_only_explicit_id_resumes(self):
        folders = []

        def fake_run(command, **kwargs):
            cwd = Path(kwargs["cwd"])
            folders.append(cwd)
            self.assertEqual(list(cwd.iterdir()), [])
            self.assertEqual(kwargs["input"].decode(), ideas.PREFIX + BRIEF)
            self.assertNotIn(BRIEF, " ".join(command))
            self.assertIn("--disable-slash-commands", command)
            self.assertNotIn("--dangerously-skip-permissions", command)
            self.assertNotIn("--continue", command)
            self.assertEqual(json.loads(command[command.index("--settings") + 1])["toolPermission"], "strict")
            self.assertGreater(kwargs["timeout"], 0)
            return subprocess.CompletedProcess(command, 0, stdout=stream(dict(step_type="agent_response")))

        with patch("ideas.shutil.which", return_value="agy"), patch("ideas.subprocess.run", side_effect=fake_run) as run:
            result = ideas.ask(BRIEF, MODEL)
            self.assertEqual(result["response"], "纸船")
            self.assertNotIn("--conversation", run.call_args.args[0])
            ideas.ask(BRIEF, MODEL, result["conversation_id"])
            self.assertEqual(run.call_args.args[0][-2:], ["--conversation", CID])
        self.assertNotEqual(*folders)
        self.assertFalse(any(path.exists() for path in folders))

    def test_reject_incomplete_or_wrong_session(self):
        for data in (b"", stream(status="ERROR"), stream(response=" "), stream() + b"\n{}",
                     stream().replace(b"strict", b"auto"), stream().replace(b"gemini-test", b"other")):
            with self.subTest(data=data), self.assertRaises((RuntimeError, ValueError, KeyError)):
                ideas.parse_run(data, MODEL, None)
        with self.assertRaises(RuntimeError):
            ideas.parse_run(stream(), MODEL, CID[::-1])

    def test_resumed_session_can_emit_system_messages(self):
        output = stream(dict(step_type="system_message"), dict(step_type="agent_response"))
        self.assertEqual(ideas.parse_run(output, MODEL, CID)["response"], "纸船")

    def test_reject_tool_and_subagent_steps(self):
        for step in (dict(step_type="tool"), dict(step_type="agent_response", tool_info={}),
                     dict(step_type="checkpoint", subagent_info={})):
            with self.subTest(step=step), self.assertRaises(RuntimeError):
                ideas.parse_run(stream(step), MODEL, None)

    def test_cli_validates_before_launch(self):
        for args, data in [(["--conversation", "latest"], b"x"), (["--timeout", "0"], b"x"),
                           (["--model", "other"], b"x"), ([], b"x" * 65537), ([], b" "), ([], b"\xff")]:
            with self.subTest(args=args), patch("sys.argv", ["ideas", "--model", MODEL, *args]), \
                    patch("sys.stdin", io.TextIOWrapper(io.BytesIO(data))), patch("sys.stderr", io.StringIO()), \
                    patch("ideas.subprocess.run") as run, self.assertRaises(SystemExit):
                try:
                    ideas.main()
                finally:
                    run.assert_not_called()

    def test_timeout_is_not_retried(self):
        with patch("ideas.shutil.which", return_value="agy"), \
                patch("ideas.subprocess.run", side_effect=subprocess.TimeoutExpired("agy", 5)) as run, \
                self.assertRaises(subprocess.TimeoutExpired):
            try:
                ideas.ask(BRIEF, MODEL)
            finally:
                run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
