"""One text-only foreign assignment, independent of its optional Codex transport."""
from __future__ import annotations

from pathlib import Path
import json
import uuid

from thaliris import core

from . import external_cli, roles


# No project write privileges or delegated control travel with a brief.
_WORK = {
    "screen": ("investigator", "Apply the supplied rule to the given items. Flag uncertain cases."),
    "facts": ("investigator", "Extract facts and cite the supplied sources. Flag missing evidence."),
    "reason": ("reasoning-specialist", "Answer the question from the brief, distinguishing assumptions from evidence."),
    "review": ("reviewer", "Challenge technical correctness using the supplied material."),
    "ideate": ("reviewer", "Explore distinct creative directions for the audience."),
    "critique": ("reviewer", "Assess the supplied creative work from the audience's perspective."),
    "creative": ("reasoning-specialist", "Create the requested original text. Return the work directly."),
}


def validate(work: str, provider: str, model: str) -> None:
    external_cli.validate_model(provider, model)
    if not isinstance(work, str) or work not in _WORK:
        raise ValueError("External text roles support " + ", ".join(_WORK) + ". Use a native executor for file edits.")
    if work in {"ideate", "critique", "creative"} and not (provider == "antigravity" and model.startswith("gemini-")):
        raise ValueError("External creative judgment requires an authorized Antigravity Gemini model.")


def resolve(root: Path, selection: dict) -> dict:
    """Only explicit Controller input can send a brief. Never infer it from a native message."""
    from . import custom_roles

    if set(selection) - {"external", "candidate", "requirement_refs", "work", "custom_role"}:
        raise ValueError("Use next_dispatch.external with provider, model and prompt. Omit native overrides.")
    if not {"candidate", "requirement_refs"} <= selection.keys():
        raise ValueError("Include candidate and requirement_refs in next_dispatch.")
    external = selection["external"]
    if (not isinstance(external, dict) or set(external) - {"provider", "model", "prompt"}
            or not isinstance(external.get("prompt"), str) or not external["prompt"].strip()):
        raise ValueError("Supply next_dispatch.external with provider, model and an authorized nonblank text prompt.")
    provider, model = external.get("provider"), external.get("model")
    work = selection.get("work")
    brief = external["prompt"]
    if "custom_role" in selection:
        definition = custom_roles.lookup(root, selection["custom_role"])
        if "provider" not in definition or provider != definition["provider"]:
            raise ValueError("Select an external custom role and explicitly match its provider.")
        if ("work" in selection and work != definition["work"]) or ("model" in external and model != definition["model"]):
            raise ValueError("Omit work and model or match the external custom role.")
        work, model = definition["work"], definition["model"]
        brief = definition["instructions"] + "\n\n" + brief
    validate(work, provider, model)
    if provider not in core.FOREIGN_HOSTS:
        raise ValueError(f"Update Thaliris Core to the adapter's pinned revision for {provider} support.")
    relay = next(role for role, host in roles.EXTERNAL_RELAYS.items() if host == provider)
    route = {"work": work, "provider": provider, "model": model}
    if "custom_role" in selection:
        route["custom_role"] = selection["custom_role"]
    return {"role": relay, "expected_agent_type": roles.get_codex_binding(relay).native_profile,
            "candidate": selection["candidate"], "requirement_refs": selection["requirement_refs"],
            "external": route, "_brief": brief}


def producer(selection: dict) -> str:
    return _WORK[selection["external"]["work"]][0]


def reserve(root: Path, state: dict, selection: dict) -> dict:
    """Keep the brief exclusively in Core's foreign body store, out of the relay ledger."""
    route = selection["external"]
    producer, mission = _WORK[route["work"]]
    record = {"id": "handoff-" + uuid.uuid4().hex, "producer": producer, "parent_handoff_id": None,
              "candidate": selection["candidate"], "requirement_refs": selection["requirement_refs"]}
    settings = json.dumps({k: route[k] for k in ("provider", "model")}, separators=(",", ":"))
    prompt = settings + "\n" + mission + "\n\n" + selection.pop("_brief")
    result = core.reserve_foreign_handoff(state, record, executor_host=route["provider"], prompt=prompt, root=root)
    route["handoff_id"] = result["handoff_id"]
    return result


def inventory(provider: str | None, *, root: Path) -> dict:
    """Only an explicit Antigravity inventory request contacts its CLI."""
    entries = {}
    for role, host in roles.EXTERNAL_RELAYS.items():
        if provider and host != provider:
            continue
        item = {"agent_type": roles.get_codex_binding(role).native_profile,
                "work": [w for w in _WORK if host == "antigravity" or w not in {"creative", "ideate", "critique"}]}
        try:
            if host == "antigravity" and not provider:
                external_cli.executable(host, root=root)
                item.update(source="installed", discover="xhost-models --provider antigravity")
            else:
                item.update(models=external_cli.discover(host, root=root), source="offline-aliases" if host == "claude" else "agy models")
        except (OSError, RuntimeError, ValueError) as exc:
            item.update(error=str(exc))
        entries[host] = item
    return {"ok": all("error" not in x for x in entries.values()) if provider else True, "providers": entries}
