"""Console interface: every normal stdout response is exactly one JSON value."""
from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from . import __version__
from . import codex_adapter, codex_bootstrap, foreign_session, lifecycle, task_authority, roles, host_maintenance, runtime_identity, diagnostics, observation_transport, project_identity
from thaliris import core, fulfillment, identity
from thaliris.errors import TASK_REVISION_CONFLICT, ThalirisError, error_envelope
from thaliris.core import TaskStateSchemaIncompatible, artifact_get, catalog, document_get, milestone_check, rollback, stale, task_artifact, task_get, task_promote, task_show, task_status, task_update


class _Parser(argparse.ArgumentParser):
    """Normal errors are machine-readable too; help remains argparse-native."""
    def error(self, message: str) -> None:
        raise ValueError(message)


def _task_status(root: Path, *, suppress_protocol_notice: bool, evidence_offset: int = 0,
                 view: str = "compact", since_revision: int | None = None) -> dict[str, object]:
    """Attach the one-shot lifecycle notice at the Codex CLI boundary."""
    anchor = task_authority.read(root)
    constraint_status = None
    if anchor is not None:
        try:
            try:
                task_authority.check(root)
            except task_authority.ExecutionConstraintUnsatisfied as exc:
                # Integrity holds; only the installation leaves the constraint.
                task_authority.check(root, enforce_execution_constraint=False)
                constraint_status = {"status": "UNSATISFIED", "reason": str(exc)[:256],
                                     "managed_control": "REFUSED", "available": ["task-abandon", "task-close"]}
            conflict = False
        except (ValueError, OSError):
            conflict = True
        if conflict:
            return {"ok": False, "status": "TASK_AUTHORITY_CONFLICT", "task_id": anchor["task_id"],
                    "authority_sha256": task_authority.digest(task_authority.path(root)),
                    "recovery_action": "task-recover-authority --expected-authority-sha256 <authority_sha256> --reason <reason>"}
    contract = anchor["contract"] if anchor is not None else None
    if view == "judge":
        from . import judgment_groups
        state = core._load_state(root)
        packet = core.task_status_packet(state, view="compact", root=root, since_revision=since_revision,
                                         contract=contract)
        out = {k: packet[k] for k in ("ok", "Task", "Verification", "Claims", "Changes Since") if k in packet}
        out.update(view=view, **judgment_groups.page(root, state, evidence_offset))
    else:
        out = task_status(root, evidence_offset=evidence_offset, view=view, since_revision=since_revision,
                          contract=contract)
    identity_summary = project_identity.summary(root)
    if identity_summary is not None:
        out["Project Identity"] = identity_summary
    if anchor is not None:
        out["Task Authority"] = {"status": anchor["status"], "provenance": anchor["provenance"],
                                 "execution_mode": anchor["contract"]["execution_mode"],
                                 "host_actor_assurance": "UNKNOWN", "authority_sha256": task_authority.digest(task_authority.path(root))}
        if constraint_status is not None:
            out["Task Authority"]["execution_constraint"] = constraint_status
        trust = codex_adapter.host_hook_trust_state()
        if trust["matches_installed_hooks"] != "YES":
            # Inactive or untrusted hooks never attach the Controller identity.
            out["Task Authority"]["host_hook_trust"] = {key: trust[key] for key in ("status", "recovery")}
    if not suppress_protocol_notice:
        out.update(lifecycle.status_notices(root, str(out["Task"]["id"]),
                                            active=anchor is not None and anchor["status"] == "ACTIVE"))
    return out


def _controller_evidence_output(root: Path, args: argparse.Namespace, out: dict) -> dict:
    """Retain decision evidence beside Controller operation results.

    The evidence is the Core compact summary: totals plus a bounded list of
    open items (paged by ``next_offset``), not the full Evidence Continuity
    page. A write response that already carries it, and a revision conflict
    whose ``changes_since`` embeds it, are not given a second copy. A task that
    uses declared checks, typed claims or adaptive mode also gets the same
    bounded ``Verification``/``Claims``/``Advisories`` lines as the hook packet.
    """
    if args.command not in {
        "task-update", "task-artifact", "task-promote", "task-evidence-register",
        "task-judge", "task-close", "task-mode", "task-dispose-dependency",
        "task-observe", "task-check", "task-verify", "document-maintain", *project_identity.MUTATIONS,
    }:
        return out
    role = getattr(args, "role", "controller")
    if role is None and out.get("ok") and getattr(args, "controller_session_id_hash", None) is not None:
        # The evidence adapter has already admitted the inferred Controller.
        role = "controller"
    if role != "controller":
        return out
    expected = getattr(args, "selected_task_id", None) or out.get("task_id")
    try:
        if expected and core.selected_task(root) != expected:
            return out  # A different task's evidence cannot explain this receipt.
        state = core._load_state(root)
        if expected and state.get("task_id") != expected:
            return out
        if "evidence" not in out and out.get("code") != TASK_REVISION_CONFLICT and state.get("evidence_continuity"):
            out = {**out, "evidence": core.evidence_summary(state)}
    except (ValueError, OSError, RuntimeError, KeyError, TypeError):
        return out if "evidence" in out or out.get("code") == TASK_REVISION_CONFLICT else {**out, "evidence": {"status": "UNKNOWN"}}
    try:
        anchor = task_authority.read(root)
        lines = lifecycle.verification_lines(root, state, anchor["contract"] if anchor is not None else None)
    except (ValueError, OSError, RuntimeError, KeyError, TypeError):
        # An unreadable standing is surfaced, never treated as green.
        lines = {"Verification": {"status": "UNKNOWN"}} if state.get("checks") else {}
    return {**out, **{key: value for key, value in lines.items() if key not in out}}


def _input_source(value: str | None, input_path: str | None, *, authority: bool = False) -> str | dict:
    """Return the requested path or decode one inline object.

    ``--input`` is a file path (``-`` reads stdin). ``--json`` carries one inline
    JSON object, optionally in the ``utf8-base64:`` transport that the PreToolUse
    hook applies to a single-quoted literal so shell quoting cannot alter it.
    """
    if (value is None) == (input_path is None):
        raise ThalirisError("INPUT_SOURCE_INVALID", "exactly one of --input or --json is required",
                            recovery="pass --input <file|-> or --json '<one JSON object>'")
    if input_path is not None:
        return input_path
    try:
        body = observation_transport.decode(value)
    except ValueError as exc:
        inline, file = ("--authority-json", "--authority-contract") if authority else ("--json", "--input")
        raise ThalirisError(
            "INPUT_JSON_INVALID", f"invalid {inline}: " + str(exc),
            recovery=f"write one UTF-8 JSON object to a file and retry one standalone runner invocation with {file} FILE",
        ) from exc
    if not isinstance(body, dict):
        raise ThalirisError("INPUT_NOT_OBJECT", "task input must be a JSON object",
                            recovery="wrap the payload in a JSON object")
    return body


