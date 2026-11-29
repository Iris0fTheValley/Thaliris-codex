"""Explicit retrieval of Controller procedures; never a child injection."""
from pathlib import Path
import hashlib
import json
import os
import re
import shlex

from . import roles
from .execution_observation import INSTRUCTIONS as _EXECUTION_OBSERVATION_INSTRUCTIONS


_WAITING_INSTRUCTIONS = (
    "Finish independent work first. For a needed unfinished direct child, use one supported long native wait; "
    "never poll or sleep. Check exact status once after wake-only delivery; consume proved completion once, "
    "keeping absent proof UNKNOWN. Reassess timeouts. Observe owned processes with their tools; use the pinned "
    "runner's execution-wait --tool-source helper to observe owned long shell commands."
)

RESIDENT_SECTIONS = ("start", "route", "retain-evidence", "decide-completion")

SECTIONS = {
    "start": "Start and select the task",
    "route": "Route the work",
    "retain-evidence": "Hand off and retain evidence",
    "decide-completion": "Decide completion",
    "delivery": "Guidance delivery and retrieval",
    "startup": "Startup and admission",
    "authority": "Persistent authority",
    "task-recovery": "Task recovery",
    "host-maintenance": "Host maintenance",
    "routing": "Routing, selected context, evidence and acceptance",
    "handoff": "Handoff and operational acceptance",
    "workstreams": "Workstream endpoints and review",
    "durable": "Durable retrieval and knowledge admission",
    "identity": "Project identity",
    "completion": "Product completion, native completion and mechanical closure",
    "diagnosis": "Causal diagnosis and acceptance",
}

_ROLE_ROUTING_PURPOSES = {
    "investigator": "Selected factual discovery, including nested Scanner work",
    "curator": "Selected durable knowledge and INDEX reconciliation",
    "reasoning-specialist": "Independent challenge to the decision basis",
    "implementer": "Stable direction and deterministic convergence",
    "focused-implementer": "Coupled invariants and sustained reasoning/implementation",
    "verifier": "Optional read-only compatibility and readiness checks",
    "reviewer": "Optional independent read-only candidate challenge",
}


def _role_model_selection(role: str) -> str:
    defaults = roles.ROLE_MODEL_ROUTING_DEFAULTS.get(role)
    return "/".join(defaults) if defaults is not None else "Host/user/selected"

# Leave space for the cursor, integrity metadata and ordinary bootstrap diagnostics.
RESIDENT_CHUNK_JSON_BYTES = 2880


def runner_command(path: Path, *, platform: str | None = None) -> str:
    """Quote a selected runner for the platform's documented shell syntax."""
    if (platform or os.name) == "nt":
        return "& '" + str(path).replace("'", "''") + "'"
    return shlex.quote(str(path))


def render(runner: str = "<installed pinned runner>", *, section: str | None = None) -> str:
    source = Path(__file__).with_suffix(".md").read_text(encoding="utf-8")
    rows = "\n".join(
        f"| {role.replace('-', ' ').title()} | {_ROLE_ROUTING_PURPOSES.get(role, roles.get_role(role).purpose or role)} | "
        f"{_role_model_selection(role)} |"
        for role in roles.role_choices() if role != "controller"
    )
    rendered = source.replace("@RUNNER@", runner).replace("@ROLE_ROWS@", rows).replace(
        "@WAITING_INSTRUCTIONS@", _WAITING_INSTRUCTIONS
    ).replace(
        "@EXECUTION_OBSERVATION_INSTRUCTIONS@", _EXECUTION_OBSERVATION_INSTRUCTIONS.strip()
    )
    return rendered if section is None else _rendered_section(rendered, section)


def _rendered_section(rendered: str, section: str) -> str:
    heading = "## " + SECTIONS[section] + "\n"
    selected = rendered.split(heading, 1)[1].split("\n## ", 1)[0]
    return heading + selected


def index(runner: str) -> str:
    return "# Controller procedure index\n\nBootstrap delivers bounded guidance and a digest-pinned continuation command when more remains. " \
        f"Restart bounded recovery with `{runner} controller-instructions --resident --offset 0`. " \
        f"Follow each continuation in order. Explicit full recovery is `{runner} controller-instructions --resident`. " \
        "Retrieve recovery/maintenance when needed, or an exact section when context is missing. " \
        "Retrieval grants no authority.\n\n" + "\n".join(
            f"- {title}: `{runner} controller-instructions --section {name}`"
            for name, title in SECTIONS.items()
        ) + "\n"


def resident(runner: str) -> str:
    """Select resident guidance from a single render of the canonical source."""
    rendered = render(runner)
    return "## Thaliris owning Controller\n\n" + "\n\n".join(
        _rendered_section(rendered, name).strip() for name in RESIDENT_SECTIONS
    ) + "\n"


def resident_digest(runner: str) -> tuple[str, int, str]:
    """Return the exact resident guidance and its stable content digest."""
    content = resident(runner)
    encoded = content.encode("utf-8")
    return hashlib.sha256(encoded).hexdigest(), len(encoded), content


def _frame_resident(digest: str, byte_count: int, content: str) -> str:
    return (
        "<!-- THALIRIS CONTROLLER GUIDANCE BEGIN -->\n"
        f"{content}\n"
        f"<!-- THALIRIS CONTROLLER GUIDANCE END sha256={digest} utf8_bytes={byte_count} -->\n"
    )


def delivered_resident(runner: str) -> str:
    """Wrap the full guidance with boundaries that expose truncated output."""
    digest, byte_count, content = resident_digest(runner)
    return _frame_resident(digest, byte_count, content)


