"""Controller view -> exact, optional task-judge shorthand on real isolated ledgers."""
import json
import shlex

import pytest

from thaliris import core
from thaliris_codex import cli, controller_instructions, judgment_groups, lifecycle, task_authority
from tests.test_controller_ergonomics import _observe_both, _revision, _run, two_children
from tests.test_evidence_continuity_adapter import _event, _observation, evidence_task
from tests.test_verification_first_adapter import _claim, _claims


def _observe(root, identifier, candidate="A", refs=("R1",), text="现场复核"):
    fact = _observation(identifier, candidate=candidate, requirement_refs=list(refs))
    core.task_observe(root, "controller", {**fact, "text": text, "provenance": "controller-local",
                                          "handoff_id": None})
    task_authority.checkpoint(root)


@pytest.fixture
def task(evidence_task):
    root, _ = evidence_task
    core.task_evidence_register(root, "controller", _revision(root), {"requirements": [
        {"id": ref, "workchain_ref": "spec"} for ref in ("R1", "R2")]})
    task_authority.checkpoint(root)
    return evidence_task


def _page(task, capsys, offset=0):
    code, packet = _run(*task, capsys, "task-status", "--view", "judge", "--evidence-offset", str(offset))
    assert code == 0 and packet["view"] == "judge", packet
    assert all(list(group)[-1] == "key" for group in packet["groups"] if "key" in group)
    for group in packet["groups"]:
        if "key" in group:
            assert not {"candidate", "requirement_ref"} & group.keys()
        else:
            assert {"candidate", "requirement_ref"} <= group.keys()
    return packet


def _judge(task, capsys, revision, rows, *extra):
    return _run(*task, capsys, "task-judge", "--role", "controller", "--base-revision", str(revision),
                "--json", json.dumps({"groups": rows}), *extra)


