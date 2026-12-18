"""Translate a Controller's explicit deliverable into one native dispatch."""
from __future__ import annotations

from pathlib import Path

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
SCREEN_BOUNDARY = "Read-only batch screening by explicit rules. Return uncertain cases for judgment."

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
    "facts": "Answer bounded factual questions with cited evidence. Read only.",
    "operate": "Own a routine computer workflow, including reading the screen. Keep to the target and allowed side effects.",
    "implement": "Implement a settled design. Return unresolved creative or aesthetic choices.",
    "design": "Resolve coupled implementation decisions that require no creative or aesthetic judgment.",
    "ideate": "Propose distinct creative directions and their risks. Read only.",
    "creative": "Create or refine work requiring creative or aesthetic judgment.",
    "verify": "Run prescribed objective checks against existing evidence. Read only.",
    "review": "Review technical correctness only. Leave aesthetic judgment to critique. Read only.",
    "critique": "Independently assess creative or aesthetic quality. Read only.",
}


def valid_work(record: dict, *, unresolved: bool) -> bool:
    """Legacy records have no work. A work selection belongs to the Controller."""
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


def resolve(selection: object) -> dict:
    """Normalize new input without consulting handoff text or persisted aliases."""
    if not isinstance(selection, dict):
        raise ValueError("invalid next dispatch evidence selection")
    result = dict(selection)
    if "work" in result:
        work = result["work"]
        if not isinstance(work, str) or work not in WORK_ROLES:
            raise ValueError("next_dispatch.work must be one of " + ", ".join(WORK_ROLES))
        if result.setdefault("role", WORK_ROLES[work]) != WORK_ROLES[work]:
            raise ValueError(f"next_dispatch.work={work} requires role={WORK_ROLES[work]}")
    role = result.get("role")
    binding = roles.get_codex_binding(role) if isinstance(role, str) else None
    if binding is not None:
        result.setdefault("expected_agent_type", binding.native_profile)
    profile = result.get("expected_agent_type")
    if (set(result) - {"role", "work", "expected_agent_type", "candidate", "requirement_refs", "durable_paths", "fulfillment"}
            or not {"candidate", "requirement_refs"} <= set(result)
            or not isinstance(role, str) or not isinstance(profile, str)
            or roles.native_agent_roles().get(profile) != role
            or not roles.delegation_allowed("controller", role)):
        raise ValueError("invalid next dispatch evidence selection")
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