@contextlib.contextmanager
def _input_path(value: str | None, input_path: str | None, *, authority: bool = False):
    """Reuse the existing contract, registration and identity file readers."""
    source = _input_source(value, input_path, authority=authority)
    if isinstance(source, str):
        yield source
        return
    with tempfile.TemporaryDirectory(prefix="thaliris-json-") as directory:
        path = Path(directory) / "input.json"
        path.write_bytes(json.dumps(source, ensure_ascii=False).encode("utf-8"))
        yield str(path)


_LEDGER_WRITES = {"task-update", "task-judge", "task-check", "task-promote", "task-artifact", *project_identity.MUTATIONS}


def _ledger_input(args: argparse.Namespace) -> dict | None:
    """Finish all blocking input and validation before taking the task lock."""
    if args.command == "task-artifact":
        return None
    if args.command in project_identity.MUTATIONS:
        return identity._read_identity_input(args.input)
    source = _input_source(getattr(args, "json", None), args.input)
    if isinstance(source, str):
        return core._read_input(source)
    core._check_json(source)
    return source


def _ledger_write(root: Path, args: argparse.Namespace) -> dict:
    actor = codex_adapter.controller_actor(args.role)
    revision = args.base_revision
    if args.command == "task-judge":
        if args.usage and not args.close:
            raise ValueError("task-judge --usage requires --close")
        if args.close and not args.selected_task_id:
            raise ValueError("pass --task-id <task> before task-judge --close")
    source = _ledger_input(args)
    grouped = args.command == "task-judge" and "groups" in source
    if grouped and not args.selected_task_id:
        raise ValueError("use the same explicit --task-id as task-status --view judge")
    with task_authority.checked_transaction(root):
        if args.command == "task-update":
            out = task_update(root, actor, revision, source)
        elif args.command == "task-judge":
            if args.close:
                if core.selected_task(root) != args.selected_task_id:
                    raise ThalirisError("TASK_IDENTITY_CONFLICT", "selected task changed before judgment")
                codex_adapter.require_controller_owner(root, args.selected_task_id, args.controller_session_id_hash,
                                                       "task-judge --close")
            if grouped:
                from . import judgment_groups
                source = judgment_groups.expand(root, revision, source)
            out = core.task_judge(root, actor, revision, source, compact_evidence=True,
                                  override_reason=args.override_reason)
            if args.close and out.get("ok"):
                # Core has committed. Keep this receipt even if the checkpoint
                # or the separate close fails. Render current evidence only once.
                receipt = {k: v for k, v in out.items() if k != "evidence"}
                codex_adapter.checkpoint_committed(root, {"judgment": receipt})
                return receipt
        elif args.command == "task-check":
            out = core.task_check(root, actor, revision, source, supersede=args.supersede)
        elif args.command == "task-promote":
            out = task_promote(root, actor, revision, source)
        elif args.command == "task-artifact":
            out = task_artifact(root, revision, args.id, args.path, args.summary,
                                producer=codex_adapter.semantic_role(args.producer_role) if args.producer_role else None,
                                registered_by=actor, evidence_refs=args.source_ref or None, supersedes=args.supersedes or None)
        elif args.command in project_identity.MUTATIONS:
            out = getattr(identity, args.command.replace("-", "_"))(root, actor, revision, source)
        else:
            raise ValueError("unknown ledger write")
        if out.get("ok"):
            task_authority.checkpoint(root)
        return out


def _with_judgment(out: dict, judgment: dict) -> dict:
    if judgment:
        out["judgment"] = judgment
        if not out.get("ok") and out.get("status") != "DONE":
            out["recovery"] = ("Judgment recorded. Check task-status first. Retry only task-close if still needed. "
                               + (out.get("recovery") or "")).rstrip()
    return out


def _write_utf8(text: str, *, newline: bool = True) -> None:
    """Write text as UTF-8 bytes, independent of the process console code page.

    Output that keeps non-ASCII characters (bootstrap, controller guidance and
    hook context and grouped judgments) must not be re-encoded by a locale code page such as cp1252
    or cp936. Other commands stay ASCII-escaped JSON.
    """
    text = text + "\n" if newline else text
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is None:
        sys.stdout.write(text)
        return
    sys.stdout.flush()
    buffer.write(text.encode("utf-8"))
    buffer.flush()


def _write_utf8_line(text: str) -> None:
    _write_utf8(text)


def _add_global_arguments(parser: argparse.ArgumentParser) -> None:
    """Add the options accepted before a command.

    The command probe below intentionally uses this same grammar.  Keeping
    these declarations in one place prevents schema routing from drifting
    away from the real CLI parser when a global option is added or its
    argparse behaviour changes.
    """
    parser.add_argument("--pretty", action="store_true")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--task-id", dest="selected_task_id", help="explicit task selection; not an authority grant")
    parser.add_argument("--session-id", help="Controller-selected session association; Host assurance remains UNKNOWN")


_INPUT_HELP = {
    "task-update": "append mechanical ledger records with strict revision CAS",
    "task-evidence-register": "register requirements and handoffs with strict revision CAS",
    "task-judge": 'record one judgment, an atomic {"judgments":[...]} batch or groups from task-status --view judge',
    "task-check": ('Controller-only: declare one check {"id","requirement_refs","command":[argv],"cwd","timeout_s","files":[...]} '
                   'or an atomic batch {"checks":[...]}; Core runs the argv without a shell'),
}


def _add_usage(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--usage", nargs="?", const=True, default=False, choices=("roles",), metavar="roles",
                        help="read full native task history for tokens and credits, or use --usage roles for a compact breakdown")
    parser.add_argument("--controller-session-id-hash", help=argparse.SUPPRESS)


def _parser(*, hook_only: bool = False) -> argparse.ArgumentParser:
    p = _Parser(
        prog="thaliris",
        description=(
            "Thaliris: durable records, identities, provenance, explicit retrieval, "
            "and lifecycle binding for Codex workflows"
        ),
    )
    _add_global_arguments(p)
    sub = p.add_subparsers(dest="command", required=True)
    if not hook_only:
        _add_cli_commands(sub)
    q = sub.add_parser("audit-hook", help=argparse.SUPPRESS)
    q.add_argument("event", choices=lifecycle.HOOK_EVENTS)
    q.add_argument("--managed-hook-abi", help=argparse.SUPPRESS)
    q.add_argument("--maintenance-replay-contract", help=argparse.SUPPRESS)
    return p


