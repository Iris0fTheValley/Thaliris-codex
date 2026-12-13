"""Owned process behavior and exact provider correlation, without model requests."""
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from thaliris_codex.execution_wait import (
    Correlation, GitHubRunGate, Receipt, cancel, expanded_events, inspect, main, run_process, watch_github,
)


@pytest.fixture
def identity(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "--allow-empty", "-qm", "fixture"], check=True)
    commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    nested = root / "subdirectory"
    nested.mkdir()
    return Correlation.parse(dict(task_id="task", repo_root=str(root), cwd=str(nested), commit=commit,
                                  run_id="owned-run", attempt=1, parent_id="parent", child_id="child",
                                  owner_id="executor", kind="process"))


@pytest.mark.skipif(os.name != "nt", reason="local process execution requires Windows creation-time ownership")
@pytest.mark.parametrize(("script", "status", "exit_code", "stdout"), [
    ("pass", "SUCCEEDED", 0, b""),
    ("import time; print('progress',flush=True); time.sleep(.15); print('done')", "SUCCEEDED", 0, b"progress"),
    ("import sys; print('failed', file=sys.stderr); sys.exit(7)", "FAILED", 7, b""),
    ("print('error is just a word')", "SUCCEEDED", 0, b"error"),
])
def test_owned_process_output_is_durable_and_exit_is_structural(identity, tmp_path, script, status, exit_code, stdout):
    directory = tmp_path / "receipt"
    result = run_process(identity, directory, [sys.executable, "-c", script])
    assert result["status"] == status
    assert result["exit_code"] == exit_code
    assert result["semantic_done"] is False
    assert result["output_complete"] is True
    assert stdout in (directory / "stdout.bin").read_bytes()
    assert inspect(directory, identity) == result
    with pytest.raises(FileExistsError):
        run_process(identity, directory, [sys.executable, "-c", "pass"])


@pytest.mark.skipif(os.name != "nt", reason="local process execution requires Windows creation-time ownership")
def test_timeout_cancel_interrupt_and_spawn_failure(identity, tmp_path):
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    timed = run_process(identity, tmp_path / "timeout", sleeper, timeout=.15)
    assert timed["status"] == "TIMED_OUT" and timed["exit_code"] is not None
    assert timed["interruption_outcome"] == "TIMED_OUT"
    def cancellation(receipt):
        cancel(receipt.directory, identity)
    cancelled = run_process(identity, tmp_path / "cancel", sleeper, on_started=cancellation)
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["interruption_outcome"] == "CANCELLED"
    def interrupt(_receipt):
        raise KeyboardInterrupt
    interrupted = run_process(identity, tmp_path / "interrupt", sleeper, on_started=interrupt)
    assert interrupted["status"] == "INTERRUPTED"
    assert interrupted["interruption_outcome"] == "INTERRUPTED"
    failed = run_process(identity, tmp_path / "missing", [str(tmp_path / "missing-executable")])
    assert failed["status"] == "ERROR" and failed["exit_code"] is None


@pytest.mark.skipif(os.name != "nt", reason="Windows creation-time Job Object runtime proof")
def test_cancel_owns_descendants_at_creation_and_preserves_unrelated_process(identity, tmp_path):
    ready, late, release = tmp_path / "ready", tmp_path / "late", tmp_path / "release"
    child = ("from pathlib import Path\nimport time\n"
             f"Path({str(ready)!r}).write_text('ready')\n"
             f"while not Path({str(release)!r}).exists(): time.sleep(.01)\n"
             f"Path({str(late)!r}).write_text('escaped')\ntime.sleep(60)")
    parent = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c'," + repr(child) + "]); time.sleep(60)"
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        def cancel_after_child_ready(receipt):
            import time
            deadline = time.monotonic() + 5
            while not ready.exists():
                assert time.monotonic() < deadline, "owned descendant did not start"
                threading.Event().wait(.01)
            cancel(receipt.directory, identity)
        result = run_process(identity, tmp_path / "tree", [sys.executable, "-c", parent],
                             on_started=cancel_after_child_ready)
        assert result["status"] == "CANCELLED"
        assert result["descendant_termination"] == "CONFIRMED_JOB_EMPTY"
        assert result["process_ownership"] == "WINDOWS_CREATION_JOB"
        assert result["output_complete"] is True
        assert unrelated.poll() is None
        # Side effects are released only after confirmed cleanup. A fixed delay
        # from readiness could expire before a loaded runner requested cancel.
        release.touch()
        assert not late.exists(), "descendant survived cancellation"
    finally:
        unrelated.terminate()
        unrelated.wait()


