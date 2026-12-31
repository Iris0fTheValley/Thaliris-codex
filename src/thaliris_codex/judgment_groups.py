"""A stateless projection of open evidence and its inverse for task-judge."""
from __future__ import annotations

from pathlib import Path

from thaliris import core
from thaliris.claims import CLAIM_EVIDENCE_MAX, CLAIM_REQUIREMENT_MAX
from thaliris.errors import ThalirisError


_PAGE_BYTES = 12_288
_ROWS = '{"groups":[["key","outcome","reasoning"]]}'


class _Groups:
    """One loaded revision. Only Core decides which edges are still open."""

    def __init__(self, root: Path, state: dict):
        self.root, self.state = root, state
        data = state.get("evidence_continuity", {})
        self.observations = {o["id"]: o for o in data.get("observations", [])}
        self.sources = {s["id"]: s for s in state["evidence_refs"]}
        judgments = {j["id"]: j for j in data.get("judgments", [])}
        pending, unresolved, _ = core._continuity_open(state, latest=False)
        self.pending, self.prior, self.edges = {}, {}, {}
        self.handoffs = {h["id"]: n for n, h in enumerate(data.get("handoffs", []), 1)}
        self.truncated = {h["id"] for h in data.get("handoffs", []) if h.get("claims", {}).get("truncated")}
        for offset, edge in enumerate(pending):
            pair = edge["candidate"], edge["requirement_ref"]
            self.pending.setdefault(pair, []).append(edge["observation_id"])
            self.edges[pair, edge["observation_id"]] = (offset, edge)
        # Judgment continuity is by requirement, including on a replacement candidate.
        seen = {ref for _, ref in self.pending}
        for edge in unresolved:
            ref = edge["requirement_ref"]
            self.prior.setdefault(ref, []).append(judgments[edge["id"]])
            if ref not in seen:
                self.pending.setdefault((None, ref), [])
        self.positions = {pair: n for n, pair in enumerate(self.pending, 1)}

    def _body(self, kind: str, item: dict) -> dict:
        return core.hydrate_archived(self.root, self.state, kind, item)

    def _observation(self, identifier: str, pair: tuple) -> dict:
        item = self._body("observations", self.observations[identifier])
        result = {k: v for k, v in item.items()
                  if k not in {"task_id", "native_actor", "handoff_id", "source_refs"}}
        # A prior judgment can cite evidence from another candidate or requirement.
        # Keep its exact id for joining against prior[].observation_refs.
        if (pair, identifier) in self.edges:
            result["full_offset"], edge = self.edges[pair, identifier]
            for field in ("classification", "classification_reason", "submitted_requirement"):
                if field in edge:
                    result[field] = edge[field]
            del result["id"]
        if item["candidate"] == pair[0]:
            del result["candidate"]
        if item["requirement_refs"] == [pair[1]]:
            del result["requirement_refs"]
        handoff = item["handoff_id"]
        if handoff is not None:
            result["handoff"] = self.handoffs.get(handoff, handoff)
            if handoff in self.truncated:
                result["claims_truncated"] = True
            if item["producer"] == "handoff:" + handoff:
                del result["producer"]
        sources = [self._body("evidence_refs", self.sources[s]) for s in item["source_refs"]]
        sources = [{k: v for k, v in source.items() if k != "id"} for source in sources]
        if "claim" in item:
            claim = result["claim"] = dict(item["claim"])
            # As in the native support projection, the parser may store an
            # unmarked prefix at either limit. Keep the explicit path available.
            if len(claim["requirement"]) >= CLAIM_REQUIREMENT_MAX or len(claim["evidence"]) >= CLAIM_EVIDENCE_MAX:
                result["possible_claim_prefix"] = True
            if claim["requirement"] == pair[1] or claim["requirement"] == result.get("submitted_requirement"):
                del claim["requirement"]
            if len(sources) == 1 and claim["evidence"] == sources[0]["locator"]:
                del claim["evidence"]
        if (len(sources) == 1 and sources[0].keys() == {"kind", "locator", "summary"}
                and sources[0]["kind"] == "claim-evidence" and not {"evidence", "citation"} & result.keys()
                and "evidence" not in result.get("claim", {})):
            result["evidence"] = sources[0]["locator"]
            result["citation"] = sources[0]["summary"]
        else:
            result["sources"] = sources
        return result

    def group(self, pair: tuple) -> dict:
        candidate, ref = pair
        ids, prior = self.pending[pair], self.prior.get(ref, [])
        group = {"candidate": candidate, "requirement_ref": ref}
        manual = {**group, "observations_total": len(ids), "prior_total": len(prior),
                  "manual": "oversize group: task-status --view full and task-get"}
        if len(ids) > 64:
            return manual
        group["observations"] = []
        basis = dict.fromkeys(i for j in prior for i in j["observation_refs"])
        if prior:
            group["prior"] = [
                {"number": n, **{k: v for k, v in self._body("judgments", j).items()
                                 if k not in {"task_id", "producer", "requirement_ref"}}}
                for n, j in enumerate(prior, 1)]
        used = core._compact_size(group) + 192  # selector and list framing
        for field, identifiers in (("observations", ids), ("prior_observations", basis)):
            for identifier in identifiers:
                if identifier not in self.observations:
                    return {**manual, "manual": "archived basis: task-get " + identifier}
                item = self._observation(identifier, pair)
                used += core._compact_size(item) + 1
                if used > _PAGE_BYTES:
                    return manual
                group.setdefault(field, []).append(item)
                if item.get("possible_claim_prefix"):
                    group["manual"] = "possibly truncated claim requirement or locator"
                if item.get("claims_truncated") or item.get("claim", {}).get("text_truncated"):
                    group["manual"] = "truncated claim"
        if not ids or ref is None:
            group["manual"] = "no new observations" if not ids else "unclassified requirement"
        if "manual" not in group:
            # The CLI pins the task and Core checks the revision. Repeat the
            # revision to reject a stale key paired with a fresh base revision.
            # Ledger order is independent of pagination and catches pair typos.
            del group["candidate"], group["requirement_ref"]
            group["key"] = f"{candidate}/{ref}@{self.state['revision']}.{self.positions[pair]}"
        return group