def _add_cli_commands(sub) -> None:
    sub.add_parser("runtime-check", help="report this public console's interpreter and package origin without mutation")
    q = sub.add_parser("execution-wait", help="retrieve packaged helper or run an owned foreground observation")
    q.add_argument("--tool-source", action="store_true", help="include packaged JS source in the read-only guide")
    q.add_argument("arguments", nargs=argparse.REMAINDER)
    controller_help = sub.add_parser("controller-instructions", help="list or retrieve Controller procedures without admission or mutation")
    from . import controller_instructions
    controller_selection = controller_help.add_mutually_exclusive_group()
    controller_selection.add_argument("--section", choices=controller_instructions.SECTIONS)
    controller_selection.add_argument("--resident", action="store_true", help="retrieve complete normal Controller guidance explicitly")
    controller_help.add_argument("--offset", type=int, help="retrieve a bounded resident chunk at this Unicode code-point offset")
    controller_help.add_argument("--limit", type=int, help="override the bounded chunk size with 1–16384 Unicode code points")
    controller_help.add_argument("--expected-sha256", help="pin resident recovery to the canonical body digest")
    q = sub.add_parser("init")
    q.add_argument(
        "--accept-managed-instruction-sha256",
        help="explicitly authorize replacement of exactly this current managed instruction block",
    )
    for name in ("bootstrap-check", "doctor", "stale", "milestone-check", "memory-status", "uninstall"):
        sub.add_parser(name)
    install = sub.add_parser("codex-install", help="install stable Thaliris Host identities and hook ABI")
    install.add_argument("--executable", help="absolute Thaliris executable for Host hooks")
    install.add_argument("--sha256", help="exact SHA-256 pin for --executable")
    install.add_argument("--execution-constraint", choices=roles.EXECUTION_CONSTRAINTS, help="install constrained execution bindings for the same semantic roles; tasks must explicitly select the matching constraint")
    install.add_argument("--maintenance-contract", required=True, metavar="FILE", help="UTF-8 JSON selecting actual human Host maintenance intent and immutable candidate")
    remove = sub.add_parser("codex-uninstall", help="remove only Thaliris-owned Host integration")
    remove.add_argument("--maintenance-contract", required=True, metavar="FILE")
    plan = sub.add_parser("codex-maintenance-plan", help="inspect identities and propose a Host maintenance contract without approving ownership")
    plan.add_argument("operation", choices=("codex-install", "codex-uninstall"))
    plan.add_argument("--executable", required=True)
    plan.add_argument("--source-pin", required=True)
    plan.add_argument("--human-instruction", required=True)
    plan.add_argument("--refresh-model-catalog", action="store_true", help="explicitly request an upstream catalog refresh")
    plan.add_argument("--execution-constraint", choices=roles.EXECUTION_CONSTRAINTS)
    plan.add_argument("--catalog-recovery-project-root", type=Path, help="propose SessionStart catalog restoration after loss of this project's activation marker; defaults to --root")
    plan.add_argument("--catalog-recovery-source-root", type=Path, help="also propose restoration when this explicitly selected source directory disappears")
    sub.add_parser("codex-model-catalog-refresh", help="Controller-only: refresh the receipt-owned model catalog from the current Codex CLI (catalog file and its receipt entry only)")
    q = sub.add_parser("codex-bootstrap", help="perform one-shot project-external Codex bootstrap")
    q.add_argument("--hook-attestation", help=argparse.SUPPRESS)
    q.add_argument("--controller-guidance-sha256", help="omit exact guidance already present in the current context")
    q = sub.add_parser("catalog", help="discover bounded durable document metadata")
    q.add_argument("path", nargs="?")
    q = sub.add_parser("document-get", help="retrieve 1 to 8 explicitly selected durable documents")
    q.add_argument("path", nargs="+")
    sub.add_parser("identity-status", help="read-only Project Identity state and one-line summary")
    q = sub.add_parser("identity-get", help="read the recorded identity, selected items, or one amendment or challenge")
    q.add_argument("--version", type=int)
    q.add_argument("--item", action="append")
    q.add_argument("--amendment")
    q.add_argument("--challenge")
    q = sub.add_parser("identity-trace", help="trace registered relations around one reference; registered relations only")
    q.add_argument("ref")
    q.add_argument("--direction", choices=("up", "down", "both"), default="both")
    q.add_argument("--depth", type=int, default=1)
    for name in project_identity.MUTATIONS:
        q = sub.add_parser(name, help="Controller-only Project Identity record (needs the selected ACTIVE task)")
        q.add_argument("--role", required=True, choices=codex_adapter.role_choices())
        q.add_argument("--base-revision", required=True, type=int)
        q.add_argument("--input", required=True)
    q = sub.add_parser("identity-note", help="Controller-only: record, retract or list the user's verbatim long-term project statements (no task needed)")
    q.add_argument("--role", required=True, choices=codex_adapter.role_choices())
    source = q.add_mutually_exclusive_group()
    source.add_argument("--input", help="JSON object file path, or - for stdin: {quote,kind?,context?,refs?} or {retract,reason}")
    source.add_argument("--json", help="one inline JSON object (single-quoted literal or utf8-base64:...)")
    source.add_argument("--list", action="store_true", help="list noted statements")
    q.add_argument("--include-retracted", action="store_true", help="with --list, include retracted notes")
    q = sub.add_parser("identity-suggest", help="Controller-only: set or clear the identity-offer preference at a scope, only on the user's words (no task needed)")
    q.add_argument("--role", required=True, choices=codex_adapter.role_choices())
    q.add_argument("--scope", required=True, choices=("session", "workspace", "project", "global"))
    setting = q.add_mutually_exclusive_group(required=True)
    setting.add_argument("--on", action="store_true")
    setting.add_argument("--off", action="store_true")
    setting.add_argument("--clear", action="store_true")
    q = sub.add_parser("task-start")
    q.add_argument("goal")
    q.add_argument("--milestone")
    q.add_argument("--input")
    authority = q.add_mutually_exclusive_group()
    authority.add_argument("--authority-contract", metavar="FILE_PATH", help="path to the Controller-selected UTF-8 JSON contract")
    authority.add_argument("--authority-json", metavar="OBJECT", help="Controller-selected JSON contract as one single-quoted literal. The managed hook supplies the current session.")
    q.add_argument("--hook-attestation", help=argparse.SUPPRESS)
    q.add_argument("--bootstrap-receipt", dest="bootstrap_receipt")
    q.add_argument("--controller-bridge-sha256", help=argparse.SUPPRESS)
    q = sub.add_parser("task-abandon", help="explicitly archive and release an incomplete ACTIVE task")
    q.add_argument("--task-id", required=True)
    q.add_argument("--revision", required=True, type=int)
    q.add_argument("--state-sha256", required=True)
    q.add_argument("--lifecycle-sha256", required=True)
    q.add_argument("--reason", required=True)
    q.add_argument("--hook-attestation", help=argparse.SUPPRESS)
    q = sub.add_parser("task-recover-authority", help="continue existing authority: preserve conflicts, restore recorded intent and baseline, fence known old children")
    q.add_argument("--expected-authority-sha256", required=True)
    q.add_argument("--reason", required=True)
    q = sub.add_parser("task-recover-state", help="archive an incompatible task state before starting a new task")
    q.add_argument("--expected-sha256", required=True)
    q.add_argument("--abandon-active", action="store_true", help="confirm abandonment of the archived ACTIVE task")
    q.add_argument("--hook-attestation", help=argparse.SUPPRESS)
    q.add_argument("--controller-bridge-sha256", help=argparse.SUPPRESS)
    q = sub.add_parser("task-dispose-dependency", help="abandon a selected dependency; native execution and writing risk remain UNKNOWN")
    selector = q.add_mutually_exclusive_group(required=True)
    selector.add_argument("--handoff-id")
    selector.add_argument("--conflict-id", help="exact identity-conflict id named by a THALIRIS_NATIVE_IDENTITY_COLLISION refusal")
    q.add_argument("--base-revision", type=int, required=True)
    q.add_argument("--expected-lifecycle-sha256", required=True)
    q.add_argument("--reason", required=True)
    from . import xhost
    q = sub.add_parser("xhost-models", help="list external role bindings or discover one provider's models")
    q.add_argument("--provider", choices=xhost.PROVIDERS)
    q = sub.add_parser("consult", help="ask an authorized external text model directly, without a relay",
        description="One direct text consultation on this task. Supply work or custom_role, candidate, "
                    "requirement_refs and external {provider, model, prompt}. Only share permitted text. "
                    "Use xhost-models for IDs. Omit model for a named external role.")
    source = q.add_mutually_exclusive_group(required=True)
    source.add_argument("--json", help="one inline selection object, without a next_dispatch wrapper")
    source.add_argument("--input", help="UTF-8 JSON selection file or - for stdin")
    q.add_argument("--base-revision", type=int, help="optionally require this exact task revision")
    q.add_argument("--xhost-ticket", help=argparse.SUPPRESS)
    q = sub.add_parser("xhost-reserve", help="reserve a read-only external handoff on the current task")
    q.add_argument("--role", required=True, choices=xhost.READONLY_ROLES)
    q.add_argument("--base-revision", type=int, required=True)
    q.add_argument("--input", required=True, help="UTF-8 JSON file containing the selected handoff")
    q.add_argument("--xhost-ticket", help=argparse.SUPPRESS)
    q = sub.add_parser("xhost-run", help="launch an exact reserved foreign handoff from the associated Controller")
    q.add_argument("--handoff", required=True)
    q.add_argument("--launch-ticket", help=argparse.SUPPRESS)
    q = sub.add_parser("xhost-result", help="read the integrity-checked result of a selected foreign handoff")
    q.add_argument("--handoff", required=True)
    q = sub.add_parser("task-associate", help="explicitly associate this session with the selected task")
    q.add_argument("--expected-authority-sha256", required=True)
    q = sub.add_parser("task-mode", help="Controller-selected execution mode transition with authority and revision CAS")
    q.add_argument("--mode", choices=task_authority.MODES, required=True)
    q.add_argument("--human-instruction", required=True)
    q.add_argument("--base-revision", type=int, required=True)
    q.add_argument("--expected-authority-sha256", required=True)
    for name in ("task-update", "task-evidence-register", "task-judge", "task-check", "document-maintain"):
        q = sub.add_parser(name, help=_INPUT_HELP.get(name), allow_abbrev=name != "task-judge")
        q.add_argument("--role", required=True, choices=codex_adapter.role_choices())
        q.add_argument("--base-revision", required=True, type=int)
        if name == "document-maintain":
            q.add_argument("--input", required=True)
        else:
            source = q.add_mutually_exclusive_group(required=True)
            source.add_argument("--input", help="JSON object file path, or - for stdin")
            source.add_argument("--json", help="one inline JSON object (single-quoted literal or utf8-base64:...)")
        if name == "task-evidence-register":
            q.add_argument("--controller-session-id-hash", help=argparse.SUPPRESS)
        if name == "task-judge":
            q.description = (
                'With the same explicit --task-id as task-status --view judge, use {"groups":[["key","outcome","reasoning"]]} '
                'and optionally a fourth field [1,2] for prior judgments you address. Otherwise use one '
                'judgment object or an atomic ordered batch {"judgments":[...]}. '
                "Use registered observation_refs for this candidate and requirement. "
                "A supports count is not an observation ID. If none exist, verify the finding "
                "and record your own task-observe before judging with the returned revision."
            )
            q.add_argument("--override-reason", help="recorded reason for judging satisfied while a declared check is not green")
            q.add_argument("--close", action="store_true",
                           help="with explicit --task-id, separately attempt task-close after judgment. "
                                "Judgment persists on refusal. Overrides apply only to judgment. Required for --usage.")
            _add_usage(q)
        if name == "task-check":
            q.add_argument("--supersede", action="store_true",
                           help="re-declare an existing check id, accepting its current command and file content")
        if name == "document-maintain":
            q.add_argument("--task-id", help="exact task selection supplied by the native handoff")
            q.add_argument("--handoff-id")
    q = sub.add_parser("task-observe", help="append selected handoff evidence, or Controller local facts with payload base_revision CAS",
                       description=lifecycle.EVIDENCE_INVOCATION)
    q.add_argument("--role", choices=codex_adapter.role_choices(), help="optional when native producer identity is supplied by the Hook")
    q.add_argument("--task-id", help="exact task selection supplied by the native handoff")
    q.add_argument("--handoff-id")
    q.add_argument("--agent-id-hash")
    q.add_argument("--controller-session-id-hash", help=argparse.SUPPRESS)
    observation = q.add_mutually_exclusive_group(required=True)
    observation.add_argument("--input")
    observation.add_argument("--observation-json", help="one inline JSON observation; useful to readonly native roles")
    observation.add_argument("--text", type=observation_transport.decode_text, help="one selected local finding for the bound native handoff")
    source = q.add_mutually_exclusive_group()
    source.add_argument("--source-path", type=observation_transport.decode_text, help="evidence file locator, optionally including a line number")
    source.add_argument("--source-command", type=observation_transport.decode_text, help="command that supplied evidence, recorded as text")
    q.add_argument("--uncertainty", type=observation_transport.decode_text, help="optional uncertainty about the finding supplied with --text")
    q.add_argument("--base-dir", help="directory used to resolve relative evidence paths (defaults to the managed root)")
    q = sub.add_parser("work-prompts-update", allow_abbrev=False,
                       help="preview or apply an explicitly authorized local work preference merge")
    q.add_argument("--base-revision", required=True, type=int)
    q.add_argument("--input", required=True, type=Path, help="absolute private JSON file under your user profile")
    q.add_argument("--current-user-intent", required=True, action="store_true",
                   help="assert that the active human instruction explicitly authorizes this local preference update")
    q.add_argument("--apply", metavar="PLAN_SHA256", help="apply this exact preview, otherwise preview only")
    q.add_argument("--task-id", help=argparse.SUPPRESS)
    q.add_argument("--prompt-ticket", help=argparse.SUPPRESS)
    q = sub.add_parser("task-fulfillment", help="record one owning Controller disposition for a named one-time request")
    source = q.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", help="fulfillment entry JSON file path, or - for stdin")
    source.add_argument("--json", help="inline fulfillment entry JSON")
    q.add_argument("--expected-sha256", help="current entry digest for replacement; omit for a new request and case")
    q.add_argument("--task-id", help=argparse.SUPPRESS)
    q.add_argument("--controller-session-id-hash", help=argparse.SUPPRESS)
    q = sub.add_parser("task-fulfillment-list", help="read the project Fulfillment Index")
    q.add_argument("--request-id")
    q.add_argument("--case-id")
    q = sub.add_parser("task-recovery", help="retrieve the owning Controller's Inbox or capacity continuation")
    _add_usage(q)
    q.add_argument("--inbox-ref", help="exact Inbox receipt digest")
    q.add_argument("--predecessor", action="store_true", help="select the linked predecessor snapshot")
    q.add_argument("--task-id", help=argparse.SUPPRESS)
    q = sub.add_parser("task-verify", help="run one declared check and record its result (Controller, or a bound child as its handoff producer)",
                       description=lifecycle.EVIDENCE_INVOCATION)
    q.add_argument("--role", choices=codex_adapter.role_choices(), help="optional when native producer identity is supplied by the Hook")
    q.add_argument("--check", required=True, help="declared check id")
    q.add_argument("--base-revision", type=int, help="optional strict revision CAS, enforced before the run and at the append")
    q.add_argument("--task-id", help="exact task selection supplied by the native handoff")
    q.add_argument("--handoff-id")
    q.add_argument("--agent-id-hash")
    q.add_argument("--controller-session-id-hash", help=argparse.SUPPRESS)
    sub.add_parser("task-show")
    q = sub.add_parser("task-status", help="bounded Controller routing packet (compact by default)")
    q.add_argument("--view", choices=("compact", "full", "judge"), default="compact",
                   help="compact: counts and summary, full: Evidence Continuity page, judge: open groups for task-judge (requires --task-id)")
    q.add_argument("--since-revision", type=int, help="add a bounded review hint for changes after this revision")
    q.add_argument("--evidence-offset", type=int, default=0)
    q.add_argument("--suppress-protocol-notice", action="store_true", help=argparse.SUPPRESS)
    q = sub.add_parser("task-get", help="retrieve one current-task object by ID")
    q.add_argument("id")
    q = sub.add_parser("artifact-get", help="retrieve one bounded task Artifact body by ID")
    q.add_argument("id")
    q = sub.add_parser("task-artifact", help="register a bounded external task artifact pointer")
    q.add_argument("--role", default="controller", choices=codex_adapter.role_choices())
    q.add_argument("--base-revision", required=True, type=int)
    q.add_argument("--id", required=True)
    q.add_argument("--path", required=True)
    q.add_argument("--summary", required=True)
    q.add_argument("--producer-role", choices=codex_adapter.role_choices())
    q.add_argument("--source-ref", action="append", default=[])
    q.add_argument("--supersedes", action="append", default=[])
    q = sub.add_parser("task-close", allow_abbrev=False, help="close at the specified revision, optionally with --usage [roles]")
    _add_usage(q)
    q.add_argument("--base-revision", required=True, type=int)
    q.add_argument("--override-reason", help="recorded reason for closing while a declared check is not green")
    q = sub.add_parser(
        "task-promote",
        help="persist Controller-selected durable records",
        description="Store exactly the records selected by the Controller; metadata is descriptive only.",
        epilog=(
            'Example: {"records":[{"id":"D1","path":".agent-memory/architecture/d1.md",'
            '"title":"Decision","text":"..."}],"index_update":{"path":".agent-memory/INDEX.md",'
            '"base_sha256":"<current-index-sha256>","content":"<complete model-authored INDEX.md>"}}'
        ),
    )
    q.add_argument("--role", required=True, choices=codex_adapter.role_choices())
    q.add_argument("--base-revision", required=True, type=int)
    q.add_argument("--input", required=True)
    q = sub.add_parser("rollback")
    q.add_argument("backup")
    sub.add_parser("version")