def test_ownership_failure_never_launches_uncontained_fallback(identity, tmp_path, monkeypatch):
    from thaliris_codex import owned_process
    def unavailable(*args):
        raise owned_process.TreeUnavailable("ownership unsupported")
    monkeypatch.setattr(owned_process, "launch", unavailable)
    result = run_process(identity, tmp_path / "unavailable", [sys.executable, "-c", "pass"])
    assert result["status"] == "UNKNOWN"
    assert result["descendant_termination"] == "NOT_STARTED"
    assert result["exit_code"] is None


def test_posix_runner_refuses_before_spawn_or_group_kill(monkeypatch):
    from types import SimpleNamespace
    from thaliris_codex import owned_process
    spawned, killed = [], []
    monkeypatch.setattr(owned_process.subprocess, "Popen", lambda *args, **kwargs: spawned.append(args))
    monkeypatch.setattr(owned_process, "os", SimpleNamespace(name="posix",
                                                               killpg=lambda *args: killed.append(args)))
    with pytest.raises(owned_process.TreeUnavailable, match="was not launched"):
        owned_process.launch([sys.executable, "-c", "pass"], ".")
    assert spawned == []
    assert killed == []
    assert not hasattr(owned_process, "PosixProcess")


@pytest.mark.skipif(os.name == "nt", reason="actual unsupported POSIX runner receipt")
def test_posix_runner_publishes_unknown_without_launching_command(identity, tmp_path):
    marker = tmp_path / "must-not-exist"
    command = [sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"]
    directory = tmp_path / "unsupported"
    result = run_process(identity, directory, command)
    assert result["status"] == "UNKNOWN"
    assert result["descendant_termination"] == "NOT_STARTED"
    assert result["exit_code"] is None
    assert "was not launched" in result["error"]
    assert result["semantic_done"] is False
    assert inspect(directory, identity) == result
    assert not marker.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows kill-on-close runtime proof")
def test_observer_hard_exit_kills_job_and_leaves_manual_unknown_receipt(identity, tmp_path):
    import ctypes
    from ctypes import wintypes
    import time
    path = tmp_path / "identity.json"
    path.write_text(json.dumps(asdict(identity)))
    ready, late, directory = tmp_path / "ready", tmp_path / "late", tmp_path / "hard-exit"
    release = tmp_path / "release"
    child = ("from pathlib import Path\nimport os,time\n"
             f"Path({str(ready.with_suffix('.new'))!r}).write_text(str(os.getpid()))\n"
             f"os.replace({str(ready.with_suffix('.new'))!r}, {str(ready)!r})\n"
             f"while not Path({str(release)!r}).exists(): time.sleep(.01)\n"
             f"Path({str(late)!r}).write_text('escaped')\ntime.sleep(60)")
    command = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c'," + repr(child) + "]); time.sleep(60)"
    helper = subprocess.Popen([sys.executable, "-m", "thaliris_codex.execution_wait", "run",
                               "--identity", str(path), "--receipt", str(directory), "--",
                               sys.executable, "-c", command], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    child_handle = None
    try:
        deadline = time.monotonic() + 5
        while not ready.exists():
            assert helper.poll() is None, helper.communicate()
            assert time.monotonic() < deadline, "owned descendant did not start"
            threading.Event().wait(.01)
        # Synchronize only with the exact live descendant of this fixture.
        # The handle grants no termination right and is never used for a PID kill.
        child_handle = kernel.OpenProcess(0x100000, False, int(ready.read_text()))
        assert child_handle, ctypes.WinError(ctypes.get_last_error())
        assert kernel.WaitForSingleObject(child_handle, 0) == 0x102
        helper.terminate()  # Exact owned observer handle, no PID lookup or enumeration.
        helper.communicate(timeout=5)
        assert kernel.WaitForSingleObject(child_handle, 5000) == 0, "descendant remained alive"
        release.touch()
        assert not late.exists(), "descendant escaped observer kill-on-close"
        result = inspect(directory, identity)
        assert result["status"] == "UNKNOWN"
        assert result["automatic_resume"] == "UNSUPPORTED"
    finally:
        if child_handle:
            kernel.CloseHandle(child_handle)
        if helper.poll() is None:
            helper.terminate()
            helper.communicate(timeout=5)


def test_receipt_correlation_is_not_liveness_or_authority(identity, tmp_path):
    directory = tmp_path / "receipt"
    Receipt(directory, identity)
    assert inspect(directory, identity)["status"] == "UNKNOWN"
    for field, value in (("task_id", "wrong"), ("parent_id", "wrong"), ("owner_id", "wrong"),
                         ("run_id", "wrong"), ("attempt", 2), ("commit", "f" * 40)):
        with pytest.raises(ValueError, match="correlation"):
            cancel(directory, replace(identity, **{field: value}))
    assert not (directory / "cancel.json").exists()
    assert cancel(directory, identity)["termination"] == "UNKNOWN"


def test_checkout_reads_one_fresh_git_snapshot_per_boundary(identity, monkeypatch):
    calls = []
    run = subprocess.run

    def record(command, **kwargs):
        calls.append(command)
        return run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", record)
    first = identity.verify_checkout()
    assert len(calls) == 1
    assert first["git_dir"] == first["git_common_dir"] == str(Path(identity.repo_root) / ".git")
    assert identity.verify_checkout(first) == first
    assert len(calls) == 2
    with pytest.raises(ValueError, match="association changed"):
        identity.verify_checkout({**first, "git_common_dir": identity.cwd})


@pytest.mark.parametrize("name", [
    "交接 项目",
    pytest.param("line\nbreak ", marks=pytest.mark.skipif(os.name == "nt", reason="POSIX path")),
])
def test_git_paths_agree_across_bootstrap_hook_and_wait(identity, tmp_path, name):
    from thaliris_codex import codex_bootstrap, lifecycle

    root = Path(identity.repo_root).rename(tmp_path / name).resolve()
    cwd = root / "subdirectory"
    moved = replace(identity, repo_root=str(root), cwd=str(cwd))
    assert codex_bootstrap._repo_root(cwd) == root
    assert lifecycle._hook_repository_root(tmp_path, {"cwd": str(cwd)}) == root
    assert moved.verify_checkout()["git_dir"] == str(root / ".git")


@pytest.mark.parametrize("output", [b"", b"\n\n\nHEAD\n"])
def test_incomplete_git_snapshot_is_not_evidence(identity, monkeypatch, output):
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, output))
    with pytest.raises(ValueError, match="incomplete"):
        identity.verify_checkout()