def _bounded_chunk_end(delivery: str, offset: int) -> int:
    """Fit the UTF-8 JSON-escaped content into the default budget."""
    start = offset + 1
    end = min(len(delivery), offset + RESIDENT_CHUNK_JSON_BYTES)
    while start < end:
        candidate = (start + end + 1) // 2
        encoded = json.dumps(delivery[offset:candidate], ensure_ascii=False).encode("utf-8")
        if len(encoded) - 2 <= RESIDENT_CHUNK_JSON_BYTES:  # excluding the quotes
            start = candidate
        else:
            end = candidate - 1
    return start


def _resident_chunk_from_content(runner: str, *, digest: str, byte_count: int,
                                content: str, offset: int, limit: int | None) -> dict[str, object]:
    delivery = _frame_resident(digest, byte_count, content)
    if offset >= len(delivery):
        raise ValueError("resident offset must precede the end of the framed delivery")
    end = _bounded_chunk_end(delivery, offset) if limit is None else min(offset + limit, len(delivery))
    next_offset = end if end < len(delivery) else None
    limit_option = "" if limit is None else f" --limit {limit}"
    next_command = (
        f"{runner} controller-instructions --resident --offset {end}{limit_option} "
        f"--expected-sha256 {digest}"
        if next_offset is not None else None
    )
    encoded_delivery = delivery.encode("utf-8")
    return {"ok": True, "controller_guidance_sha256": digest,
            "controller_guidance_utf8_bytes": byte_count,
            "delivery_sha256": hashlib.sha256(encoded_delivery).hexdigest(),
            "delivery_utf8_bytes": len(encoded_delivery),
            "delivery_code_points": len(delivery), "offset_unit": "unicode-code-points",
            "offset": offset, "end_offset": end,
            "next_offset": next_offset, "next_command": next_command,
            "complete_acknowledgement": False, "content": delivery[offset:end]}


def resident_chunk(runner: str, *, offset: int, limit: int | None = None,
                   expected_sha256: str | None = None) -> dict[str, object]:
    """Read a code-point slice of the exact framed delivery, without ACK state.

    Pin every continuation to the canonical-body digest. The framing and body
    are rendered once, so a Unicode boundary never splits an encoded character.
    The default measures serialized bytes; an explicit limit counts code points.
    A final slice exposes END but is not proof that prior slices were received.
    """
    from thaliris.errors import ThalirisError
    digest, byte_count, content = resident_digest(runner)
    if expected_sha256 is not None and expected_sha256 != digest:
        raise ThalirisError("CONTROLLER_GUIDANCE_CHANGED", "Controller guidance digest differs",
                            recovery=f"{runner} controller-instructions --resident --offset 0",
                            details={"controller_guidance_sha256": digest})
    if type(offset) is not int or offset < 0 or (
        limit is not None and (type(limit) is not int or not 1 <= limit <= 16384)
    ):
        raise ValueError("resident chunks require offset >= 0 and limit between 1 and 16384 Unicode code points")
    if offset and expected_sha256 is None:
        raise ValueError("resident continuation requires --expected-sha256 from its first chunk")
    return _resident_chunk_from_content(
        runner, digest=digest, byte_count=byte_count, content=content,
        offset=offset, limit=limit,
    )


def guidance_delivery_fields(runner: str, acknowledged_sha256: str | None = None) -> dict[str, object]:
    """Include a bounded first chunk unless its exact digest was acknowledged.

    The digest is a rendering hint only. It grants no task, session, Host, or
    control authority, and no delivery state is persisted between invocations.
    """
    digest, byte_count, content = resident_digest(runner)
    valid_acknowledgement = (
        isinstance(acknowledged_sha256, str)
        and re.fullmatch(r"[0-9a-f]{64}", acknowledged_sha256) is not None
    )
    matched = valid_acknowledgement and acknowledged_sha256 == digest
    fields: dict[str, object] = {
        "controller_guidance_sha256": digest,
        "controller_guidance_utf8_bytes": byte_count,
    }
    if matched:
        fields["controller_guidance_delivery"] = "OMITTED_ACKNOWLEDGED"
        return fields
    if acknowledged_sha256 is None:
        fields["controller_guidance_delivery_reason"] = "NO_PRIOR_DIGEST"
    elif not valid_acknowledgement:
        fields["controller_guidance_delivery_reason"] = "INVALID_DIGEST"
    else:
        fields["controller_guidance_delivery_reason"] = "GUIDANCE_CHANGED"
    first = _resident_chunk_from_content(
        runner, digest=digest, byte_count=byte_count, content=content,
        offset=0, limit=None,
    )
    complete = first["next_offset"] is None
    fields.update({
        "controller_guidance_delivery": "INCLUDED" if complete else "INCLUDED_INCOMPLETE",
        "controller_guidance_delivery_complete": complete,
        "controller_guidance_complete_acknowledgement": first["complete_acknowledgement"],
        "controller_guidance_offset": first["offset"],
        "controller_guidance_end_offset": first["end_offset"],
        "controller_guidance_next_offset": first["next_offset"],
        "controller_guidance_delivery_sha256": first["delivery_sha256"],
        "controller_guidance_delivery_utf8_bytes": first["delivery_utf8_bytes"],
        "controller_guidance_delivery_code_points": first["delivery_code_points"],
        "controller_guidance_next_command": first["next_command"],
        "controller_guidance": first["content"],
    })
    if not complete:
        fields["controller_guidance_delivery_instructions"] = (
            "INCOMPLETE: read all of controller_guidance and follow controller_guidance_next_command. "
            "Read each full content and follow next_command until next_offset is null. "
            "Verify contiguous offsets, matching metadata, and the verbatim joined frame's digest, "
            "lengths and BEGIN/END before digest reuse. Clipping or filtering invalidates receipt."
        )
    return fields
