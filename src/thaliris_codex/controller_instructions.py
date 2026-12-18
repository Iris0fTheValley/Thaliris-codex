"""Explicit retrieval of Controller procedures; never a child injection."""
from collections.abc import Iterable
from pathlib import Path
import hashlib
import json
import os
import re
import shlex

from . import dispatch, roles
from .execution_observation import INSTRUCTIONS as _EXECUTION_OBSERVATION_INSTRUCTIONS


_WAITING_INSTRUCTIONS = (
    "Finish independent work first. One long native wait per needed unfinished direct child. "
    "Never poll or sleep. Check status once on wake-only. UNKNOWN without proof."
)

RESIDENT_SECTIONS = ("start", "route", "retain-evidence", "decide-completion")

_WORK_SUMMARIES = {
    "screen": "fixed-rule read-only batch",
    "operate": "routine computer use",
    "verify": "prescribed read-only checks",
    "facts": "bounded discovery",
    "implement": "settled edits",
    "curate": "knowledge",
    "reason": "synthesis",
    "review": "technical challenge/judgment",
    "design": "coupled engineering",
    "ideate": "concepts",
    "creative": "create",
    "critique": "choose/rate",
}

SECTIONS = {
    "start": "Start",
    "route": "Route",
    "retain-evidence": "Handoff",
    "decide-completion": "Acceptance",
    "delivery": "Guidance delivery and retrieval",
    "startup": "Startup and admission",
    "authority": "Persistent authority",
    "task-recovery": "Task recovery",
    "host-maintenance": "Host maintenance",
    "routing": "Routing, selected context, evidence and acceptance",
    "creative-workflow": "Creative decisions across media",
    "handoff": "Handoff and operational acceptance",
    "workstreams": "Workstream endpoints and review",
    "durable": "Durable retrieval and knowledge admission",
    "identity": "Project identity",
    "completion": "Product completion, native completion and mechanical closure",
    "diagnosis": "Causal diagnosis and acceptance",
}

# Leave space for the cursor, integrity metadata and ordinary bootstrap diagnostics.
RESIDENT_CHUNK_JSON_BYTES = 2880


def runner_command(path: Path, *, platform: str | None = None) -> str:
    """Quote a selected runner for the platform's documented shell syntax."""
    if (platform or os.name) == "nt":
        return "& '" + str(path).replace("'", "''") + "'"
    return shlex.quote(str(path))


def _resident_routes() -> str:
    """Only group work keys with the same default and the same minimum."""
    groups: dict[str, list[str]] = {}
    for work, summary in _WORK_SUMMARIES.items():
        route = "/".join(dispatch.defaults(dispatch.WORK_ROLES[work], work))
        if work == "design":
            route = f"min {route}"
        elif work in dispatch.GUARDED_WORK:
            route = f"exact {route}+"
        groups.setdefault(route, []).append(f"`{work}` {summary}")
    return "\n".join(f"- {route} {', '.join(items)}" for route, items in groups.items())


def render(runner: str = "<installed pinned runner>", *, section: str | None = None) -> str:
    source = Path(__file__).with_suffix(".md").read_text(encoding="utf-8")
    rows = []
    for work, role in dispatch.WORK_ROLES.items():
        purpose = dispatch.boundary(role, work)
        model, effort = dispatch.defaults(role, work)
        default = f"{model}/{effort}"
        source = source.replace(f"@{work.upper()}_DEFAULT@", default)
        source = source.replace(f"@{work.upper()}_MODEL@", model)
        rows.append(f"| `{work}` | `{role}` | {purpose} | {default} |")
    rendered = (source.replace("@ASTRA_MODEL@", roles.ASTRA_DEFAULT_MODEL)
                .replace("@RESIDENT_ROUTES@", _resident_routes())
                .replace("@VERIFIER_DEFAULT@", "/".join(dispatch.defaults("verifier", None)))
                .replace("@INVESTIGATOR_DEFAULT@", "/".join(dispatch.defaults("investigator", None)))
                .replace("@SOL_MODEL@", roles.SOL_DEFAULT_MODEL)
                .replace("@RUNNER@", runner)
                .replace("@ROLE_ROWS@", "\n".join(rows))
                .replace("@WAITING_INSTRUCTIONS@", _WAITING_INSTRUCTIONS)
                .replace("@EXECUTION_OBSERVATION_INSTRUCTIONS@", _EXECUTION_OBSERVATION_INSTRUCTIONS.strip()))
    return rendered if section is None else _rendered_section(rendered, section)