def test_exact_worktree_commit_and_nested_repository(identity, tmp_path):
    with pytest.raises(ValueError, match="commit changed"):
        run_process(replace(identity, commit="f" * 40), tmp_path / "wrong", [sys.executable, "-c", "pass"])
    subprocess.run(["git", "init", "-q", identity.cwd], check=True)
    with pytest.raises(ValueError, match="nested repository"):
        run_process(identity, tmp_path / "nested", [sys.executable, "-c", "pass"])
    with pytest.raises(ValueError, match="canonical"):
        Correlation.parse({**asdict(identity), "cwd": str(tmp_path)})


@pytest.mark.skipif(os.name != "nt", reason="local process execution requires Windows creation-time ownership")
def test_process_revalidates_head_before_publishing_and_keeps_original_evidence(identity, tmp_path):
    def move_head(_receipt):
        subprocess.run(["git", "-C", identity.repo_root, "-c", "user.name=Fixture",
                        "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty",
                        "-qm", "moved after start"], check=True)

    directory = tmp_path / "changed-head"
    result = run_process(identity, directory, [sys.executable, "-c", "print('finished')"],
                         on_started=move_head)
    assert result["status"] == "UNKNOWN"
    assert result["observed_outcome"] == "SUCCEEDED"
    assert result["checkout_association_at_finish"] == "UNKNOWN"
    assert result["exit_code"] == 0
    assert result["semantic_done"] is False
    assert b"finished" in (directory / "stdout.bin").read_bytes()


