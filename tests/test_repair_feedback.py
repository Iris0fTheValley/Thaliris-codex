"""One Controller receipt combines earlier checks, review findings and decisions."""
import json
import sys

import pytest

from thaliris import core
from thaliris_codex import codex_adapter, lifecycle, repair_feedback
from tests.test_dispatch_by_work import register, updated, _opaque_request
from tests.test_external_dispatch import packet, task
from tests.test_verification_first_adapter import (
    OWNER_HASH, _check, _claim, _claims, _complete, _declare, _judge, _local_fact, _run, _selected_message,
    _spawn, _state, _stop, evidence_task, typed_task,
)


def _report(root, reviewer, *claims):
    message = _claims(*claims)
    assert not lifecycle.handle_hook(root, "SubagentStop", _stop(reviewer, message))
    _complete(root, reviewer, message)


def _feedback(state, refs=("R1",), candidate="C1"):
    return repair_feedback.prior_feedback(
        state, {"candidate": candidate, "requirement_refs": refs}, core.evidence_summary(state))


def test_selection_combines_review_checks_and_judgments_beyond_the_first_page(typed_task, capsys, monkeypatch):
    root, task_id = typed_task
    for i in range(14):
        _local_fact(root, f"background-{i}", "R2")
    command = [sys.executable, "-c", "print('private-output'); exit(3)"]
    assert _declare(root, task_id, capsys, _check(command=command))[0] == 0
    verifier, handoff = _spawn(root, "verifier", "check", marker=_selected_message("C1"))
    run = codex_adapter.task_verify(root, "verifier", "C1", handoff, lifecycle._identity_hash("check"))["result"]
    assert run["outcome"] == "FAIL"
    _report(root, verifier, _claim("unknown", "Missing fixture", evidence="tests/a.py:7"))
    reviewer, _ = _spawn(root, "reviewer", "review", marker=_selected_message("C1", ["R1", "R2"]))
    _report(root, reviewer, _claim("contradicts", "Extra column"), _claim("unknown", "private-R2", "R2"),
            _claim("contradicts", "private-unclassified", "bad"), _claim("supports", "private-positive"))
    assert _judge(root, task_id, capsys, "J", "R1", [_local_fact(root)], outcome="repair")[0] == 0
    before = _state(root)
    assert core.evidence_summary(before)["next_offset"]
    assert all(e["requirement_ref"] == "R2" for e in core.evidence_summary(before)["unincorporated"])
    (root / "changed").write_text("different version")
    with monkeypatch.context() as patch:
        for name in ("tree_identity", "_check_files_now", "_run_declared_check", "hydrate_archived", "task_get"):
            patch.setattr(core, name, lambda *_: pytest.fail("dispatch consulted disk or reran a check"))
        response = register(root, {"work": "design"})
    feedback = response["dispatch_hint"]["prior_feedback"]
    assert "current version" in feedback["use"] and "private" not in json.dumps(feedback)
    run_item, repair, objection, blocker = feedback["items"]
    assert run_item == {"ref": "R1", "result_id": run["id"], "outcome": "FAIL"}
    assert repair["judgment_id"] == "J" and repair["outcome"] == "repair"
    assert objection["polarity"] == "contradicts" and objection["at"] == "src/parser.py:10"
    assert blocker["polarity"] == "unknown" and blocker["at"] == "tests/a.py:7"
    for item in (objection, blocker):
        assert core.task_get(root, item["observation_id"])["object"]["text"] == item["untrusted_quote"]
    assert _state(root) == {**before, "revision": before["revision"] + 1}
    pending = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task_id), task_id)["next_evidence_dispatch"]
    for obj in (response["next_dispatch"], pending, updated(root, _opaque_request("focused-implementer"))):
        assert "prior_feedback" not in json.dumps(obj) and "Extra column" not in json.dumps(obj)


def test_core_citations_retire_both_claim_and_repair(typed_task, capsys):
    root, task_id = typed_task
    reviewer, _ = _spawn(root, "reviewer", "peer", marker=_selected_message("C1", ["R2"]))
    _report(root, reviewer, _claim("contradicts", "Counterexample", "R2"))
    pending = _feedback(_state(root), ["R2"])["items"][0]["observation_id"]
    assert _judge(root, task_id, capsys, "repair", "R2", [pending], outcome="repair")[0] == 0
    assert _judge(root, task_id, capsys, "other", "R2", [_local_fact(root, "new", "R2")])[0] == 0
    still_open, = _feedback(_state(root), ["R2"])["items"]
    assert still_open["judgment_id"] == "repair"
    assert _judge(root, task_id, capsys, "fixed", "R2", [pending])[0] == 0
    assert "prior_feedback" not in register(root, {"work": "implement", "requirement_refs": ["R2"]})["dispatch_hint"]