def _rendered_section(rendered: str, section: str) -> str:
    heading = "## " + SECTIONS[section] + "\n"
    selected = rendered.split(heading, 1)[1].split("\n## ", 1)[0]
    return heading + selected


def index(runner: str) -> str:
    return "# Controller procedure index\n\nBootstrap normally includes the entire resident frame. " \
        f"Recover clipping with `{runner} controller-instructions --resident`. " \
        f"For smaller slices use `{runner} controller-instructions --resident --offset 0 --limit 1024` " \
        "and follow the returned commands in order. " \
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


def verify_resident_chunks(chunks: Iterable[dict[str, object]]) -> str:
    """Check an optional bootstrap prefix and recovery rows, without asserting receipt."""
    parts = []
    end = 0
    metadata = None
    terminal = False
    for chunk in chunks:
        if "controller_guidance" in chunk:
            if parts:
                raise ValueError("unexpected resident bootstrap after first chunk")
            chunk = {
                **{key.removeprefix("controller_guidance_"): value for key, value in chunk.items()
                   if key.startswith("controller_guidance_")},
                "controller_guidance_sha256": chunk.get("controller_guidance_sha256"),
                "controller_guidance_utf8_bytes": chunk.get("controller_guidance_utf8_bytes"),
                "content": chunk["controller_guidance"], "offset_unit": "unicode-code-points",
            }
        current = tuple(chunk.get(key) for key in (
            "controller_guidance_sha256", "controller_guidance_utf8_bytes",
            "delivery_sha256", "delivery_utf8_bytes", "delivery_code_points",
        ))
        if metadata is None:
            metadata = current
        part = chunk.get("content")
        if (terminal or current != metadata or chunk.get("offset") != end
                or chunk.get("offset_unit") != "unicode-code-points" or not isinstance(part, str) or not part):
            raise ValueError("inconsistent resident chunk metadata or offset")
        end += len(part)
        terminal = end == metadata[4]
        if (chunk.get("end_offset") != end or "next_offset" not in chunk
                or chunk["next_offset"] != (None if terminal else end)):
            raise ValueError("invalid resident continuation offset")
        parts.append(part)
    if not terminal or metadata is None:
        raise ValueError("incomplete resident delivery")
    digest, byte_count, delivery_digest, delivery_bytes, _ = metadata
    frame = "".join(parts)
    encoded = frame.encode("utf-8")
    if len(encoded) != delivery_bytes or hashlib.sha256(encoded).hexdigest() != delivery_digest:
        raise ValueError("resident delivery integrity mismatch")
    begin = "<!-- THALIRIS CONTROLLER GUIDANCE BEGIN -->\n"
    end_marker = f"\n<!-- THALIRIS CONTROLLER GUIDANCE END sha256={digest} utf8_bytes={byte_count} -->\n"
    if not frame.startswith(begin) or not frame.endswith(end_marker):
        raise ValueError("invalid resident frame")
    body = frame[len(begin):-len(end_marker)].encode("utf-8")
    if len(body) != byte_count or hashlib.sha256(body).hexdigest() != digest:
        raise ValueError("resident body integrity mismatch")
    return frame


def guidance_delivery_fields(runner: str, acknowledged_sha256: str | None = None) -> dict[str, object]:
    """Deliver resident guidance once within budget, with a bounded fallback.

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
    if complete:
        verify_resident_chunks([fields])
    else:
        fields["controller_guidance_delivery_instructions"] = (
            "INCOMPLETE: read all of controller_guidance and follow controller_guidance_next_command. "
            "Read each full content and follow next_command until next_offset is null. "
            "Recover clipping or a changed render via controller-instructions --resident. "
            "Never acknowledge a clipped or filtered copy."
        )
    return fields