@pytest.mark.skipif(os.name != "nt", reason="local process execution requires Windows creation-time ownership")
def test_process_revalidates_root_and_nested_repository_association(identity, tmp_path):
    def add_nested_repository(_receipt):
        subprocess.run(["git", "init", "-q", identity.cwd], check=True)

    result = run_process(identity, tmp_path / "changed-root", [sys.executable, "-c", "pass"],
                         on_started=add_nested_repository)
    assert result["status"] == "UNKNOWN"
    assert result["observed_outcome"] == "SUCCEEDED"
    assert result["checkout_association_at_finish"] == "UNKNOWN"
    assert result["exit_code"] == 0


@pytest.mark.skipif(os.name != "nt", reason="local process execution requires Windows creation-time ownership")
def test_checkout_identity_does_not_claim_dirty_or_untracked_bytes(identity, tmp_path):
    root = Path(identity.repo_root)
    tracked = root / "tracked.txt"
    tracked.write_text("committed bytes")
    subprocess.run(["git", "-C", identity.repo_root, "add", "tracked.txt"], check=True)
    subprocess.run(["git", "-C", identity.repo_root, "-c", "user.name=Fixture",
                    "-c", "user.email=fixture@example.invalid", "commit", "-qm", "tracked file"], check=True)
    identity = replace(identity, commit=subprocess.check_output(
        ["git", "-C", identity.repo_root, "rev-parse", "HEAD"], text=True).strip())
    tracked.write_text("dirty bytes absent from the receipt snapshot")
    (root / "untracked.txt").write_text("untracked bytes absent from the receipt snapshot")

    result = run_process(identity, tmp_path / "dirty-worktree", [sys.executable, "-c", "pass"])
    assert result["status"] == "SUCCEEDED"
    assert result["checkout_association_at_finish"] == "VERIFIED"
    assert result["workspace_bytes"] == "UNKNOWN"
    assert result["semantic_done"] is False


def ci_identity(identity):
    return replace(identity, kind="github-actions", repository="owner/repo", run_id="123")


def ci_run(identity, **changes):
    return {"id": 123, "repository": {"full_name": "owner/repo"}, "head_sha": identity.commit,
            "run_attempt": identity.attempt, "status": "in_progress", "conclusion": None, **changes}


def ci_job(identity, **changes):
    return {"id": 17, "run_id": 123, "head_sha": identity.commit, "run_attempt": identity.attempt,
            "status": "in_progress", "conclusion": None, **changes}


def test_ci_running_terminal_duplicate_late_wrong_attempt(identity):
    identity = ci_identity(identity)
    gate = GitHubRunGate(identity)
    running = ci_run(identity)
    assert gate.accept(running, [ci_job(identity)]) == "CONTINUE"
    assert gate.accept(running, [ci_job(identity)]) == "DUPLICATE"
    for changes in ({"id": 124}, {"head_sha": "f" * 40}, {"repository": {"full_name": "wrong/repo"}}):
        assert gate.accept({**running, **changes}, []) == "REJECTED_CORRELATION"
    assert gate.accept(ci_run(identity, run_attempt=2), []) == "REJECTED_ATTEMPT"
    assert gate.accept(running, [ci_job(identity, run_attempt=2)]) == "REJECTED_JOB_CORRELATION"
    completed = ci_run(identity, status="completed", conclusion="failure")
    assert gate.accept(completed, []) == "RUN_COMPLETED"
    assert gate.accept(completed, []) == "DUPLICATE"
    assert gate.accept({**running, "updated_at": "late"}, []) == "REJECTED_AFTER_TERMINAL"
    # An old attempt success cannot overwrite a new attempt's in-flight observation.
    new = GitHubRunGate(replace(identity, attempt=2))
    assert new.accept(ci_run(identity, status="completed", conclusion="success"), []) == "REJECTED_ATTEMPT"


