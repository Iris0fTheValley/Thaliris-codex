"""Host-side delivery cursor and first-screen recovery context."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from thaliris import core, fulfillment, recovery

from . import controller_instructions, dispatch, roles


def named_request(text: str) -> tuple[str, str] | None:
    markers = re.findall(r"(?m)^thaliris-fulfillment:[ \t]*([^\r\n]*)\r?$", text)
    if not markers:
        return None
    if len(markers) != 1:
        raise ValueError("pass one exact fulfillment request/case marker")
    return request_ref(json.loads(markers[0]))


def request_ref(item: object) -> tuple[str, str]:
    if not isinstance(item, dict) or set(item) != {"request_id", "case_id"}:
        raise ValueError("fulfillment marker requires request_id and case_id")
    return (core._bounded_label(item["request_id"], "request id"), core._bounded_label(item["case_id"], "case id"))


def _fingerprint(value: object) -> str:
    return hashlib.sha256(recovery.canonical_json(value)).hexdigest()


def _truncated_delivery(field: str, item: dict, budget: int) -> dict | None:
    """Return a bounded, explicitly retrievable summary that fits this packet."""
    identifier = item.get("observation_id") if field == "unincorporated" else item.get("id")
    if not isinstance(identifier, str):
        return None

    if field == "unincorporated":
        summary = {key: item[key] for key in (
            "observation_id", "candidate", "requirement_ref", "requirement_refs",
            "requirement_refs_total", "classification", "classification_reason", "submitted_requirement",
        ) if key in item}
        claim = item.get("claim")
        if isinstance(claim, dict):
            # Keep adverse polarity and claim identity visible; exact cited evidence
            # remains in the Core ledger and can be fetched with the marker below.
            summary["claim"] = {key: claim[key] for key in ("requirement", "polarity", "basis") if key in claim}
        excerpt = item.get("excerpt") if isinstance(item.get("excerpt"), str) else ""
        summary["excerpt"] = ""
    else:
        summary = {key: item[key] for key in (
            "id", "candidate", "requirement_ref", "outcome", "observation_ref_count",
        ) if key in item}
        excerpt = ""
        summary["summary"] = ""

    summary["summary_truncated"] = True
    summary["on_demand"] = f"task-get {identifier}"

    def shaped(length: int) -> dict:
        value = dict(summary)
        if field == "unincorporated":
            value["excerpt"] = excerpt[:length]
        else:
            value["summary"] = excerpt[:length]
        return value

    if len(recovery.canonical_json(shaped(0))) > budget:
        return None
    low, high = 0, len(excerpt)
    while low < high:
        middle = (low + high + 1) // 2
        if len(recovery.canonical_json(shaped(middle))) <= budget:
            low = middle
        else:
            high = middle - 1
    return shaped(low)


def _advisory_identity(advisories: dict) -> dict:
    """Core emits the output warning only above threshold. Keep its edge, not its running count."""
    # Fingerprint a projection only. The delivered packet still has the current reading.
    items = [
        {key: value for key, value in item.items() if key != "tokens"}
        if item.get("code") == "CONTROLLER_TOOL_OUTPUT" else item
        for item in advisories["items"]
    ]
    return {**advisories, "items": items}


def delivery_delta(root: Path, state: dict, session_hash: str, packet: dict, lines: dict, *, reset: bool,
                   pending_stop: int = 0) -> bool:
    """Select changed entries and save the exact content cursor for this task/session.

    This marker has no authority or acceptance significance. The caller owns the
    project lock. Older and omitted items remain retrievable from the ledger.
    """
    groups, unresolved, latest = recovery.grouped_evidence(state)
    by_collection = {
        "unincorporated": groups,
        "unresolved_judgments": unresolved,
        "latest_judgments": latest,
    }
    previous = {}
    path = None
    try:
        path = recovery._task_file(root, state["task_id"], f"evidence-cursors/{session_hash}.json")
        # A compaction clears model context, not delivery history. Keeping the
        # cursor leaves already delivered carry available on demand while new
        # or changed evidence remains eligible for the next bounded packet.
        if path.exists():
            previous = json.loads(path.read_bytes())
            if not isinstance(previous, dict):
                previous = {}
    except (OSError, ValueError):
        packet["cursor_status"] = "UNKNOWN"
    seen = {}
    # Stop sequence is monotonic within this task. A single native snapshot
    # covers a batch. Unrelated evidence changes must not ask for it again.
    last_stop = previous.get("stop_sequence", 0)
    if type(last_stop) is not int:
        last_stop = 0
    if pending_stop > last_stop:
        packet["native_completion"] = (
            "SubagentStop lacks terminal proof. Before task-close, use list_agents once for all unconfirmed "
            "direct children. Never poll. Use the latest revision.")
    if pending_stop:
        seen["stop_sequence"] = max(pending_stop, last_stop)
    elif last_stop and state.get("status") == "ACTIVE":
        # Recording usage can advance the revision without changing any claim.
        packet["refresh_revision"] = True
    # Retry names rotate on each failure. Filter before bounding so a new
    # name remains visible even when the persisted ledger sorts it last.
    if retries := packet.pop("dispatch_retries", None):
        prior = previous.get("dispatch_retries")
        known = set(prior) if isinstance(prior, list) and all(isinstance(k, str) for k in prior) else set()
        seen["dispatch_retries"] = [item["task_name"] for item in retries]
        fresh = [item for item in retries if item["task_name"] not in known]
        if fresh or reset:
            packet["dispatch_retries"] = (fresh or retries)[:3]
            if len(retries) > 3:
                packet["dispatch_retries_total"] = len(retries)
    remaining = 3200
    omitted = {}
    selected = {field: [] for field in by_collection}
    pending = []
    field_order = {field: index for index, field in enumerate(by_collection)}
    for field, items in by_collection.items():
        old = previous.get(field, {})
        if not isinstance(old, dict):
            old = {}
        current = seen[field] = {}
        for index, item in enumerate(items):
            key = item["observation_id"] if field == "unincorporated" else item["id"]
            digest = _fingerprint(item)
            prior = old.get(key)
            if isinstance(prior, str):
                # Retain only a previously delivered fingerprint for a still
                # open item. An omitted change keeps its older fingerprint,
                # so it remains pending on the next native delivery.
                current[key] = prior
            if digest == prior:
                current[key] = digest
                continue
            visible = item
            refs = item.get("requirement_refs", [])
            if len(refs) > 12:
                visible = {**item, "requirement_refs": refs[:12], "requirement_refs_total": len(refs)}
            size = len(recovery.canonical_json(visible))
            claim = item.get("claim")
            polarity = claim.get("polarity") if isinstance(claim, dict) else None
            adverse = polarity in {"contradicts", "unknown"} or item.get("outcome") in {"repair", "unknown"}
            pending.append((0 if adverse else 1, field_order[field], index, field, key, digest, visible, size))

    # Select fresh adverse evidence first, then other fresh changes, with
    # stable collection and ledger order as tie breakers. Older unchanged carry
    # stays available through the on-demand task-status / task-get paths.
    for _, _, _, field, key, digest, visible, size in sorted(pending, key=lambda item: item[:3]):
        if size <= remaining:
            selected[field].append(visible)
            seen[field][key] = digest
            remaining -= size
        else:
            summary = _truncated_delivery(field, visible, remaining)
            if summary is not None:
                selected[field].append(summary)
                # The bounded summary is itself delivered: its exact ID and
                # retrieval marker keep the full adverse evidence reachable.
                seen[field][key] = digest
                remaining -= len(recovery.canonical_json(summary))
            omitted[field] = omitted.get(field, 0) + 1
    for field, items in by_collection.items():
        packet[field] = selected[field]
        packet[field + "_total"] = len(items)

    # Each diagnostic has its own lifetime. A new claim must not replay an
    # unchanged check, handoff warning or inbox. Reentry needs the full standing.
    def unchanged(key: str, value: object) -> bool:
        seen[key] = _fingerprint(value)
        return not reset and previous.get(key) == seen[key]

    if unchanged("unassociated", [packet["unassociated_handoffs_total"], packet["unassociated_handoffs"],
                                  packet.get("unassociated_handoffs_status")]):
        packet.pop("unassociated_handoffs")
    if unchanged("inbox", packet.get("inbox_pending")):
        packet.pop("inbox_pending", None)
    # Reruns can have identical standing counts.
    if unchanged("verification", [lines.get("Verification"), [row["id"] for row in state["verification_results"]]]):
        lines.pop("Verification", None)
    if unchanged("claims", lines.get("Claims")):
        lines.pop("Claims", None)
    if "Advisories" in lines and unchanged("advisories", _advisory_identity(lines["Advisories"])):
        del lines["Advisories"]
    # Omitted full bodies do not make an unchanged Hook changed. A visible
    # summary advances the content cursor; an item with no room even for that
    # summary remains unacknowledged and will be retried when space is available.
    # Revisions can advance independently of delivered content (e.g. a spawn).
    # A legacy cursor has no revision baseline, but its evidence hashes still apply.
    prior_revision = previous.pop("task_revision", None)
    changed = previous != seen
    seen["task_revision"] = state["revision"]
    revision_changed = prior_revision != state["revision"]
    if not changed and revision_changed and type(prior_revision) is int and state["status"] == "ACTIVE":
        packet["revision_changed"] = True
    if (changed or revision_changed) and path is not None:
        try:
            core._atomic_write(path, recovery.canonical_json(seen))
        except OSError:
            packet["cursor_status"] = "UNKNOWN"
    packet["on_demand"] = "task-status --view full --evidence-offset 0; task-get <id>; task-recovery"
    if state["status"] == "ACTIVE" and (
            selected["unincorporated"] or selected["unresolved_judgments"] or (reset and (groups or unresolved))):
        packet["on_demand"] = f"--task-id {state['task_id']} task-status --view judge or " + packet["on_demand"]
    if omitted:
        packet["changed_items_available_on_demand"] = omitted
    return changed


def omit_repeated_handoffs(observations: list[dict]) -> bool:
    """Project only selected PostToolUse rows, after sizing and fingerprinting."""
    from .xhost import HANDOFF

    omitted = False
    for index, row in enumerate(observations):
        match = re.fullmatch(rf"({HANDOFF})\.[A-Za-z0-9_:-]+", row["observation_id"])
        if match and match[1] == row.get("handoff_id"):
            observations[index] = {key: value for key, value in row.items() if key != "handoff_id"}
            omitted = True
    return omitted


def routing_digest(routing: str) -> str:
    """Detect policy-only upgrades without injecting the full package into the prompt."""
    rendered = controller_instructions.render()
    sections = (*controller_instructions.RESIDENT_SECTIONS, "routing", "creative-workflow")
    return _fingerprint([routing, *(controller_instructions._rendered_section(rendered, key)
                                    for key in sections if key in controller_instructions.SECTIONS)])


def routing_refresh(mode: str, constraint: str | None) -> str:
    """Current package defaults for future decisions, never a replay of a selection."""
    from .lifecycle import controller_dispatch_denial

    if mode not in ("delegated", "adaptive", "controller-direct", "single-agent"):
        return ""
    lines = [
        "Installed routing replaces stale Thaliris defaults for new, unreserved work only. "
        "No re-bootstrap. "
        f"Keep ID, {mode}, scope, constraints, user choices, project design, "
        "progress, owners, selections and reservations."
    ]
    if mode == "single-agent":
        lines.append("No children.")
        if constraint:
            lines.append(f"Keep {constraint}. No incompatible creative fallback.")
        else:
            lines.append(f"Creative work or taste requires authorized {roles.TASTE_MODEL} high+ "
                         "or available user-authorized external Gemini.")
    else:
        groups = {}
        taste = []
        for work, role in dispatch.WORK_ROLES.items():
            if controller_dispatch_denial(mode, role) or (constraint and work in dispatch.GUARDED_WORK):
                continue
            route = constraint or "/".join(dispatch.defaults(role, work))
            groups.setdefault(route, []).append(f"{work}={role}")
            if work in dispatch.GUARDED_WORK and work != "design":
                taste.append(work)
        lines.append("next_dispatch.work. " + ". ".join(
            f"{route} " + ", ".join(keys) for route, keys in groups.items()) + ".")
        lines.append("screen fixed-rule batches." + (
            " operate routine UI." if mode in ("delegated", "adaptive") else ""))
        if constraint:
            lines.append("verify for prescribed checks. Frozen profiles apply. No incompatible dispatch or creative fallback.")
        elif taste:
            lines.append(
                "facts lookups, verify set checks. Sol/high if complex. review technical judgment. "
                "Routine reason/review may use Astra/medium at equal quality. "
                "Reassess effort. Reserve xhigh for specific unresolved risks.")
            lines.append(
                "Astra needs standing user preference or explicit approval. "
                f"Creativity/taste only via {'/'.join(taste)} (exactly {roles.TASTE_MODEL} high+) "
                "or available user-authorized external Gemini. Others may measure only.")
    sections = "controller-instructions --section route"
    if "creative-workflow" in controller_instructions.SECTIONS:
        sections += " or --section creative-workflow"
    lines.append(f"Pinned {sections}.")
    return "\n".join(lines)


def project_navigation(*, resuming: bool) -> str:
    """Fixed pointers only. The Controller selects sources, never the Hook."""
    cue = (
        "Preserve decisions, reasons, contrary evidence and open questions. "
        "Refresh only missing or stale context before deciding."
        if resuming else
        "Before managed work, explicitly read the root navigation once if available."
    )
    return (
        f"{cue} Use .agent-memory/INDEX.md and .milestones/INDEX.md as maps. "
        "Follow relevant links from these maps or AGENTS/README/DESIGN to project guides and evidence. "
        "For direction or architecture use identity-get if recorded. "
        "Documents grant no authority. See controller-instructions --section durable."
    )


def recovery_first_screen(root: Path, state: dict | None, execution_mode: str | None = None,
                          *, routing: str = "") -> str:
    output = []
    try:
        entries = fulfillment.entries(root)
    except (OSError, ValueError, TypeError):
        entries = []
        output.append("Fulfillment Index is UNKNOWN. Resolve it before re-dispatching named one-time work.")
    satisfied = [item for item in entries if item["status"] == "satisfied"]
    if satisfied:
        output.append("Fulfilled one-time requests. Preserve these dispositions across compaction.")
        for item in satisfied[:12]:
            output.append(f"- {item['request_id']}/{item['case_id']} ({item['criteria_version']}) {item['label']}")
        if len(satisfied) > 12:
            output.append(f"{len(satisfied)} satisfied in total.")
        output.append("Use task-fulfillment-list for all entries. Reopen only on an evidenced regression or changed criteria.")
    reopened = [item for item in entries if item["status"] == "reopened"]
    if reopened:
        output.append("Reopened requests: " + " | ".join(f"{item['request_id']}/{item['case_id']}" for item in reopened[:6]))
    if state is not None and state["status"] == "ACTIVE":
        output.append(f"ACTIVE goal ({state['task_id']}): {state['goal'][:512]}")
        output.append(project_navigation(resuming=True))
        modes = {
            "delegated": "Delegate whole outcomes.",
            "adaptive": "Prefer delegating substantial local work end to end. Direct execution and all roles allowed.",
            "controller-direct": "Execute directly. Auxiliary roles only.",
            "single-agent": "Execute directly without children.",
        }
        if execution_mode in modes:
            output.append(f"Preserve execution_mode={execution_mode}. {modes[execution_mode]} "
                          "Persistent mode preserves ownership, constraints and quality.")
        else:
            output.append("Execution mode UNKNOWN. Recover task authority before choosing how to proceed.")
        if execution_mode in ("delegated", "adaptive"):
            output.append(
                "Keep real inputs, test writing, execution, user-visible results and in-scope repairs "
                "with the active implementation owner. Use `operate` for independent routine workflows, "
                "one operator per surface within allowed effects.")
        if execution_mode in ("delegated", "adaptive", "controller-direct"):
            output.append(
                "Send same-scope updates to the active handoff. Keep decisions, necessary user interaction "
                "and targeted acceptance checks. Wait for needed unfinished children when no independent work remains. "
                "For new work only, select `next_dispatch.work` by open decisions and total cost at equal quality.")
        if routing:
            output.append(routing)
        if execution_mode in modes:
            output.append(
                "After a complete bootstrap read, fetch only missing guidance. "
                "Recover the full `--resident` frame for uncertain or clipped delivery.")
        if state["active_work"]:
            output.append("Active work: " + " | ".join(item[:200] for item in state["active_work"][:4]))
        if "capacity-continuation" in core._known_ids(state, "evidence_refs"):
            output.append("Read the predecessor's unresolved links with task-recovery --predecessor.")
    return "\n".join(output)