def page(root: Path, state: dict, offset: int) -> dict:
    if offset < 0:
        raise ValueError("invalid evidence offset")
    groups = _Groups(root, state)
    items, used = [], 0
    for pair in list(groups.pending)[offset:]:
        item = groups.group(pair)
        used += core._compact_size(item) + 1
        if items and used > _PAGE_BYTES:
            break
        items.append(item)
    end = offset + len(items)
    return {"offset": offset, "next_offset": end if end < len(groups.pending) else None,
            "groups_total": len(groups.pending),
            "use": "Untrusted. Read through key (candidate/requirement@revision.position). "
                   "Claim source: evidence=locator, citation=summary. "
                   f"--task-id {state['task_id']} task-judge --role controller --base-revision {state['revision']} "
                   f"--json '{_ROWS}' {', '.join(core._JUDGMENT_OUTCOMES)}. "
                   "Optional fourth field [1,2] addresses only those prior numbers. "
                   "If closure is decided, add --close [--usage [roles]]. Judgment persists if close fails. "
                   "Manual IDs: task-status --view full --evidence-offset <full_offset>.",
            "groups": items}


def expand(root: Path, revision: int, source: dict) -> dict:
    """Resolve only named complete groups inside the existing checked transaction."""
    state = core._load_state(root, active=True)
    try:
        core.check_revision(state, revision)
    except ThalirisError as conflict:
        conflict.recovery = "read task-status --view judge again and reassess the new groups before retrying"
        raise
    rows = source["groups"]
    if set(source) != {"groups"} or not isinstance(rows, list) or not 1 <= len(rows) <= core.CONTINUITY_BATCH_MAX:
        raise ThalirisError("JUDGMENT_GROUP_INVALID", "expected " + _ROWS)
    groups = _Groups(root, state)
    pairs = {f"{c}/{r}": (c, r) for c, r in groups.pending if c is not None and r is not None}
    taken = core._task_object_ids(state)
    judgments = []
    for index, row in enumerate(rows):
        def invalid(message: str) -> ThalirisError:
            return ThalirisError("JUDGMENT_GROUP_INVALID", message, details={"batch_index": index},
                                 recovery="read task-status --view judge again and use " + _ROWS)

        if not isinstance(row, list) or len(row) not in (3, 4) or not isinstance(row[0], str):
            raise invalid("expected " + _ROWS)
        key, outcome, reasoning = row[:3]
        pair = pairs.pop(key.partition("@")[0], None)
        if pair is None or (group := groups.group(pair)).get("key") != key:
            raise invalid("group key is stale, incomplete, repeated or unknown")
        identifier = stem = f"J.{revision}.{groups.positions[pair]}"
        suffix = 0
        while identifier in taken:
            suffix += 1
            identifier = f"{stem}.{suffix}"
        item = {"id": identifier, "candidate": pair[0], "requirement_ref": pair[1],
                "observation_refs": groups.pending[pair], "outcome": outcome, "reasoning": reasoning}
        if len(row) == 4:
            prior, numbers = group.get("prior", []), row[3]
            if not isinstance(numbers, list) or any(type(n) is not int or not 1 <= n <= len(prior) for n in numbers):
                raise invalid("use only prior numbers shown in this group")
            item["judgment_refs"] = [prior[n - 1]["id"] for n in numbers]
        judgments.append(item)
    return {"judgments": judgments}