@pytest.mark.parametrize(("run_changes", "job_changes", "expected"), [
    ({}, {}, "CONTINUE"),
    ({}, {"status": "completed", "conclusion": "failure"}, "JOB_DECISION_EVIDENCE"),
    ({}, {"status": "completed", "conclusion": "timed_out"}, "JOB_DECISION_EVIDENCE"),
    ({}, {"status": "completed", "conclusion": "action_required"}, "JOB_DECISION_EVIDENCE"),
    ({}, {"conclusion": "failure"}, "UNKNOWN"),
    ({"status": "waiting"}, {}, "INTERVENTION_REQUIRED"),
    ({"status": "completed", "conclusion": None}, {}, "UNKNOWN"),
    ({"status": "future-provider-state"}, {}, "UNKNOWN"),
])
def test_ci_meaningful_evidence_early_return(identity, run_changes, job_changes, expected):
    identity = ci_identity(identity)
    assert GitHubRunGate(identity).accept(ci_run(identity, **run_changes), [ci_job(identity, **job_changes)]) == expected


def test_ci_watcher_absorbs_unchanged_output_and_returns_structured_terminal(identity, tmp_path):
    identity = ci_identity(identity)
    snapshots = iter([(ci_run(identity), []), (ci_run(identity), []),
                      (ci_run(identity, status="completed", conclusion="success"), [])])
    result = watch_github(identity, tmp_path / "ci", interval=.001, snapshot=lambda _: next(snapshots))
    assert result["status"] == "RUN_COMPLETED" and result["run_completed"] is True
    assert result["semantic_done"] is False and result["observations"] == 3
    events = [json.loads(line) for line in (tmp_path / "ci" / "events.jsonl").read_text().splitlines()]
    assert [event["disposition"] for event in events] == ["CONTINUE", "DUPLICATE", "RUN_COMPLETED"]
    assert events[1]["event"] == {"duplicate_of": 1}


def test_ci_compact_log_recovers_originals_across_retries_and_changes(identity, tmp_path, capsys):
    identity = ci_identity(identity)
    directory = tmp_path / "log"
    receipt = Receipt(directory, identity)
    gate = GitHubRunGate(identity, receipt)
    receipt.observe({"retry": 1}, "TRANSPORT_RETRY")
    run = ci_run(identity, name="构建")
    jobs = [ci_job(identity)]
    gate.accept(run, jobs)
    gate.accept(run, [ci_job(identity, name="changed")])
    gate.accept(dict(reversed(list(run.items()))), jobs)
    gate.accept(ci_run(identity, run_attempt=2), jobs)
    receipt.finish("REJECTED_ATTEMPT")
    path = directory / "events.jsonl"
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    assert rows[3]["event"] == {"duplicate_of": 2}
    assert rows[4]["disposition"] == "REJECTED_ATTEMPT" and rows[4]["event"]["run"]["run_attempt"] == 2
    rows[3]["event"] = rows[1]["event"]
    key = tmp_path / "key.json"
    key.write_text(json.dumps(asdict(identity)))
    assert main(["inspect", "--events", "--receipt", str(directory), "--identity", str(key)]) == 0
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == rows
    with pytest.raises(ValueError, match="correlation"):
        list(expanded_events(directory, replace(identity, attempt=2)))
    # Legacy full records remain readable without rewriting.
    path.write_bytes(b"".join(json.dumps(row).encode() + b"\r\n" for row in rows))
    assert list(expanded_events(directory, identity)) == rows
    path.write_bytes(path.read_bytes().splitlines(keepends=True)[0])
    with pytest.raises(ValueError, match="incomplete"):
        list(expanded_events(directory, identity))


