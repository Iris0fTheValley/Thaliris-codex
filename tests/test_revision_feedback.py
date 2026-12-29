"""Stop feedback against real isolated Core checks and native hook fixtures."""
import json
import sys

import pytest

from thaliris import core
from thaliris_codex import codex_adapter, lifecycle, revision_feedback, task_authority
from tests.test_verification_first_adapter import (
    FAILING, _check, _child_record, _claim, _claims, _complete, _declare, _handoff, _judge, _local_fact,
    _selected_message, _spawn, _state, _stop, evidence_task, typed_task,
)


SUCCESS = _claims(_claim("supports", "The implementation is complete."))
UNTIL_FIXED = [sys.executable, "-c", "from pathlib import Path; raise SystemExit(not Path('fix').exists())"]


def _verify(root, actor, handoff, check="C1"):
    return codex_adapter.task_verify(root, actor["agent_type"].removeprefix("thaliris-"), check, handoff,
                                     lifecycle._identity_hash(actor["agent_id"]))["result"]


def _return(root, child, message=SUCCESS, **flags):
    return lifecycle.handle_hook(root, "SubagentStop", _stop(child, message, **flags))


def test_real_failure_corrects_the_same_turn_once(typed_task, capsys):
    root, task_id = typed_task
    assert _declare(root, task_id, capsys, _check(command=UNTIL_FIXED))[0] == 0
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message("C1"))
    result = _verify(root, child, handoff)
    assert result["status"] == "red"
    before = _state(root)
    response = json.loads(_return(root, child))
    assert response["decision"] == "block" and result["id"] in response["reason"]
    assert not _return(root, child)
    assert not _return(root, child, "Revised.\n" + SUCCESS)
    assert not _return(root, child, stop_hook_active=True)
    record = _child_record(root, task_id, "author")
    assert record["revision_feedback"] == [result["id"]] and len(record["stop_reports"]) == 2
    assert _state(root) == before
    (root / "fix").write_text("fixed", encoding="utf-8")
    assert _verify(root, child, handoff)["status"] == "green"
    final = _claims({**_claim("supports", "Corrected.", evidence="C1.r2"), "basis": "check"})
    assert not _return(root, child, final, stop_hook_active=True)
    _complete(root, child, final)
    assert _handoff(root, handoff)["claims"]["supports"] == [
        {"requirement": "R1", "evidence": "C1.r2", "basis": "check"}]
    state = _state(root)
    assert [r["outcome"] for r in state["verification_results"]] == ["FAIL", "PASS"]
    assert not state["evidence_continuity"]["judgments"]
    assert task_authority.check(root) is not None


def test_only_undisclosed_failed_requirements_are_batched_without_output(typed_task, capsys, monkeypatch):
    root, task_id = typed_task
    command = [sys.executable, "-c", "print('untrusted output'); raise SystemExit(1)"]
    for check in (_check(command=command), _check("second", command=command),
                  _check("mixed", ("R1", "R2"), command)):
        assert _declare(root, task_id, capsys, check)[0] == 0
    child, handoff = _spawn(root, "focused-implementer", "author", marker=_selected_message("C1", ["R1", "R2"]))
    for check in ("C1", "second", "mixed"):
        assert _verify(root, child, handoff, check)["status"] == "red"
    trees = []
    tree = core.tree_identity
    monkeypatch.setattr(core, "tree_identity", lambda root: trees.append(root) or tree(root))
    monkeypatch.setattr(core, "_run_declared_check", lambda *_: pytest.fail("Stop ran a check"))
    report = _claims(_claim("supports", "done"), _claim("unknown", "unavailable", "R2"))
    response = json.loads(_return(root, child, report))
    assert response["decision"] == "block"
    assert "untrusted" not in response["reason"] and "mixed" not in response["reason"]
    assert "C1.r1" in response["reason"] and "second.r1" in response["reason"]
    assert _child_record(root, task_id, "author")["revision_feedback"] == ["C1.r1", "second.r1"]
    assert trees == [root]


def test_stale_tree_and_later_pass_never_trigger(typed_task, capsys, monkeypatch):
    root, task_id = typed_task
    assert _declare(root, task_id, capsys, _check(command=UNTIL_FIXED))[0] == 0
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message("C1"))
    assert _verify(root, child, handoff)["status"] == "red"
    (root / "fix").write_text("changed", encoding="utf-8")
    assert not _return(root, child)
    assert _verify(root, child, handoff)["status"] == "green"
    monkeypatch.setattr(core, "verification_view", lambda *_: pytest.fail("green check probed working tree"))
    assert not _return(root, child, "Revised.\n" + SUCCESS)
    assert "revision_feedback" not in _child_record(root, task_id, "author")


def test_overridden_result_is_not_sent_back(typed_task, capsys, monkeypatch):
    root, task_id = typed_task
    assert _declare(root, task_id, capsys, _check(command=FAILING))[0] == 0
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message("C1"))
    assert _verify(root, child, handoff)["status"] == "red"
    assert _judge(root, task_id, capsys, "J1", "R1", [_local_fact(root)],
                  "--override-reason", "confirmed by hand")[0] == 0
    monkeypatch.setattr(core, "verification_view", lambda *_: pytest.fail("overridden check probed working tree"))
    assert not _return(root, child)