def test_hook_group_exact_fan_in_and_distinct_explicit_decisions(two_children, capsys):
    root, task_id, children = two_children
    refs = [result["appended"][0] for result in _observe_both(root, children)]
    _observe(root, "other", "C2")
    packet = _page((root, task_id), capsys)
    first, second = packet["groups"]
    assert first["key"].startswith("C1/R1@") and second["key"].startswith("C2/R1@")
    assert [o["handoff"] for o in first["observations"]] == [1, 2]
    assert all(ref not in json.dumps(packet["groups"]) for ref in refs)
    for observed, identifier in zip(first["observations"], refs, strict=True):
        code, full = _run(root, task_id, capsys, "task-status", "--view", "full",
                          "--evidence-offset", str(observed["full_offset"]))
        assert code == 0 and full["Evidence Continuity"]["unincorporated"][0]["observation_id"] == identifier
    assert first["observations"][0]["sources"][0]["locator"] == "tests/evidence-result.md"
    assert second["observations"][0]["text"] == "现场复核"
    revision = packet["Task"]["revision"]
    rows = [[second["key"], "unknown", "另一路径未核实"], [first["key"], "repair", "two findings"]]
    inline = json.dumps({"groups": rows}, ensure_ascii=False)
    args = f"--task-id {task_id} task-judge --role controller --base-revision {revision} --json"
    assert args in packet["use"]
    command = f"thaliris --root '{root}' {args} '{inline}'"
    raw = lifecycle.handle_hook(root, "PreToolUse", _event(
        tool_name="Bash", tool_input={"command": command, "shell": "powershell"}))
    updated = json.loads(raw)["hookSpecificOutput"]["updatedInput"]["command"]
    assert "utf8-base64:" in updated
    args = [token.strip("\"'") for token in shlex.split(updated, posix=False)]
    assert cli.main(args[1:]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["revision"] == revision + 1
    judgments = [core.task_get(root, i)["object"] for i in result["appended"]]
    assert [(j["candidate"], j["outcome"], j["observation_refs"]) for j in judgments] == [
        ("C2", "unknown", ["other"]), ("C1", "repair", refs)]
    assert judgments[0]["reasoning"] == rows[0][2]
    assert task_authority.check(root) is not None


def test_cross_candidate_history_only_explicitly_addressed(task, capsys):
    root, _ = task
    _observe(root, "before", text="reproduction failed")
    key = _page(task, capsys)["groups"][0]["key"]
    code, result = _judge(task, capsys, _revision(root), [[key, "repair", "fix first"]])
    assert code == 0
    prior_id, = result["appended"]
    assert "key" not in _page(task, capsys)["groups"][0]
    _observe(root, "after", "B")
    group, = _page(task, capsys)["groups"]
    assert group["prior"][0]["candidate"] == "A" and group["prior"][0]["reasoning"] == "fix first"
    assert group["prior_observations"][0]["text"] == "reproduction failed"
    assert group["prior_observations"][0]["candidate"] == "A"
    assert group["prior_observations"][0]["id"] == group["prior"][0]["observation_refs"][0]
    code, kept = _judge(task, capsys, _revision(root), [[group["key"], "satisfied", "new route only"]])
    assert code == 0 and kept["evidence"]["unresolved_judgments_total"] == 1
    _observe(root, "retest", "B")
    group, = _page(task, capsys)["groups"]
    code, settled = _judge(task, capsys, _revision(root), [[group["key"], "satisfied", "both routes fixed", [1]]])
    assert code == 0 and settled["evidence"]["unresolved_judgments_total"] == 0
    stored = core.task_get(root, settled["appended"][0])["object"]
    assert stored["judgment_refs"] == [prior_id] and stored["observation_refs"] == ["retest"]


def test_group_requires_explicit_selection_and_exact_open_revision(task, capsys, monkeypatch):
    root, _ = task
    _observe(root, "one")
    page = _page(task, capsys)
    key, revision = page["groups"][0]["key"], page["Task"]["revision"]
    assert key == f"A/R1@{revision}.1"
    rows = [[key, "repair", "only one seen"]]
    monkeypatch.setattr(lifecycle, "_associated_task", lambda *args: task[1])
    for args in [["task-status", "--view", "judge"],
                 ["task-judge", "--role", "controller", "--base-revision", str(revision),
                  "--json", json.dumps({"groups": rows})]]:
        assert cli.main(["--root", str(root), "--session-id", "associated", *args]) == 2
        assert "--task-id" in capsys.readouterr().out
        assert _revision(root) == revision
    _observe(root, "two")
    code, stale = _judge(task, capsys, revision, rows)
    assert code == 2 and stale["code"] == "TASK_REVISION_CONFLICT"
    assert "task-status --view judge" in stale["recovery"]
    code, changed = _judge(task, capsys, _revision(root), rows)
    assert code == 2 and changed["code"] == "JUDGMENT_GROUP_INVALID"
    assert changed["evidence"]["unincorporated_total"] == 2


def test_clipped_and_unclassified_claims_have_no_selector(two_children, capsys):
    root, task_id, children = two_children
    claims = _claims(_claim("contradicts", "x" * 301), _claim("unknown", "check scope", "C1"))
    core.task_ingest_claims(root, children[0][2], claims)
    task_authority.checkpoint(root)
    clipped, unclassified = _page((root, task_id), capsys)["groups"]
    assert clipped["observations"][0]["claim"]["polarity"] == "contradicts"
    assert clipped["observations"][0]["claim"]["text_truncated"]
    assert clipped["manual"] == "truncated claim" and "key" not in clipped
    assert unclassified["requirement_ref"] is None and "key" not in unclassified
    assert unclassified["observations"][0]["submitted_requirement"] == "C1"
    assert unclassified["observations"][0]["classification_reason"] == "candidate_used_as_requirement"
    revision = _revision(root)
    code, error = _judge((root, task_id), capsys, revision, [[f"C1/R1@{revision}.1", "repair", "guessed"]])
    assert code == 2 and error["code"] == "JUDGMENT_GROUP_INVALID" and _revision(root) == revision


def test_duplicate_fields_fold_only_when_equal_and_preserve_conflicts(two_children, capsys):
    root, task_id, children = two_children
    core.task_ingest_claims(root, children[0][2], _claims(_claim("contradicts", "disagrees")))
    task_authority.checkpoint(root)
    group, = _page((root, task_id), capsys)["groups"]
    item, = group["observations"]
    assert item["claim"] == {"polarity": "contradicts", "basis": "read"}
    assert item["evidence"] == "src/parser.py:10"
    assert item["citation"] == core._load_state(root)["evidence_refs"][0]["summary"]
    assert "sources" not in item
    state = core._load_state(root)
    original = state["evidence_continuity"]["observations"][0]
    source = state["evidence_refs"][0]
    source["summary"] = "完整依据" * 100
    item, = judgment_groups.page(root, state, 0)["groups"][0]["observations"]
    assert item["citation"] == source["summary"]
    original["citation"] = "different"
    item, = judgment_groups.page(root, state, 0)["groups"][0]["observations"]
    assert item["citation"] == "different" and item["sources"][0]["summary"] == source["summary"]
    del original["citation"]
    source["locator"] = "other:1"
    item, = judgment_groups.page(root, state, 0)["groups"][0]["observations"]
    assert item["claim"]["evidence"] == "src/parser.py:10" and item["sources"][0]["locator"] == "other:1"
    original.update(native_status_conflict=True, observed_state="failed", native_status="completed")
    original["claim"].update(requirement="unmatched", normalized=["requirement"])
    state["evidence_refs"][0].update(locator="other:1", summary="uncertain", confidence="low")
    item, = judgment_groups.page(root, state, 0)["groups"][0]["observations"]
    assert item["claim"] == original["claim"]
    assert item["native_status_conflict"] and item["native_status"] != item["observed_state"]
    assert item["sources"] == [{"kind": "claim-evidence", "locator": "other:1",
                                "summary": "uncertain", "confidence": "low"}]


@pytest.mark.parametrize("claims", [
    _claims(_claim("unknown", "truncated locator", evidence="x" * 301)),
    _claims(*[_claim("contradicts", str(i), evidence=f"log:{i}") for i in range(6)]),
])
def test_clipped_locator_or_block_preserves_visible_evidence_without_key(two_children, capsys, claims):
    root, task_id, children = two_children
    core.task_ingest_claims(root, children[0][2], claims)
    task_authority.checkpoint(root)
    group, = _page((root, task_id), capsys)["groups"]
    assert group["observations"][0]["evidence"]
    assert "key" not in group and "truncated" in group["manual"]


def test_long_legal_labels_short_generated_id_and_collision(task, capsys):
    root, _ = task
    ref, candidate = "R.:-" * 16, "A.:_" * 16
    core.task_evidence_register(root, "controller", _revision(root), {"requirements": [
        {"id": ref, "workchain_ref": "spec"}]})
    task_authority.checkpoint(root)
    revision = _revision(root) + 1
    occupied = f"J.{revision}.1"
    _observe(root, occupied, candidate, refs=(ref,))
    group, = _page(task, capsys)["groups"]
    assert group["key"] == f"{candidate}/{ref}@{revision}.1"
    code, pretty = _run(*task, capsys, "task-status", "--view", "judge", "--pretty")
    assert code == 0 and list(pretty["groups"][0])[-1] == "key"
    code, result = _judge(task, capsys, revision, [[group["key"], "repair", "failed"]])
    assert code == 0 and result["appended"] != [occupied]
    assert core.task_get(root, result["appended"][0])["object"]["observation_refs"] == [occupied]


def test_optional_discovery_stays_out_of_default_status_and_resident(task, capsys):
    _observe(task[0], "one")
    code, packet = _run(*task, capsys, "task-status")
    assert code == 0 and packet["view"] == "compact" and "groups" not in packet
    assert "--view judge" not in controller_instructions.resident("runner")
    for command in ("task-judge", "task-status"):
        with pytest.raises(SystemExit) as exit_code:
            cli.main([command, "--help"])
        assert exit_code.value.code == 0 and "judge" in capsys.readouterr().out


def test_pages_never_split_groups_or_select_unseen_edges(task, capsys):
    root, _ = task
    _observe(root, "wide", refs=("R1", "R2"), text="a" * 7000)
    _observe(root, "too-big", candidate="B", text="b" * 14000)
    first = _page(task, capsys)
    assert first["groups_total"] == 3 and first["next_offset"] == 1
    second = _page(task, capsys, first["next_offset"])
    assert "key" not in second["groups"][1] and "oversize" in second["groups"][1]["manual"]
    assert second["next_offset"] is None
    code, result = _judge(task, capsys, first["Task"]["revision"],
                          [[first["groups"][0]["key"], "no-current-impact", "reviewed R1 only"]])
    assert code == 0 and result["evidence"]["unincorporated_total"] == 2
    remaining, manual = _page(task, capsys)["groups"]
    assert remaining["key"].startswith("A/R2@") and manual["requirement_ref"] == "R1"


def test_one_atomic_batch_can_name_complete_groups_from_distinct_pages(task, capsys):
    root, _ = task
    _observe(root, "both", refs=("R1", "R2"), text="y" * 7000)
    first = _page(task, capsys)
    second = _page(task, capsys, first["next_offset"])
    rows = [[first["groups"][0]["key"], "unknown", "pending review"],
            [second["groups"][0]["key"], "satisfied", "reproduced"]]
    path = root / "decisions.json"
    path.write_text(json.dumps({"groups": rows}), encoding="utf-8")
    revision = first["Task"]["revision"]
    code, result = _run(*task, capsys, "task-judge", "--role", "controller",
                        "--base-revision", str(revision), "--input", str(path))
    assert code == 0 and result["revision"] == revision + 1
    assert result["evidence"]["unincorporated_total"] == 0
    assert result["evidence"]["unresolved_judgments_total"] == 1


def test_malformed_rows_late_failure_and_verification_withholding_are_atomic(task, capsys):
    root, _ = task
    _observe(root, "one", refs=("R1", "R2"))
    core.task_check(root, "controller", _revision(root), {"id": "check", "requirement_refs": ["R2"],
                                                        "command": ["never-executed"]})
    task_authority.checkpoint(root)
    first, second = [g["key"] for g in _page(task, capsys)["groups"]]
    revision = _revision(root)
    row = [first, "satisfied", "reviewed"]
    for invalid in [row, [second], [second, "repair", ""], [second, "pass", "why"],
                    [second, "repair", "why", [True]], [second, "repair", "why", [1]],
                    [first.replace("R1", "R2"), "repair", "wrong pair"]]:
        code, error = _judge(task, capsys, revision, [row, invalid])
        assert code == 2 and not error["ok"]
        assert _revision(root) == revision
    rows = [row, [second, "satisfied", "intentional"]]
    code, withheld = _judge(task, capsys, revision, rows)
    assert code == 2 and withheld["code"] == "VERIFICATION_WITHHELD"
    assert _revision(root) == revision
    code, judged = _judge(task, capsys, revision, rows, "--override-reason", "external verification")
    assert code == 0
    assert core.task_get(root, judged["appended"][1])["object"]["override_reason"] == "external verification"
