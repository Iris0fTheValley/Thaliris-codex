"""Translate a Controller's explicit deliverable into one native dispatch."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from . import roles


WORK_ROLES = {
    "screen": "investigator",
    "facts": "investigator",
    "reason": "reasoning-specialist",
    "ideate": "reviewer",
    "operate": "implementer",
    "implement": "implementer",
    "design": "focused-implementer",
    "creative": "focused-implementer",
    "verify": "verifier",
    "review": "reviewer",
    "critique": "reviewer",
    "curate": "curator",
}
SCREEN_DEFAULT = ("gpt-6-luna", "high")
SCREEN_BOUNDARY = "Apply a supplied rule to a read-only batch. Return uncertain cases. Use `facts` for investigation."

_TASTE_WORK = ("ideate", "creative", "critique")
GUARDED_WORK = frozenset(("design", *_TASTE_WORK))

# Only these deliverables specialize their ordinary role for one dispatch.
_WORK_DEFAULTS = {
    "screen": SCREEN_DEFAULT,
    "facts": (roles.SOL_DEFAULT_MODEL, "medium"),
    "operate": ("gpt-6.1-terra", "medium"),
    "verify": ("gpt-6.1-terra", "medium"),
    **{work: (roles.TASTE_MODEL, "high") for work in _TASTE_WORK},
}
_WORK_BOUNDARIES = {
    "screen": SCREEN_BOUNDARY,
    "facts": "Find and cite evidence for a bounded question. Read only. Use `screen` for fixed-rule batches.",
    "operate": "Own a routine computer workflow within the target and allowed side effects. Prefer a browser tab or app window when sufficient. Use whole-device input only when needed and minimize disruption to the user.",
    "implement": "Implement a settled plan. Return open decisions to the Controller (`design` for coupled engineering, `creative` for taste).",
    "design": "Resolve coupled engineering decisions. Use `implement` for settled edits and `creative` when taste is required.",
    "ideate": "Explore distinct creative directions and how they affect the audience. Read only.",
    "creative": "Create or refine work requiring creative or aesthetic judgment. Use `design` for coupled engineering alone.",
    "verify": "Run prescribed objective checks against existing evidence. Read only.",
    "review": "Review technical correctness only. Leave aesthetic judgment to critique. Read only.",
    "critique": "Independently assess creative or aesthetic quality. Read only.",
}


# The native tool exposes task_name even when its message is opaque. Never
# store a user-chosen name or use this routing key as native identity proof.
RETRY_PREFIX = "th_retry_"
DIRECT_PREFIX = "th__"
DIRECT_OFFER = (
    "Keep pending selections and retries. For later plain spawns, one call via "
    "task_name=th__work__candidate__ref[__ref...] (lowercase, unique, registered refs, matching role)."
)


def direct_requested(name: object) -> bool:
    return isinstance(name, str) and name.startswith(DIRECT_PREFIX)


def _cold_candidates(state: dict) -> bool:
    # A cold ID index lacks the original candidate spellings.
    return any({"handoffs", "observations", "judgments"}.intersection(entry.get("ids", {}))
               for entry in state.get("archive", []))


def _direct_refs(state: dict) -> dict[str, str | None]:
    known: dict[str, str | None] = {}
    for item in state.get("evidence_continuity", {}).get("requirements", []):
        key = item["id"].lower()
        if re.fullmatch("[a-z0-9]+(?:_[a-z0-9]+)*", key):
            known[key] = item["id"] if key not in known and item["id"].isascii() else None
    return known


def direct_available(state: dict) -> bool:
    return not _cold_candidates(state) and any(_direct_refs(state).values())


def direct_selection(name: str, state: dict) -> dict:
    """Decode an explicit fresh selection against this locked task only."""
    parts = name.removeprefix(DIRECT_PREFIX).split("__")
    if (len(parts) < 3 or not direct_requested(name)
            or not all(re.fullmatch("[a-z0-9]+(?:_[a-z0-9]+)*", part) for part in parts)):
        raise ValueError("Use th__work__candidate__ref[__ref...] in lowercase or task-evidence-register.")
    work, candidate, *refs = parts
    data = state.get("evidence_continuity", {})
    known = _direct_refs(state)
    if len(set(refs)) != len(refs) or not all(known.get(ref) for ref in refs):
        raise ValueError("Use distinct, uniquely matched registered refs or task-evidence-register with exact IDs.")
    # Candidate labels are case-sensitive, including for repair feedback.
    history = {"handoffs", "observations", "judgments"}
    if _cold_candidates(state):
        raise ValueError("Candidate history is archived. Use task-evidence-register with the exact candidate.")
    candidates = (item["candidate"] for kind in history for item in data.get(kind, []))
    if any(old != candidate and old.lower() == candidate for old in candidates):
        raise ValueError("Candidate differs only by case. Use task-evidence-register with the exact candidate.")
    return resolve({"work": work, "candidate": candidate, "requirement_refs": [known[ref] for ref in refs]})


def prior_feedback(state: dict, selection: dict, evidence: dict | None = None) -> dict | None:
    """Both ways of selecting fresh work must surface the same repair feedback."""
    if ("external" not in selection and selection["role"] in {"implementer", "focused-implementer"}
            and selection.get("work") in {None, "implement", "design", "creative"}
            and selection["candidate"] != "UNKNOWN"):
        from thaliris import core
        from . import repair_feedback
        return repair_feedback.prior_feedback(state, selection, evidence if evidence is not None else core.evidence_summary(state))
    return None


def retry_name(identity: str) -> str:
    # The handoff already carries a fresh random-looking digest. Keep the
    # generated name short for the native tool and rotate it on every failure.
    return RETRY_PREFIX + identity[-22:]


def valid_retry_name(name: object) -> bool:
    return isinstance(name, str) and bool(re.fullmatch(RETRY_PREFIX + "[a-f0-9]{22}", name))


def valid_package_id(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[a-f0-9]{24}", value))


def upgrade_selection(ledger: dict) -> None:
    """Old selections had no package ID and held retries in the fresh slot."""
    selection = ledger.get("next_evidence_dispatch")
    if not isinstance(selection, dict):
        return
    if "package_id" not in selection:
        seed = json.dumps([ledger["task_id_hash"], selection], sort_keys=True).encode()
        selection["package_id"] = hashlib.sha256(seed).hexdigest()[:24]
    if "retry_workstream" in selection:
        if ledger.get("dispatch_retries") or not valid_package_id(selection["package_id"]):
            raise ValueError("invalid legacy dispatch retry")
        ledger["dispatch_retries"] = {retry_name(selection["package_id"]): ledger.pop("next_evidence_dispatch")}


def receipt(selection: dict, name: str | None = None, *, compact: bool = False) -> dict:
    omit = {"owner_session_id_hash", "retry_workstream", "custom_role_id"}
    if compact:
        omit.update(("requirement_refs", "durable_paths"))
    result = {key: value for key, value in selection.items() if key not in omit}
    if name:
        result["task_name"] = name
        if selection["retry_workstream"] is not None:
            result["workstream_id"] = selection["retry_workstream"]
    return result


def recovery(ledger: dict, *, compact: bool = False) -> dict:
    """Only unreserved packages. The owner Hook bounds the delta after matching its cursor."""
    result = {}
    selected = ledger.get("next_evidence_dispatch")
    retries = ledger.get("dispatch_retries", {})
    if selected:
        result["next_dispatch"] = receipt(selected, compact=compact)
    if retries:
        result["dispatch_retries"] = [receipt(item, name, compact=compact) for name, item in retries.items()]
    return result


def valid_work(record: dict, *, unresolved: bool) -> bool:
    """Legacy records have no work. A work selection belongs to the Controller."""
    if "external" in record or record.get("role") in roles.EXTERNAL_RELAYS:
        route = record.get("external")
        return (isinstance(route, dict) and "work" not in record and record.get("depth", 1) == 1
                and isinstance(route.get("handoff_id"), str) and re.fullmatch("handoff-[a-f0-9]{32}", route["handoff_id"]) is not None
                and route.get("provider") in roles.EXTERNAL_RELAYS.values()
                and roles.EXTERNAL_RELAYS.get(record.get("role")) == route["provider"])
    if "custom_role" in record or "custom_role_id" in record:
        if not ("work" in record and isinstance(record.get("custom_role"), str) and record["custom_role"]
                and isinstance(record.get("custom_role_id"), str) and re.fullmatch("[a-f0-9]{64}", record["custom_role_id"])):
            return False
    if "work" not in record:
        return True
    work = record["work"]
    if not isinstance(work, str) or work not in WORK_ROLES or record.get("depth", 1) != 1:
        return False
    # A retired role/profile remains disposable, never bindable. Its former
    # mapping cannot be checked against today's registry.
    return unresolved or (WORK_ROLES[work] == record.get("role")
                          and isinstance(record.get("expected_agent_type"), str)
                          and roles.native_agent_roles().get(record["expected_agent_type"]) == record["role"])


def valid_route(route: object) -> bool:
    return (isinstance(route, dict) and set(route) == {"model", "reasoning_effort"}
            and isinstance(route["model"], str) and bool(route["model"].strip())
            and (route["reasoning_effort"] is None or
                 isinstance(route["reasoning_effort"], str) and bool(route["reasoning_effort"].strip())))


def _definition_id(definition: dict) -> str:
    return hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()


def specialization(root: Path, record: dict) -> str:
    """Never substitute another definition after selection, including on retry."""
    name = record.get("custom_role")
    if not name:
        return ""
    from . import custom_roles
    try:
        definition = custom_roles.lookup(root, name)
    except ValueError as exc:
        raise ValueError(f"{exc} Restore the definition or cancel and reselect the dispatch.") from exc
    if definition["work"] != record["work"] or _definition_id(definition) != record["custom_role_id"]:
        raise ValueError("Custom role changed. Restore its definition or cancel and reselect the dispatch.")
    return (f"Custom role {name} ({definition['source']}, work={record['work']}). "
            "Apply within the assigned scope and native role permissions.\n" + definition["instructions"])


def resolve(selection: object, *, root: Path | None = None) -> dict:
    """Normalize new input without consulting handoff text or persisted aliases."""
    if not isinstance(selection, dict):
        raise ValueError("next_dispatch requires an object with work (or role), candidate and requirement_refs")
    if "external" in selection:
        from . import external_roles
        if root is None:
            raise ValueError("External dispatch requires a project root.")
        return external_roles.resolve(root, selection)
    result = dict(selection)
    if "custom_role" in result:
        from . import custom_roles
        if root is None:
            raise ValueError("A project root is required for custom_role.")
        name = result.pop("custom_role")
        definition = custom_roles.lookup(root, name)
        if "provider" in definition:
            raise ValueError("For this external role use consult --json with custom_role, candidate, requirement_refs, external.provider and an authorized external.prompt.")
        if result.setdefault("work", definition["work"]) != definition["work"]:
            raise ValueError("Omit work or match the custom role's declared work.")
    if "work" in result:
        work = result["work"]
        if not isinstance(work, str) or work not in WORK_ROLES:
            raise ValueError("next_dispatch.work must be one of " + ", ".join(WORK_ROLES)
                             + ". Choose by deliverable and open decisions in controller-instructions --section routing.")
        if result.setdefault("role", WORK_ROLES[work]) != WORK_ROLES[work]:
            raise ValueError(f"next_dispatch.work={work} requires role={WORK_ROLES[work]}")
    if not {"candidate", "requirement_refs"} <= result.keys():
        raise ValueError("Include both candidate and requirement_refs in next_dispatch.")
    role = result.get("role")
    binding = roles.get_codex_binding(role) if isinstance(role, str) else None
    if binding is None or not roles.delegation_allowed("controller", role):
        raise ValueError("Specify next_dispatch.work or a delegable role. Use controller-instructions --section routing.")
    if role in roles.EXTERNAL_RELAYS:
        raise ValueError("Use consult --json with work, candidate, requirement_refs and external {provider, model, prompt} for a new external brief.")
    profile = result.setdefault("expected_agent_type", binding.native_profile)
    if not isinstance(profile, str) or roles.native_agent_roles().get(profile) != role:
        raise ValueError(f"Omit next_dispatch.expected_agent_type to use {binding.native_profile} for role={role}.")
    fields = ("work", "role", "expected_agent_type", "candidate", "requirement_refs", "durable_paths", "fulfillment")
    if extra := result.keys() - fields:
        if extra & {"model", "reasoning_effort"}:
            raise ValueError("Move permitted model and reasoning_effort overrides from next_dispatch to spawn_agent.")
        raise ValueError("Limit next_dispatch to these fields. " + ", ".join(fields))
    if "custom_role" in selection:
        result.update(custom_role=name, custom_role_id=_definition_id(definition))
    return result


def defaults(role: str, work: str | None) -> tuple[str, str]:
    return _WORK_DEFAULTS.get(work, roles.ROLE_MODEL_ROUTING_DEFAULTS[role])


def boundary(role: str, work: str | None) -> str:
    return _WORK_BOUNDARIES.get(work, roles.get_role(role).purpose)


def design_conflict(model: object, effort: object) -> str:
    """Compare numeric releases within Astra. Other families have no implied rank."""
    if roles.is_astra_model(model) and effort in roles.HIGH_OR_ABOVE:
        version = model.split("-")[1].split(".")
        if tuple(int(part) for part in version[:2]) >= (6, 3):
            return ""
    return ("THALIRIS_DESIGN_ROUTE_CONFLICT: design requires gpt-6.3-astra or newer Astra at high or above. "
            "Use thaliris-focused-implementer without lower overrides. Resolve any frozen policy conflict with the user.")


def route_conflict(work: str | None, model: object, effort: object) -> str:
    """Enforce the same limits on registration, fixed profiles and spawn overrides."""
    if work == "design":
        return design_conflict(model, effort)
    if work in _TASTE_WORK and (model != roles.TASTE_MODEL or effort not in roles.HIGH_OR_ABOVE):
        return (f"THALIRIS_TASTE_ROUTE_CONFLICT: {work} requires exactly {roles.TASTE_MODEL} at high or above "
                "for native dispatch. Remove conflicting overrides or resolve frozen policy conflicts with the user.")
    return ""


def hint(root: Path, selection: dict, constraint: str | None) -> dict:
    """Describe the intended route before any write. This is no Host observation."""
    role, profile = selection["role"], selection["expected_agent_type"]
    work = selection.get("work")
    if "external" in selection:
        if constraint:
            raise ValueError("THALIRIS_EXECUTION_CONSTRAINT: external models are unavailable under a frozen constraint.")
        route = selection["external"]
        return {"provider": route["provider"], "model": route["model"], "source": "external-cli",
                "transport_model": defaults(role, None)[0],
                "boundary": "Text-only. Omit model and effort on spawn_agent. Give the child only relay_command."}
    model, effort, _ = roles.agent_profiles(constraint)[profile + ".toml"]
    source = "fixed-profile"
    if constraint == "luna-only":
        if profile != roles.get_codex_binding(role).native_profile:
            if work is not None:
                raise ValueError("THALIRIS_EXECUTION_CONSTRAINT: luna-only permits only ordinary semantic role profiles.")
            source = "blocked-by-luna-only"
        else:
            # The frozen policy allows newer Luna releases and multiple efforts.
            from .codex_adapter import execution_profile_semantics
            binding = execution_profile_semantics(root, constraint)["roles"][role]
            model, effort, source = binding["model"], binding["reasoning_effort"], constraint
    elif model is None:
        model, effort = defaults(role, work)
        source = f"{work}-default" if work in _WORK_DEFAULTS else "role-default"
    if conflict := route_conflict(work, model, effort):
        raise ValueError(conflict)
    return {"model": model, "reasoning_effort": effort, "source": source,
            "boundary": boundary(role, work)}