def _request_parser() -> argparse.ArgumentParser:
    """Build a non-exiting parser for the first command positional.

    Unknown command-local options belong to ``remainder``.  The parser still
    uses the real global-option grammar, including argparse's option
    abbreviations and end-of-options marker, so command classification stays
    aligned with execution parsing without invoking any command behaviour.
    """
    p = _Parser(prog="thaliris", add_help=False)
    # ``ArgumentParser`` normally wires these to an exiting ``help`` action.
    # The probe must be safe to call while preparing an error response, so
    # retain the same zero-argument arity with a non-exiting flag instead.
    p.add_argument("-h", "--help", action="store_true", help=argparse.SUPPRESS)
    _add_global_arguments(p)
    p.add_argument("command", nargs="?")
    p.add_argument("remainder", nargs=argparse.REMAINDER)
    return p


def _requested_command(argv: list[str]) -> str | None:
    """Return the command resolved by the shared global-option grammar."""
    try:
        args, _unknown = _request_parser().parse_known_args(argv)
    except ValueError:
        return None
    return args.command


def _identity_session_key(root: Path, args: argparse.Namespace) -> str | None:
    """One stable, adapter-derived session key for identity suggestion scope.

    An explicit --session-id wins (hashed); otherwise the selected task's
    recorded Controller owner hash is used, so suggest, status and the close
    offer agree without the Controller repeating a flag. None when neither
    exists, which Core treats as "no session scope".
    """
    if getattr(args, "session_id", None):
        return lifecycle._identity_hash(args.session_id)
    try:
        task_id = core.selected_task(root)
        return lifecycle.active_controller_owner(root, str(task_id)) if task_id else None
    except Exception:  # noqa: BLE001 - a missing key only disables session scope
        return None