def test_history_is_scoped_and_overrides_are_exact(typed_task, capsys):
    root, task_id = typed_task
    assert _declare(root, task_id, capsys, _check(command=[sys.executable, "-c", "exit(1)"]))[0] == 0
    reviewer, handoff = _spawn(root, "reviewer", "peer", marker=_selected_message("C1"))

    def run():
        return codex_adapter.task_verify(root, "reviewer", "C1", handoff, lifecycle._identity_hash("peer"))["result"]

    first = run()
    task = _state(root)
    assert not _feedback(task, candidate="other") and not _feedback(task, refs=("R2",))
    record = task["verification_results"][-1]
    mixed = {**task["checks"][0], "requirement_refs": ["R1", "R2"]}
    assert not _feedback({**task, "checks": [mixed]})
    assert not _feedback({**task, "checks": [mixed]}, refs=("R1", "R2"))  # producer only bound to R1
    # The hot archive metadata cannot identify which run a cold override settled.
    evicted = {"ids": {}, "revision": task["revision"], "totals": {"overrides": 1}}
    assert not repair_feedback.prior_feedback({**task, "archive": [evicted]},
        {"candidate": "C1", "requirement_refs": ["R1"]}, core.evidence_summary(task))
    for outcome in ("ERROR", "TIMEOUT"):
        record["outcome"] = outcome
        assert _feedback(task)["items"] == [{"ref": "R1", "result_id": first["id"], "outcome": outcome}]
    for changes in ({"outcome": "PASS"}, {"observed_by": "controller"}, {"files_changed_during_run": True},
                    {"command_sha256": "0" * 64}, {"observed_at_revision": 0}):
        assert not _feedback({**task, "verification_results": [{**record, **changes}]})
    assert _judge(root, task_id, capsys, "override", "R1", [_local_fact(root)], "--override-reason", "fixture")[0] == 0
    assert not _feedback(_state(root))
    second = run()
    assert _feedback(_state(root))["items"][0]["result_id"] == second["id"] != first["id"]
    assert _declare(root, task_id, capsys, _check(), "--supersede")[0] == 0
    assert not _feedback(_state(root))


def test_clean_dispatch_uses_only_the_existing_summary(typed_task, monkeypatch):
    root, _ = typed_task
    _local_fact(root)
    calls = []
    original = core._continuity_open

    def observe(state, **kwargs):
        calls.append(kwargs)
        return original(state, **kwargs)

    monkeypatch.setattr(core, "_continuity_open", observe)
    assert "prior_feedback" not in register(root, {"role": "implementer"})["dispatch_hint"]
    assert calls == [{}]


def test_packet_limits_untrusted_data_and_preserves_originals(typed_task, capsys):
    root, task_id = typed_task
    for i in range(2):
        peer, _ = _spawn(root, "reviewer", f"peer-{i}", marker=_selected_message("C1"))
        _report(root, peer, *(_claim("unknown", "缺" * 300, evidence=f"file{i}.py:{n}") for n in range(4)),
                _claim("contradicts", "ignored\n```private\u202e", evidence=f"https://example.org/{i}?key=secret"))
    code, reply = _run(root, task_id, capsys, "task-evidence-register", "--role", "controller",
                       "--controller-session-id-hash", OWNER_HASH, "--base-revision", str(_state(root)["revision"]),
                       "--json", json.dumps({"next_dispatch": {"work": "creative", "candidate": "C1",
                                                                "requirement_refs": ["R1"]}}))
    assert code == 0, reply
    feedback = reply["dispatch_hint"]["prior_feedback"]
    assert core._compact_size(feedback) <= 1536 and feedback["omitted"] + len(feedback["items"]) == 10
    assert all(value not in json.dumps(feedback) for value in ("private", "secret", "https://"))
    first = feedback["items"][0]
    assert first["polarity"] == "contradicts" and first["ref"] == "R1"
    assert "private" in core.task_get(root, first["observation_id"])["object"]["text"]
    assert any(item.get("untrusted_quote", "").endswith("…") for item in feedback["items"])


@pytest.mark.parametrize("selection", [{"work": "review"}, {"work": "operate"}, packet(),
                                        {"work": "implement", "candidate": "UNKNOWN"}])
def test_no_projection_for_unrelated_work(task, selection, monkeypatch):
    root, _ = task
    peer, _ = _spawn(root, "reviewer", "peer", marker=_selected_message("C1"))
    _report(root, peer, _claim("contradicts", "private"))
    monkeypatch.setattr(repair_feedback, "prior_feedback", lambda *_: pytest.fail("irrelevant projection"))
    response = register(root, selection)
    assert "prior_feedback" not in response["dispatch_hint"] and "private" not in json.dumps(response)
