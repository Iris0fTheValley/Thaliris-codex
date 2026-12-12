"""Codex ledger/anchor coupling against a private task and authority store."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import io
import json
import sys
import threading

import pytest

from thaliris import authority, core
from thaliris_codex import cli, codex_adapter, host_transition, lifecycle, task_authority
from tests.test_evidence_continuity_adapter import evidence_task


transactional = pytest.mark.skipif(not hasattr(core, "task_transaction"), reason="requires reentrant Core")


def _update(root, task_id, *source):
    return cli.main(["--root", str(root), "--task-id", task_id, "task-update", "--role", "controller",
                     "--base-revision", "1", *source])


def test_one_checked_anchor_keeps_lifecycle_guard(evidence_task, monkeypatch):
    root, task_id = evidence_task
    reads = []
    original = authority.AuthorityStore.read

    def read(store):
        reads.append(store.task_id)
        return original(store)

    monkeypatch.setattr(authority.AuthorityStore, "read", read)
    assert task_authority.check(root)["task_id"] == task_id
    assert len(reads) == (1 if hasattr(authority.AuthorityStore, "check_with_evidence") else 2)
    path = lifecycle._lifecycle_path(root, task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"{}")
    with pytest.raises(ValueError, match="TASK_AUTHORITY_LIFECYCLE_CHANGED"):
        task_authority.check(root, enforce_execution_constraint=False)


@pytest.fixture
def lock_events(monkeypatch):
    events = []
    lock = core._file_lock

    @contextmanager
    def traced_lock(path):
        with lock(path):
            if path.name != "context.lock":
                yield
                return
            events.append("held")
            try:
                yield
            finally:
                events.append("released")

    monkeypatch.setattr(core, "_file_lock", traced_lock)
    return events


@transactional
def test_update_holds_one_os_lock_through_checkpoint_and_cas(evidence_task, monkeypatch, capsys, lock_events):
    root, task_id = evidence_task
    events = lock_events
    events.clear()
    check = task_authority.check
    checkpoint = task_authority.checkpoint

    def traced_check(*args, **kwargs):
        events.append("check")
        return check(*args, **kwargs)

    def traced_checkpoint(root):
        assert core._load_state(root)["revision"] == 2
        events.append("checkpoint")
        checkpoint(root)

    class Input(io.StringIO):
        def read(self, *args, **kwargs):
            events.append("input")
            return super().read(*args, **kwargs)

    monkeypatch.setattr(sys, "stdin", Input('{"active_work":["prepared"]}'))
    monkeypatch.setattr(task_authority, "check", traced_check)
    monkeypatch.setattr(task_authority, "checkpoint", traced_checkpoint)
    assert _update(root, task_id, "--input", "-") == 0
    assert events == ["input", "held", "check", "checkpoint", "released"]
    capsys.readouterr()
    anchor = task_authority.path(root).read_bytes()
    events.clear()
    assert _update(root, task_id, "--json", '{"active_work":["stale"]}') == 2
    assert json.loads(capsys.readouterr().out)["code"] == cli.TASK_REVISION_CONFLICT
    assert events == ["held", "check", "released"]
    assert task_authority.path(root).read_bytes() == anchor
    assert core._load_state(root)["active_work"] == ["prepared"]


def test_verification_runs_between_two_transactions(evidence_task, monkeypatch, lock_events):
    root, task_id = evidence_task
    select = ["--root", str(root), "--task-id", task_id]
    assert cli.main([*select, "task-evidence-register", "--role", "controller", "--base-revision", "1",
                     "--json", '{"requirements":[{"id":"R1","workchain_ref":"test","kind":"compiled"}]}']) == 0
    declaration = {"id": "C1", "requirement_refs": ["R1"], "command": [sys.executable, "-c", "pass"]}
    assert cli.main([*select, "task-check", "--role", "controller", "--base-revision", "2",
                     "--json", json.dumps(declaration)]) == 0
    run = core._run_declared_check

    def observed_run(*args):
        lock_events.append("run")
        return run(*args)

    monkeypatch.setattr(core, "_run_declared_check", observed_run)
    lock_events.clear()
    assert cli.main([*select, "task-verify", "--role", "controller", "--check", "C1",
                     "--controller-session-id-hash", lifecycle._identity_hash("evidence-controller-session")]) == 0
    assert lock_events == ["held", "released", "run", "held", "released"]
    assert task_authority.check(root)["state_sha256"] == task_authority.digest(core._state_path(root))


@transactional
def test_reader_at_write_boundary_only_observes_reanchored_state(evidence_task, monkeypatch):
    root, task_id = evidence_task
    lock = core._file_lock
    checkpoint = task_authority.checkpoint
    attempted = threading.Event()
    writer = threading.get_ident()
    reads = []

    @contextmanager
    def observed_lock(path):
        if path.name == "context.lock" and threading.get_ident() != writer:
            attempted.set()
        with lock(path):
            yield

    def read():
        core.select_task(root, task_id)
        return task_authority.check(root)["state_sha256"]

    def publish(root):
        reads.append(pool.submit(read))
        assert attempted.wait(timeout=10), "reader never reached the context lock"
        checkpoint(root)

    monkeypatch.setattr(core, "_file_lock", observed_lock)
    monkeypatch.setattr(task_authority, "checkpoint", publish)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert _update(root, task_id, "--json", '{"active_work":["done"]}') == 0
    assert reads[0].result() == task_authority.digest(core._state_path(root))


def test_failed_checkpoint_refuses_next_write(evidence_task, monkeypatch, capsys):
    root, task_id = evidence_task
    before = task_authority.path(root).read_bytes()

    def fail(root):
        raise OSError("anchor write failed")

    with monkeypatch.context() as patch:
        patch.setattr(task_authority, "checkpoint", fail)
        assert _update(root, task_id, "--json", '{"active_work":["unpublished"]}') == 2
        assert json.loads(capsys.readouterr().out)["error"] == "anchor write failed"
    assert task_authority.path(root).read_bytes() == before
    assert _update(root, task_id, "--json", '{"active_work":[]}') == 2
    assert json.loads(capsys.readouterr().out)["error"] == "TASK_AUTHORITY_STATE_CHANGED"


def test_artifact_and_promotion_publish_valid_anchors(evidence_task, capsys):
    root, task_id = evidence_task
    select = ["--root", str(root), "--task-id", task_id]
    (root / "report.md").write_text("evidence", encoding="utf-8")
    assert cli.main([*select, "task-artifact", "--base-revision", "1", "--id", "report",
                     "--path", "report.md", "--summary", "decision basis"]) == 0
    assert json.loads(capsys.readouterr().out)["revision"] == 2
    assert task_authority.check(root)["state_sha256"] == task_authority.digest(core._state_path(root))
    path = ".agent-memory/selected.md"
    packet = root / "promotion.json"
    packet.write_text(json.dumps({"records": [{"id": "decision", "path": path, "title": "Selection",
                                               "text": "selected", "source_refs": ["report"]}]}), encoding="utf-16")
    assert cli.main([*select, "task-promote", "--role", "controller", "--base-revision", "2",
                     "--input", str(packet)]) == 0
    assert json.loads(capsys.readouterr().out)["promoted"] == [path]
    assert task_authority.check(root)["state_sha256"] == task_authority.digest(core._state_path(root))


@pytest.mark.parametrize("legacy", [False, True])
def test_update_and_close_skip_surface_scan_even_on_legacy_core(evidence_task, monkeypatch, legacy, lock_events):
    root, task_id = evidence_task
    if legacy:
        monkeypatch.delattr(core, "task_transaction", raising=False)
        monkeypatch.delattr(core, "task_state", raising=False)
        monkeypatch.delattr(authority.AuthorityStore, "check_with_evidence", raising=False)
    monkeypatch.setattr(core, "_surface_delta", lambda *_: pytest.fail("unexpected task-show scan"))
    assert _update(root, task_id, "--json", '{"active_work":[]}') == 0
    assert task_authority.check(root)["task_id"] == task_id
    lock_events.clear()
    assert codex_adapter.task_close(root, 2)["status"] == "DONE"
    if hasattr(core, "task_transaction"):
        assert lock_events == ["held", "released"]
    assert task_authority.read(root)["status"] == "DONE"
    assert task_authority.check(root) is None


def test_pending_denial_does_not_attach_live_diagnostics(evidence_task, monkeypatch, capsys):
    root, task_id = evidence_task
    monkeypatch.setattr(host_transition, "pending", lambda _: True)
    monkeypatch.setattr(core, "_load_state", lambda *_a, **_k: pytest.fail("pending ledger access"))
    assert _update(root, task_id, "--json", '{"active_work":[]}') == 2
    assert "HOST_TRANSITION_PENDING" in json.loads(capsys.readouterr().out)["error"]