def test_ci_invalid_reference_cannot_substitute_evidence(identity, tmp_path):
    identity = ci_identity(identity)
    directory = tmp_path / "broken"
    receipt = Receipt(directory, identity)
    receipt.observe({"retry": 1}, "TRANSPORT_RETRY")
    receipt.observe({"duplicate_of": 1}, "DUPLICATE")
    with pytest.raises(ValueError, match="invalid duplicate"):
        list(expanded_events(directory, identity))


def test_ci_terminal_is_downgraded_if_checkout_association_changes(identity, tmp_path):
    identity = ci_identity(identity)
    completed = ci_run(identity, status="completed", conclusion="success")

    def snapshot(_identity):
        subprocess.run(["git", "-C", identity.repo_root, "-c", "user.name=Fixture",
                        "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty",
                        "-qm", "moved during CI observation"], check=True)
        return completed, []

    directory = tmp_path / "ci-changed-head"
    result = watch_github(identity, directory, snapshot=snapshot)
    assert result["status"] == "UNKNOWN"
    assert result["observed_outcome"] == "RUN_COMPLETED"
    assert result["run_completed"] is True
    assert result["conclusion"] == "success"
    assert result["checkout_association_at_finish"] == "UNKNOWN"
    event = json.loads((directory / "events.jsonl").read_text().splitlines()[0])
    assert event["disposition"] == "RUN_COMPLETED"


def _script_gh(monkeypatch, replies):
    run = subprocess.run
    paths = []
    replies = iter(replies)

    def scripted(command, **kwargs):
        if command[0] != "gh":
            return run(command, **kwargs)
        assert command[:4] == ["gh", "api", "--hostname", "github.com"]
        paths.append(command[4])
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, bytes):
            return subprocess.CompletedProcess(command, 1, b"", reply)
        return subprocess.CompletedProcess(command, 0, json.dumps(reply).encode(), b"")

    monkeypatch.setattr(subprocess, "run", scripted)
    return paths


def test_ci_recovers_same_run_after_incomplete_jobs_page(identity, tmp_path, monkeypatch):
    identity = ci_identity(identity)
    paths = _script_gh(monkeypatch, [
        b'Get "private-url": EOF\n', b'Get "private-url": net/http: TLS handshake timeout\r\n',
        ci_run(identity), {"jobs": [ci_job(identity)] * 100}, subprocess.TimeoutExpired("gh", 30),
        ci_run(identity, status="completed", conclusion="failure"),
    ])
    directory = tmp_path / "recover"
    result = watch_github(identity, directory, interval=.001)
    base = "repos/owner/repo/actions/runs/123"
    assert paths == [base, base, base, base + "/attempts/1/jobs?per_page=100&page=1",
                     base + "/attempts/1/jobs?per_page=100&page=2", base]
    assert result["status"] == "RUN_COMPLETED" and result["conclusion"] == "failure"
    log = (directory / "events.jsonl").read_text()
    assert "private-url" not in log
    assert [json.loads(line)["disposition"] for line in log.splitlines()] == [
        "TRANSPORT_RETRY", "TRANSPORT_RETRY", "TRANSPORT_RETRY", "RUN_COMPLETED"]


@pytest.mark.parametrize(("replies", "expected", "count"), [
    ([b"private: EOF"] * 5, "UNKNOWN", 4),
    ([b"private: Forbidden (HTTP 403)"], "UNKNOWN", 1),
    ([b"private: EOF", "malformed"], "UNKNOWN", 2),
    ([b"private: EOF", "rerun"], "REJECTED_ATTEMPT", 2),
])
def test_ci_recovery_stops_on_invalid_evidence(identity, tmp_path, monkeypatch, replies, expected, count):
    identity = ci_identity(identity)
    paths = _script_gh(monkeypatch, [
        ci_run(identity, run_attempt=2) if r == "rerun" else r
        for r in replies])
    result = watch_github(identity, tmp_path / "stop", interval=.001)
    assert len(paths) == count and result["status"] == expected
    assert "private" not in json.dumps(result) and not result["semantic_done"]