@pytest.mark.parametrize("overridden", [("R1",), ("R1", "R2")])
def test_shared_failure_is_settled_per_requirement(typed_task, capsys, monkeypatch, overridden):
    root, task_id = typed_task
    refs = ("R1", "R2")
    assert _declare(root, task_id, capsys, _check(refs=refs, command=FAILING))[0] == 0
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message("C1", list(refs)))
    result = _verify(root, child, handoff)
    assert result["status"] == "red"
    for ref in overridden:
        fact = _local_fact(root, "O-" + ref, ref)
        assert _judge(root, task_id, capsys, "J-" + ref, ref, [fact],
                      "--override-reason", "verified manually")[0] == 0
    report = _claims(*(_claim("supports", "complete", ref) for ref in refs))
    if overridden == refs:
        monkeypatch.setattr(core, "verification_view", lambda *_: pytest.fail("settled result probed tree"))
        assert not _return(root, child, report)
    else:
        response = json.loads(_return(root, child, report))
        assert response["decision"] == "block" and result["id"] in response["reason"]


def test_readonly_disclosure_and_ambiguous_evidence_skip_tree_probe(typed_task, capsys, monkeypatch):
    root, task_id = typed_task
    assert _declare(root, task_id, capsys, _check(command=FAILING))[0] == 0
    child, handoff = _spawn(root, "implementer", "author", marker=_selected_message("C1"))
    assert _verify(root, child, handoff)["status"] == "red"
    state = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task_id), task_id)
    author = state["children"][0]
    task = _state(root)
    monkeypatch.setattr(core, "verification_view", lambda *_: pytest.fail("unrelated work probed working tree"))

    def skip(message=SUCCESS, **flags):
        assert revision_feedback.offer(root, task_id, state, author, _stop(child, message, **flags)) is None

    skip(stop_hook_active=True)
    skip(stop_hook_active=None)
    skip(readonly=True)
    skip("Unable to finish")
    skip(_claims(_claim("supports", "done", "R2")))
    for polarity in ("contradicts", "unknown"):
        skip(_claims(_claim("supports", "done"), _claim(polarity, "missing input")))
    for key, value in (("parallel_readonly", True), ("role", "reviewer"), ("work", "operate"),
                       ("external", {"id": "foreign"}), ("native_turn_identity_unknown", True)):
        assert revision_feedback.offer(root, task_id, state, {**author, key: value}, _stop(child, SUCCESS)) is None
    monkeypatch.setattr(core, "_load_state", lambda *_, **__: task)
    run = task["verification_results"][-1]
    for fields in ({"observed_by": "controller"}, {"observed_at_revision": author["task_revision"] - 1},
                   {"outcome": "ERROR"}, {"outcome": "TIMEOUT"}, {"files_changed_during_run": True},
                   {"tree_identity_before": "git:" + "0" * 40},
                   {"tree_identity_before": "UNKNOWN", "tree_identity": "UNKNOWN"}):
        task["verification_results"] = [{**run, **fields}]
        skip()
    task["verification_results"] = [run]
    task["archive"] = [{"ids": {}, "revision": task["revision"], "totals": {"overrides": 1}}]
    skip()
    task.pop("archive")
    task["checks"][0]["declared_at_revision"] = task["revision"]
    skip()


def test_review_check_requires_unique_author_and_matching_candidate(typed_task, capsys, monkeypatch):
    root, task_id = typed_task
    assert _declare(root, task_id, capsys, _check(command=FAILING))[0] == 0
    child, _ = _spawn(root, "implementer", "author", marker=_selected_message("C1"))
    reviewer, peer_id = _spawn(root, "reviewer", "peer", marker=_selected_message("C1"))
    assert _verify(root, reviewer, peer_id)["status"] == "red"
    assert not _return(root, reviewer)
    state = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task_id), task_id)
    owner, peer = state["children"]
    task = _state(root)
    handoffs = task["evidence_continuity"]["handoffs"]
    with monkeypatch.context() as patch:
        patch.setattr(core, "_load_state", lambda *_, **__: task)
        patch.setattr(core, "verification_view", lambda *_: pytest.fail("ambiguous source probed working tree"))
        for key, value in (("candidate", "elsewhere"), ("requirement_refs", ["R2"])):
            handoffs[-1] = {**handoffs[-1], key: value}
            assert revision_feedback.offer(root, task_id, state, owner, _stop(child, SUCCESS)) is None
            handoffs[-1] = {**handoffs[-1], key: handoffs[0][key]}
        for key, value in (("role", "implementer"), ("native_status_conflict", True),
                           ("task_revision", owner["task_revision"] - 1)):
            state["children"][-1] = {**peer, key: value}
            assert revision_feedback.offer(root, task_id, state, owner, _stop(child, SUCCESS)) is None
        state["children"][-1] = peer
        state["children"].append({**owner, "handoff_id": "other"})
        handoffs.append({**handoffs[0], "id": "other"})
        assert revision_feedback.offer(root, task_id, state, owner, _stop(child, SUCCESS)) is None
    assert "C1.r1" in json.loads(_return(root, child))["reason"]