def main(argv: list[str] | None = None) -> int:
    # Let formatting be placed before or after a subcommand without changing
    # the command schema or emitting non-JSON normal output.
    if argv is None:
        argv = sys.argv[1:]
    if "--pretty" in argv:
        argv = ["--pretty", *[arg for arg in argv if arg != "--pretty"]]
    # Preserve the bootstrap protocol field even when argparse rejects the
    # invocation before it can construct ``args``.  This is deliberately
    # scoped to the codex-bootstrap command; other command error schemas stay
    # unchanged.  Classify the effective argv after the existing pretty-option
    # normalization so the probe and real parser see identical input.
    # Installed hooks always put the command first. Leave global options and
    # all other command classification to the full grammar.
    hook_only = bool(argv) and argv[0] == "audit-hook"
    bootstrap_requested = not hook_only and _requested_command(argv) == "codex-bootstrap"
    args = None
    root = None
    attach_evidence = False
    judgment = {}
    try:
        args = _parser(hook_only=hook_only).parse_args(argv)
        if args.command == "runtime-check":
            invoked = Path(sys.argv[0])
            if sys.platform == "win32" and invoked.suffix != ".exe":
                invoked = Path(str(invoked) + ".exe")
            out = {"ok": True, "executable": str(invoked.resolve(strict=True)),
                   "interpreter": str(Path(sys.executable).resolve(strict=True)),
                   "venv_dir": str(Path(sys.prefix).resolve(strict=True)),
                   "package_dir": str(Path(__file__).resolve(strict=True).parent),
                   "bytecode_disabled": sys.dont_write_bytecode}
            print(json.dumps(out, sort_keys=True, separators=(",", ":")))
            return 0
        root = args.root.resolve()
        if args.command != "audit-hook" and foreign_session.marker() is not None:
            # A session started by another agent is UNKNOWN, never a Controller. The environment
            # only lowers authority; it is refused before any project state is read.
            if args.command == "codex-bootstrap":
                _write_utf8_line(json.dumps(foreign_session.bootstrap_note(), ensure_ascii=False, separators=(",", ":")))
                return 0
            if args.command in foreign_session.DENIED_COMMANDS or args.command in lifecycle.RECOVERY_CONTROLLER_OPERATIONS:
                raise ValueError(foreign_session.command_denial(f"thaliris {args.command}"))
        if args.command == "execution-wait" and not args.arguments:
            from .execution_observation import guide
            _write_utf8_line(json.dumps(guide(include_source=args.tool_source), ensure_ascii=False))
            return 0
        command_task_id = getattr(args, "task_id", None) if args.command in {"task-abandon", "task-observe", "task-verify", "document-maintain", "work-prompts-update", *lifecycle.RECOVERY_CONTROLLER_OPERATIONS} else None
        if args.selected_task_id and command_task_id and args.selected_task_id != command_task_id:
            raise ValueError("conflicting selected task IDs")
        selected = args.selected_task_id or command_task_id
        if args.command == "task-status" and args.view == "judge" and not args.selected_task_id:
            raise ValueError("pass --task-id <task> before task-status --view judge")
        if selected is None and args.session_id:
            selected = lifecycle._associated_task(root, {"session_id": args.session_id})
        core.select_task(root, selected)
        if args.command in {"consult", "xhost-reserve", "xhost-run", "xhost-result"} and selected is None:
            raise ValueError("XHOST_TASK_SELECTION_REQUIRED: add --task-id <active task> before the command.")
        if args.command in {"task-observe", "task-verify"} and selected is None and args.role is None:
            raise ThalirisError("THALIRIS_EVIDENCE_IDENTITY_UNKNOWN", "native evidence task and producer are unknown",
                                recovery=lifecycle.EVIDENCE_INVOCATION,
                                details={"identity": "UNKNOWN"})
        if args.command in {"task-update", "task-artifact", "task-close", "task-promote", "task-mode", "task-associate", "task-dispose-dependency", "task-recover-authority", "task-recover-state", "task-evidence-register", "task-observe", "task-judge", "task-check", "task-verify", "document-maintain", *project_identity.MUTATIONS, *lifecycle.RECOVERY_CONTROLLER_OPERATIONS} and selected is None:
            raise ValueError("explicit --task-id or associated --session-id required for managed control")
        if args.command == "controller-instructions":
            from . import controller_instructions
            runner = controller_instructions.runner_command(codex_adapter._codex_home() / lifecycle.HOST_RUN_SCRIPT_NAME)
            chunked = args.offset is not None or args.limit is not None or args.expected_sha256 is not None
            if chunked:
                if not args.resident or args.offset is None:
                    raise ValueError("resident recovery requires --resident --offset N")
                _write_utf8_line(json.dumps(controller_instructions.resident_chunk(
                    runner, offset=args.offset, limit=args.limit, expected_sha256=args.expected_sha256),
                    ensure_ascii=False, separators=(",", ":")))
                return 0
            if args.resident:
                digest, byte_count, resident = controller_instructions.resident_digest(runner)
                _write_utf8_line(json.dumps({
                    "ok": True,
                    "controller_guidance_sha256": digest,
                    "controller_guidance_utf8_bytes": byte_count,
                    "content": controller_instructions._frame_resident(digest, byte_count, resident),
                }, ensure_ascii=False))
            else:
                content = (controller_instructions.render(runner, section=args.section) if args.section
                           else controller_instructions.index(runner))
                _write_utf8_line(json.dumps({"ok": True, "content": content}, ensure_ascii=False))
            return 0
        from . import host_transition
        if args.command not in {"codex-install", "codex-uninstall", "codex-maintenance-plan", "audit-hook", "version"} and host_transition.pending(codex_adapter._codex_home()):
            raise ValueError("HOST_TRANSITION_PENDING: replay the original standalone maintenance contract")
        # A refused foreign or transition-pending request must not trigger
        # secondary ledger reads or live verification while rendering errors.
        attach_evidence = True
        # Ledger operations check authority under their own mutation lock.
        if args.command == "document-maintain":
            task_authority.check(root)
        if args.command == "audit-hook":
            stage = "receive"
            try:
                raw = sys.stdin.buffer.read()
                # A single document-leading UTF-8 BOM is transport syntax,
                # not actor data. Strict decoding preserves all JSON content.
                stage = "decode"
                decoded = raw.decode("utf-8-sig")
                stage = "json"
                payload = json.loads(decoded)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                diagnostics.failure(stage)
                payload = None
            else:
                if not isinstance(payload, dict):
                    diagnostics.failure("json-shape")
            if args.maintenance_replay_contract is not None:
                response = lifecycle.maintenance_replay_check(root, payload, args.maintenance_replay_contract)
            else:
                response = codex_adapter.audit_hook(root, args.event, payload, args.managed_hook_abi)
            if response:
                _write_utf8(response, newline=False)
            return 0
        if args.command == "execution-wait":
            if args.tool_source:
                raise ValueError("--tool-source is retrieval only")
            from .execution_wait import main as observe
            return observe(args.arguments)
        if args.command == "init": out = codex_adapter.init(root, accept_managed_instruction_sha256=args.accept_managed_instruction_sha256)
        elif args.command == "bootstrap-check": out = codex_adapter.bootstrap_check(root)
        elif args.command in {"codex-install", "codex-uninstall"}:
            intent = host_maintenance.contract(args.maintenance_contract, args.command, codex_adapter._codex_home())
            executor, executor_bytes = host_maintenance.selected_runtime(intent["executor"])
            if Path(json.loads(executor_bytes)["package_dir"]).resolve() != Path(__file__).resolve().parent:
                raise ValueError("Host maintenance executor import origin differs from approved identity")
            interpreter = executor.parent / ("python.exe" if sys.platform == "win32" else "python")
            invoked = Path(sys.argv[0])
            # pip's Windows console launcher removes its .exe suffix in the
            # embedded __main__.py before calling this entry point.
            if sys.platform == "win32" and executor.suffix == ".exe" and invoked.suffix != ".exe":
                invoked = Path(str(invoked) + ".exe")
            if Path(sys.executable).resolve() != interpreter.resolve() or invoked.resolve() != executor:
                raise ValueError("Host maintenance must run the exact approved standalone executor")
            if args.command == "codex-install":
                out = codex_adapter.codex_install(executable=args.executable, executable_sha256=args.sha256, execution_constraint=args.execution_constraint, maintenance_contract=args.maintenance_contract)
            else:
                out = codex_adapter.codex_uninstall(maintenance_contract=args.maintenance_contract)
        elif args.command == "codex-maintenance-plan":
            home = codex_adapter._codex_home()
            if host_transition.pending(home):
                raise ValueError("HOST_TRANSITION_PENDING: replay the original maintenance contract; do not approve a partial generation")
            executable = Path(args.executable).resolve(strict=True)
            selected = {"executable": str(executable),
                "runtime_sha256": host_maintenance.digest(runtime_identity.manifest_bytes(executable)),
                "source_pin": args.source_pin}
            host_maintenance.selected_runtime(selected)
            prior = host_maintenance._installed(home)
            values = host_maintenance._files(home)
            snapshot = {name: host_maintenance.digest(value) for name, value in values.items()
                        if name not in {"AGENTS.md", "thaliris-install.json", host_maintenance.RECEIPT_NAME}}
            global_span = host_maintenance._global_owned_bytes(values.get("AGENTS.md", b""))
            if global_span is not None:
                snapshot["AGENTS.md#global"] = host_maintenance.digest(global_span)
            intent = {"format": host_maintenance.FORMAT, "operation": args.operation,
                "codex_home": str(home), "human_instruction": args.human_instruction,
                "executor": selected, "installed_runtime_sha256": host_maintenance.digest(prior) if prior else "ABSENT",
                "legacy_owned_bytes": {}}
            if args.operation == "codex-install":
                intent.update(candidate=selected, execution_constraint=args.execution_constraint)
                if args.refresh_model_catalog:
                    intent["refresh_model_catalog"] = True
                intent["catalog_recovery_project_root"] = str((args.catalog_recovery_project_root or root).resolve())
                if args.catalog_recovery_source_root is not None:
                    intent["catalog_recovery_source_root"] = str(args.catalog_recovery_source_root.resolve())
            out = {"ok": True, "maintenance_contract": intent,
                "ownership_review_snapshot": snapshot, "ownership_approved": False,
                "host_actor_assurance": "UNKNOWN", "project_files_touched": []}
        elif args.command == "codex-model-catalog-refresh":
            from . import catalog_refresh
            out = catalog_refresh.explicit(codex_adapter._codex_home())
        elif args.command == "codex-bootstrap":
            try:
                if args.controller_guidance_sha256 is None:
                    out = (codex_bootstrap.bootstrap(root, args.hook_attestation)
                           if args.hook_attestation else codex_bootstrap.bootstrap(root))
                else:
                    out = codex_bootstrap.bootstrap(
                        root,
                        args.hook_attestation,
                        controller_guidance_sha256=args.controller_guidance_sha256,
                    )
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                out = {
                    "ok": False,
                    "status": "BOOTSTRAP_UNAVAILABLE",
                    "error": str(exc),
                    "session_restart_required": False,
                    **codex_bootstrap.controller_guidance_fields(args.controller_guidance_sha256),
                }
        elif args.command == "doctor": out = codex_adapter.doctor(root)
        elif args.command == "stale": out = stale(root)
        elif args.command == "memory-status":
            data = stale(root); out = {"ok": data["ok"], "entries": len(data["entries"]), "not_fresh": data["not_fresh"]}
        elif args.command == "milestone-check": out = milestone_check(root)
        elif args.command == "catalog": out = catalog(root, args.path)
        elif args.command == "document-get": out = document_get(root, args.path)
        elif args.command == "task-start":
            receipt = args.bootstrap_receipt if args.bootstrap_receipt is not None else args.controller_bridge_sha256
            if args.bootstrap_receipt is not None and args.controller_bridge_sha256 is not None and args.bootstrap_receipt != args.controller_bridge_sha256:
                raise ValueError("conflicting bootstrap receipts")
            start_args = (root, args.goal, args.milestone, args.input, args.hook_attestation, receipt)
            if args.authority_json is not None and not args.session_id:
                raise ValueError("TASK_START_SESSION_REQUIRED: run the literal command through the managed hook or supply the current --session-id before task-start")
            if args.authority_json is not None or args.authority_contract is not None:
                with _input_path(args.authority_json, args.authority_contract, authority=True) as contract:
                    out = codex_adapter.task_start(*start_args, authority_contract=contract, session_id=args.session_id)
            else:
                out = codex_adapter.task_start(*start_args)
        elif args.command == "task-abandon": out = codex_adapter.task_abandon(root, args.task_id, args.revision, args.state_sha256, args.lifecycle_sha256, args.reason, args.hook_attestation)
        elif args.command == "task-recover-authority": out = task_authority.recover(root, args.expected_authority_sha256, args.reason)
        elif args.command == "task-recover-state": out = codex_adapter.task_recover_state(root, args.expected_sha256, args.abandon_active, args.hook_attestation, args.controller_bridge_sha256)
        elif args.command == "task-dispose-dependency": out = lifecycle.task_dispose_dependency(root, args.handoff_id, args.base_revision, args.expected_lifecycle_sha256, args.reason, args.conflict_id)
        elif args.command == "xhost-models":
            from . import external_roles
            out = external_roles.inventory(args.provider, root=root)
        elif args.command == "consult":
            from . import xhost
            selection = _input_source(args.json, args.input)
            if isinstance(selection, str):
                selection = core._read_input(selection)
            else:
                core._check_json(selection)
            out = xhost.consult_from_hook(root, selection=selection, ticket=args.xhost_ticket,
                                         base_revision=args.base_revision)
        elif args.command == "xhost-reserve":
            from . import xhost
            out = xhost.reserve_from_hook(root, role=args.role, base_revision=args.base_revision,
                                          input_file=args.input, ticket=args.xhost_ticket)
        elif args.command == "xhost-run":
            from . import xhost_runner
            out = xhost_runner.run(root, args.handoff, args.launch_ticket)
        elif args.command == "xhost-result":
            from . import xhost
            out = xhost.result(root, args.handoff)
        elif args.command == "task-associate": out = lifecycle.associate_task(root, str(core.selected_task(root)), lifecycle._identity_hash(args.session_id), args.expected_authority_sha256)
        elif args.command == "task-mode": out = task_authority.switch_mode(root, args.expected_authority_sha256, args.base_revision, args.mode, args.human_instruction)
        elif args.command in _LEDGER_WRITES:
            out = _ledger_write(root, args)
            if args.command == "task-judge" and args.close and out.get("ok"):
                judgment = out
                out = codex_adapter.task_close(root, judgment["revision"], expected_task_id=args.selected_task_id,
                                               controller_session_id_hash=args.controller_session_id_hash, usage=args.usage)
        elif args.command == "task-evidence-register":
            with _input_path(args.json, args.input) as source:
                out = codex_adapter.task_evidence_register(root, args.role, args.base_revision, source, args.controller_session_id_hash)
        elif args.command == "task-verify":
            out = codex_adapter.task_verify(root, args.role, args.check, args.handoff_id, args.agent_id_hash,
                                            base_revision=args.base_revision,
                                            controller_session_id_hash=args.controller_session_id_hash)
        elif args.command == "task-observe":
            out = codex_adapter.task_observe(root, args.role, args.handoff_id, args.agent_id_hash,
                                             args.input, args.observation_json,
                                             controller_session_id_hash=args.controller_session_id_hash,
                                             observation_text=args.text, source_path=args.source_path,
                                             source_command=args.source_command, uncertainty=args.uncertainty, base_dir=args.base_dir)
        elif args.command == "work-prompts-update":
            from . import work_prompts
            out = work_prompts.update(root, args)
        elif args.command == "task-fulfillment":
            out = codex_adapter.task_fulfillment(root, _ledger_input(args), args.expected_sha256, args.controller_session_id_hash)
        elif args.command == "task-fulfillment-list":
            if (args.request_id is None) != (args.case_id is None):
                raise ValueError("specify both --request-id and --case-id for an exact fulfillment lookup")
            out = ({"ok": True, "entries": fulfillment.entries(root)} if args.request_id is None else
                   {"ok": True, "entry": fulfillment.get(root, args.request_id, args.case_id)})
        elif args.command == "task-recovery":
            out = codex_adapter.task_recovery(root, args.controller_session_id_hash, inbox_ref=args.inbox_ref,
                                              predecessor=args.predecessor, usage=bool(args.usage))
            if args.usage:
                from .usage_projection import usage_view
                out["usage"] = usage_view(out["usage"], roles=args.usage == "roles")
        elif args.command == "document-maintain": out = codex_adapter.document_maintain(root, args.role, args.base_revision, args.input, args.handoff_id)
        elif args.command == "identity-status": out = identity.identity_status(root, session_key=_identity_session_key(root, args))
        elif args.command == "identity-note":
            from thaliris import identity_basis
            actor = codex_adapter.controller_actor(args.role)
            if args.list:
                out = identity_basis.identity_note_list(root, include_retracted=args.include_retracted)
            else:
                with _input_path(args.json, args.input) as source:
                    out = identity_basis.identity_note(root, actor, source)
        elif args.command == "identity-suggest":
            from thaliris import identity_basis
            actor = codex_adapter.controller_actor(args.role)
            out = identity_basis.identity_suggest(root, actor, args.scope, "on" if args.on else "off" if args.off else "clear", session_key=_identity_session_key(root, args))
        elif args.command == "identity-get": out = identity.identity_get(root, version=args.version, items=args.item, amendment=args.amendment, challenge=args.challenge)
        elif args.command == "identity-trace": out = identity.identity_trace(root, args.ref, args.direction, args.depth)
        elif args.command == "task-show": out = task_show(root)
        elif args.command == "task-status": out = _task_status(root, suppress_protocol_notice=args.suppress_protocol_notice, evidence_offset=args.evidence_offset, view=args.view, since_revision=args.since_revision)
        elif args.command == "task-get": out = task_get(root, args.id)
        elif args.command == "artifact-get": out = artifact_get(root, args.id)
        elif args.command == "task-close":
            out = codex_adapter.task_close(root, args.base_revision, override_reason=args.override_reason,
                                           expected_task_id=selected if args.usage else None,
                                           controller_session_id_hash=args.controller_session_id_hash, usage=args.usage)
        elif args.command == "rollback": out = rollback(root, args.backup)
        elif args.command == "uninstall": out = codex_adapter.uninstall(root)
        else: out = {"ok": True, "version": __version__}
        if (args.command == "task-close" or judgment) and out.get("ok"):
            try:
                line = project_identity.offer(root, _identity_session_key(root, args))
                if line:
                    out["identity_offer"] = line
            except Exception:  # Suggestions are optional after a committed close.
                out["identity_offer_status"] = "UNKNOWN"
        out = _controller_evidence_output(root, args, _with_judgment(out, judgment))
        if args.command == "codex-bootstrap":
            out = codex_bootstrap.ordered_response(out)
        if args.command == "codex-bootstrap" or (args.command == "task-status" and args.view == "judge"):
            _write_utf8_line(json.dumps(out, ensure_ascii=False, indent=2 if args.pretty else None,
                                        separators=None if args.pretty else (",", ":")))
        else:
            print(json.dumps(out, sort_keys=True, indent=2 if args.pretty else None, separators=None if args.pretty else (",", ":")))
        return 0 if out.get("ok", False) else 3
    except TaskStateSchemaIncompatible as exc:
        result = _with_judgment(codex_adapter.task_state_schema_error(root, exc), judgment)
        if args is not None and args.command == "codex-bootstrap":
            result.update(codex_bootstrap.controller_guidance_fields(args.controller_guidance_sha256))
            result = codex_bootstrap.ordered_response(result)
            _write_utf8_line(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        else:
            print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 3
    except (ValueError, OSError, RuntimeError, json.JSONDecodeError) as exc:
        if args is not None and args.command == "audit-hook":
            # Preserve Hook rejection without leaking payload-derived errors.
            diagnostics.failure("dispatch")
            print(json.dumps({"ok": False, "error": "HOOK_DISPATCH_FAILED"}, separators=(",", ":")))
            return 2
        result = _with_judgment(error_envelope(exc), judgment)
        if attach_evidence and args is not None and root is not None:
            result = _controller_evidence_output(root, args, result)
        if bootstrap_requested or (args is not None and args.command == "codex-bootstrap"):
            result["session_restart_required"] = False
        if args is not None and args.command == "codex-bootstrap":
            result["status"] = "BOOTSTRAP_UNAVAILABLE"
            result.update(codex_bootstrap.controller_guidance_fields(args.controller_guidance_sha256))
            result = codex_bootstrap.ordered_response(result)
            _write_utf8_line(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        else:
            print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
