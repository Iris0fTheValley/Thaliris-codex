"""One optional correction on a bound implementation turn, before native completion."""
from __future__ import annotations

from pathlib import Path

from thaliris import core
from thaliris.claims import CLAIM_REQUIREMENT_MAX

from . import lifecycle, task_authority
from .repair_feedback import check_overrides


def _supported(message: str) -> set[str]:
    """A positive return is a reason to look for counterevidence, never a verdict."""
    block = core.parse_claim_block(message)
    if block["status"] != "present" or block["invalid"] or block["truncated"]:
        return set()
    supported, disclosed = set(), set()
    for claim in block["claims"]:
        ref = claim["requirement"]
        if claim.get("normalized") or claim.get("text_truncated") or len(ref) >= CLAIM_REQUIREMENT_MAX:
            return set()
        (supported if claim["polarity"] == "supports" else disclosed).add(ref)
    return supported - disclosed


def _reviewed(state: dict, child: dict, handoffs: dict, run: dict, refs: set[str]) -> bool:
    """A sibling's check has no target field. Require one possible current author."""
    producer = run["observed_by"]
    peer = handoffs.get(producer.removeprefix("handoff:"))
    if (not peer or producer != "handoff:" + peer["id"] or peer["producer"] != producer or "executor_host" in peer
            or peer["parent_handoff_id"] is not None or not refs <= set(peer["requirement_refs"])
            or peer["candidate"] != handoffs[child["handoff_id"]]["candidate"]):
        return False
    matches = [item for item in state["children"] if item.get("handoff_id") == peer["id"]]
    if len(matches) != 1:
        return False
    source = matches[0]
    if (source.get("role") not in {"reviewer", "verifier"} or source.get("external")
            or source.get("managed") is not True or source.get("handoff_bound") is not True
            or source.get("management_disposition") or source.get("native_status_conflict")
            or source.get("native_turn_identity_unknown") or source.get("session_id_hash") != child["session_id_hash"]
            or source.get("native_terminal_status") not in {None, "pending_init", "running", "completed"}
            or not child["task_revision"] < source["task_revision"] <= run["observed_at_revision"]):
        return False
    for _, writer in lifecycle._open_native_dependencies(state):
        if writer is child or not lifecycle._parallel_record_writes(writer):
            continue
        other = handoffs.get(writer["handoff_id"])
        if (not other or other["candidate"] == "UNKNOWN"
                or (other["candidate"] == peer["candidate"] and refs.intersection(other["requirement_refs"]))):
            return False
    return True


def offer(root: Path, task_id: str, state: dict, child: dict, payload: dict) -> str | None:
    """Caller holds the lifecycle lock, checked the live binding and saved the raw return."""
    if ("revision_feedback" in child or payload.get("stop_hook_active") is not False
            or payload.get("readonly") or child.get("parallel_readonly") or child.get("external")
            or child.get("role") not in {"implementer", "focused-implementer"}
            or child.get("work") not in {None, "implement", "design", "creative"}
            or child.get("depth") != 1 or child.get("native_turn_identity_unknown")
            or type(child.get("task_revision")) is not int or child["task_revision"] <= 0
            or state["task_id_hash"] != lifecycle._task_key(task_id)):
        return None
    claimed = _supported(payload["last_assistant_message"])
    if not claimed:
        return None
    task = core._load_state(root, active=True)
    if task["task_id"] != task_id or not task.get("checks"):
        return None
    continuity = task["evidence_continuity"]
    handoffs = {item["id"]: item for item in continuity["handoffs"]}
    owner = handoffs.get(child["handoff_id"])
    if (not owner or owner["candidate"] == "UNKNOWN" or "executor_host" in owner
            or owner["producer"] != "handoff:" + child["handoff_id"] or owner["parent_handoff_id"] is not None):
        return None
    claimed.intersection_update(owner["requirement_refs"])
    if not claimed:
        return None
    settled, boundary = check_overrides(task, owner["candidate"])
    runs = core._latest_check_results(task)
    possible = []
    for check in task["checks"]:
        refs = set(check["requirement_refs"])
        if not refs <= claimed or check["id"] not in runs:
            continue
        run = runs[check["id"]][-1]
        earliest = max(child["task_revision"], check["declared_at_revision"], boundary)
        if (run["outcome"] != "FAIL" or not run["exit_code"]
                or all((ref, run["id"]) in settled for ref in refs)
                or run["id"] != f"{check['id']}.r{run['run']}"
                or run["files_changed_during_run"] or run["tree_identity"] == core.TREE_UNKNOWN
                or run["tree_identity"] != run["tree_identity_before"]
                or not earliest <= run["observed_at_revision"] < task["revision"]):
            continue
        if run["observed_by"] == owner["producer"] or _reviewed(state, child, handoffs, run, refs):
            possible.append(check)
    if not possible or task_authority.check(root) is None:
        return None
    # Only this path pays for the working tree. Core checks declaration and file
    # freshness, hashing the current tree once across the entire batch.
    view = core.verification_view(root, {**task, "checks": possible})
    failed = [item["result_id"] for item in view["checks"] if item["status"] == "red"]
    if not failed:
        return None
    child["revision_feedback"] = failed
    ids = ", ".join(failed[:5]) + (f" (+{len(failed)-5})" if len(failed) > 5 else "")
    return f"Current checks failed ({ids}). Correct within your handoff and recheck, or report the blocker."