@pytest.mark.parametrize("message", [
    b"gh: private (HTTP 502)\n", b"gh: private (HTTP 503)\r\n", b"gh: private (HTTP 504)",
    b"read tcp private: wsarecv: An existing connection was forcibly closed by the remote host.",
    b"Get private: net/http: timeout awaiting response headers",
    b"Get private: context deadline exceeded (Client.Timeout exceeded while awaiting headers)",
])
def test_ci_transient_read_records_only_safe_reason(identity, tmp_path, monkeypatch, message):
    identity = ci_identity(identity)
    paths = _script_gh(monkeypatch, [message, ci_run(identity, status="completed", conclusion="success")])
    directory = tmp_path / "recover"
    result = watch_github(identity, directory, interval=.001)
    assert len(paths) == 2 and paths[0] == paths[1]
    assert result["status"] == "RUN_COMPLETED" and result["conclusion"] == "success"
    events = (directory / "events.jsonl").read_text()
    assert "private" not in events
    assert json.loads(events.splitlines()[0])["event"]["reason"].startswith("GitHub API ")


@pytest.mark.parametrize("status", [401, 403, 404, 429])
def test_ci_http_stop_preserves_code_only(identity, tmp_path, monkeypatch, status):
    paths = _script_gh(monkeypatch, [f"gh: private (HTTP {status})".encode()])
    result = watch_github(ci_identity(identity), tmp_path / "stop", interval=.001)
    assert len(paths) == 1 and result["status"] == "UNKNOWN"
    assert result["error"] == f"RuntimeError: GitHub API HTTP {status}"


def test_ci_complete_read_resets_retry_allowance(identity, tmp_path, monkeypatch):
    identity = ci_identity(identity)
    paths = _script_gh(monkeypatch, [b"Get: EOF"] * 3 + [ci_run(identity), {"jobs": []}] +
                       [b"Get: EOF", ci_run(identity, status="completed", conclusion="success")])
    result = watch_github(identity, tmp_path / "reset", interval=.001)
    assert len(paths) == 7 and result["status"] == "RUN_COMPLETED"


@pytest.mark.parametrize("stop", ["CANCELLED", "TIMED_OUT"])
def test_ci_backoff_respects_local_stop(identity, tmp_path, monkeypatch, stop):
    identity = ci_identity(identity)
    directory = tmp_path / "backoff"
    paths = _script_gh(monkeypatch, [b"Get: EOF"])
    if stop == "CANCELLED":
        monkeypatch.setattr("thaliris_codex.execution_wait.time.sleep", lambda _: cancel(directory, identity))
    result = watch_github(identity, directory, timeout=1 if stop == "CANCELLED" else .02)
    assert len(paths) == 1 and result["status"] == stop and result["remote_run_cancelled"] is False


def test_ci_errors_timeout_and_cancel_preserve_unknown(identity, tmp_path):
    identity = ci_identity(identity)
    def fail(_):
        raise OSError("transport unavailable")
    assert watch_github(identity, tmp_path / "error", snapshot=fail)["status"] == "UNKNOWN"
    assert watch_github(identity, tmp_path / "timeout", interval=.2, timeout=.01,
                        snapshot=lambda _: (ci_run(identity), []))["status"] == "TIMED_OUT"
    def stop(_):
        cancel(tmp_path / "cancel-ci", identity)
        return ci_run(identity), []
    result = watch_github(identity, tmp_path / "cancel-ci", snapshot=stop)
    assert result["status"] == "CANCELLED" and result["remote_run_cancelled"] is False


@pytest.mark.skipif(os.name != "nt", reason="local process execution requires Windows creation-time ownership")
def test_cli_real_argv(identity, tmp_path, capsys):
    path = tmp_path / "identity.json"
    path.write_text(json.dumps(asdict(identity)))
    assert main(["run", "--identity", str(path), "--receipt", str(tmp_path / "cli"),
                 "--", sys.executable, "-c", "print('ok')"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "SUCCEEDED"
