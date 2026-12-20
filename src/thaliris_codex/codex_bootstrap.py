"""One-shot project-external bootstrap for a Codex managed project.

This module shares protocol constants with the lifecycle adapter.  It is
installed with the canonical ``thaliris`` command, so it remains available
before a workspace has a project definition and is independent of workspace
instruction files.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from thaliris import core

from . import lifecycle, project_identity, runtime_identity, task_authority

EXPECTED_MANAGED_HOOK_ABI = lifecycle.MANAGED_HOOK_ABI
EXPECTED_ADAPTER_PROTOCOL_VERSION = lifecycle.CODEX_ADAPTER_PROTOCOL_VERSION
_GUIDANCE_OUTPUT_FIELDS = (
    "controller_guidance_delivery",
    "controller_guidance_delivery_reason",
    "controller_guidance_sha256",
    "controller_guidance_utf8_bytes",
    "controller_guidance_delivery_complete",
    "controller_guidance_complete_acknowledgement",
    "controller_guidance_delivery_instructions",
    "controller_guidance_offset",
    "controller_guidance_end_offset",
    "controller_guidance_next_offset",
    "controller_guidance_delivery_sha256",
    "controller_guidance_delivery_utf8_bytes",
    "controller_guidance_delivery_code_points",
    "controller_guidance_next_command",
    "controller_guidance",
)


def ordered_response(payload: dict[str, object]) -> dict[str, object]:
    """Put compact bootstrap diagnosis before the potentially large guidance body."""
    guidance_names = set(_GUIDANCE_OUTPUT_FIELDS)
    ordered = {key: value for key, value in payload.items() if key not in guidance_names}
    ordered.update((key, payload[key]) for key in _GUIDANCE_OUTPUT_FIELDS if key in payload)
    return ordered


def _repo_root(path: Path) -> Path:
    """Select the Git worktree root or keep a proven non-Git directory.

    This boundary does not discover descendants or create a repository. Core
    validates the selected managed root before project state is written.
    """
    path = path.resolve(strict=True)
    if not path.is_dir():
        raise ValueError("--root must be an existing directory")

    def entry_kind(target: Path, *, directory: bool) -> bool:
        try:
            mode = target.stat().st_mode
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise ValueError("Git metadata status is UNKNOWN; refusing to select a managed root") from exc
        return stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)

    def git_metadata_present() -> bool:
        if (
            entry_kind(path / "HEAD", directory=False)
            and entry_kind(path / "config", directory=False)
            and entry_kind(path / "objects", directory=True)
        ):
            return True
        current = path
        while True:
            marker = current / ".git"
            try:
                marker.lstat()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise ValueError("Git metadata status is UNKNOWN; refusing to select a managed root") from exc
            else:
                return True
            if current == current.parent:
                return False
            current = current.parent

    def discovery_environment_present() -> bool:
        return any(os.environ.get(name) for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"))

    metadata = git_metadata_present()
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return Path(result.stdout.removesuffix("\n")).resolve()
        if (
            result.returncode != 0
            and not metadata
            and not discovery_environment_present()
            and "not a git repository" in (result.stderr or "").casefold()
        ):
            return path
    except FileNotFoundError as exc:
        missing_program = exc.filename is None or Path(exc.filename).name.casefold() in {"git", "git.exe"}
        if missing_program and path.is_dir() and not metadata and not discovery_environment_present():
            return path
        raise ValueError("Git root discovery is UNKNOWN; refusing to select a managed root") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Git root discovery is UNKNOWN; refusing to select a managed root") from exc
    raise ValueError("Git root discovery is UNKNOWN; refusing to select a managed root")


def _trusted_executable() -> list[str] | None:
    """Resolve only the full Host-installed runtime identity."""
    home = lifecycle._host_home_path()
    manifest = home / runtime_identity.MANIFEST_NAME
    try:
        if manifest.is_symlink() or not manifest.is_file():
            return None
        contents = manifest.read_bytes()
        record = runtime_identity.validate_manifest_record(contents)
        executable = Path(str(record["executable"]))
        runtime_identity.validate_manifest(contents, executable, runtime_identity.manifest_identity(contents))
        return [str(executable)]
    except (OSError, ValueError, RuntimeError, TypeError):
        return None


def _invoke(executable: list[str], root: Path, command: str) -> dict[str, object]:
    try:
        result = subprocess.run(
            [*executable, "--root", str(root), command],
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "ok": False,
            "error": str(exc),
            "session_restart_required": False,
        }
    try:
        payload = json.loads(result.stdout)
    except (TypeError, json.JSONDecodeError):
        return {
            "ok": False,
            "error": "trusted executable returned non-JSON output",
            "stderr": result.stderr[-2000:],
            "session_restart_required": False,
        }
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "error": "trusted executable returned a non-object JSON value",
            "session_restart_required": False,
        }
    if result.returncode != 0:
        return {
            "ok": False,
            "error": "trusted executable returned a nonzero exit status",
            "process_returncode": result.returncode,
            "response": payload,
            # Preserve the native restart signal at this boundary as well as
            # retaining the complete native response for diagnostics.
            "session_restart_required": payload.get("session_restart_required") is True,
        }
    if command in {"bootstrap-check", "init"} and (
        payload.get("managed_hook_abi") != EXPECTED_MANAGED_HOOK_ABI
        or payload.get("executable_adapter_protocol_version") != EXPECTED_ADAPTER_PROTOCOL_VERSION
        or not _bridge_fields(payload)
    ):
        return {
            "ok": False,
            "status": "EXECUTABLE_PROTOCOL_SKEW",
            "error": "trusted executable does not expose the current hook ABI and Controller bridge protocol",
            "observed_managed_hook_abi": payload.get("managed_hook_abi"),
            "observed_adapter_protocol_version": payload.get("executable_adapter_protocol_version"),
            "session_restart_required": False,
        }
    if payload.get("session_restart_required") is True:
        return {
            "ok": False,
            "status": "EXECUTABLE_PROTOCOL_SKEW",
            "error": "trusted executable emitted an obsolete restart signal",
            "session_restart_required": False,
        }
    if command == "bootstrap-check" and payload.get("project_activation_marker_present") == "YES":
        # The narrow refresh runs in this process so it retains task selection.
        # Never use renderers from a checkout paired with a different trusted probe.
        if runtime_identity._package_dir(Path(executable[0])) != Path(__file__).resolve().parent:
            return {"ok": False, "error": "bootstrap package differs from the pinned runtime",
                    "session_restart_required": False}
    payload["session_restart_required"] = False
    payload["process_returncode"] = result.returncode
    return payload


def _restart_required(payload: dict[str, object]) -> bool:
    """The current bootstrap protocol has no restart prediction."""
    return False


def _bridge_fields(payload: dict[str, object]) -> dict[str, object]:
    """Expose one opaque receipt while keeping instruction bytes internal."""
    content = payload.get("controller_bridge_content")
    digest = payload.get("controller_bridge_sha256")
    if isinstance(content, str) and isinstance(digest, str) and hashlib.sha256(content.encode("utf-8")).hexdigest() == digest:
        return {"task_start_receipt": digest,
                "preserved_manual_followup": payload.get("preserved_manual_followup", [])}
    return {"preserved_manual_followup": payload.get("preserved_manual_followup", [])}


def _definition_recovery_fields(payload: dict[str, object]) -> dict[str, object]:
    """Keep the exact managed-span recovery decision visible at bootstrap."""
    return {
        key: payload[key]
        for key in (
            "definition_recovery_status",
            "instruction_definition_present",
            "managed_instruction_state",
            "managed_instruction_sha256",
            "expected_managed_instruction_sha256",
            "managed_instruction_recovery_action",
        )
        if key in payload
    }


def _task_preflight(root: Path) -> dict[str, object]:
    """Read exact task evidence before any project initialization."""
    if core.selected_task(root) is None:
        return {"status": "NO_TASK"}
    path = core._state_path(root)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        return {"status": "INVALID_STATE"}
    if not path.exists():
        return {"status": "NO_TASK"}
    try:
        raw = path.read_bytes()
        if len(raw) > 512 * 1024:
            raise ValueError("task state exceeds 512 KiB")
        state = core._validate_state(root, json.loads(raw.decode("utf-8")))
        if state["status"] != "ACTIVE":
            return {"status": "NO_TASK"}
        task_id = str(state["task_id"])
        lifecycle_path = lifecycle._lifecycle_path(root, task_id)
        if lifecycle_path.is_symlink() or (lifecycle_path.exists() and not lifecycle_path.is_file()):
            raise ValueError("invalid lifecycle path")
        lifecycle_raw = lifecycle_path.read_bytes() if lifecycle_path.is_file() else None
        ledger = lifecycle._load_lifecycle(lifecycle_path, task_id)
        owner = ledger.get("owner_session_id_hash")
        provenance = "TASK_START" if owner is not None else "UNKNOWN"
        if owner is None and lifecycle._pending_controller_owner(ledger) is not None:
            owner = lifecycle._pending_controller_owner(ledger)
            provenance = "DEPTH_ONE_PENDING_RESERVATION"
        if owner is not None and (not isinstance(owner, str) or re.fullmatch(r"[0-9a-f]{64}", owner) is None):
            raise ValueError("invalid lifecycle Controller owner")
        return {
            "status": "ACTIVE",
            "task_id": task_id,
            "revision": state["revision"],
            "state_sha256": hashlib.sha256(raw).hexdigest(),
            "lifecycle_sha256": hashlib.sha256(lifecycle_raw).hexdigest() if lifecycle_raw is not None else "ABSENT",
            "owner_session_id_hash": owner or "UNKNOWN",
            "owner_provenance": provenance,
            "current_session_owner_match": "UNKNOWN",
        }
    except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError):
        return {"status": "INVALID_STATE"}


def _refresh_policy(root: Path, facts: dict[str, object]) -> dict[str, object]:
    """Synchronize an activated project without rerunning general initialization."""
    from . import codex_adapter as adapter, workspace_policy

    if root.is_relative_to(lifecycle._host_home_path().resolve()):
        raise ValueError("workspace policy cannot modify the Host installation")
    for name in (".context", ".context/context.lock", ".context/backups", ".codex", ".codex/thaliris.json"):
        workspace_policy.require_direct(root / name)
    with task_authority._lock(root):
        task = _task_preflight(root)
        if task["status"] != "NO_TASK":
            return {"ok": False, "status": task["status"], "recovery": task, "init_invoked": False,
                    "session_restart_required": False}
        if adapter._project_activation_marker_present(root) != "YES" or (
            facts.get("controller_bridge_sha256") != adapter._controller_bridge()["controller_bridge_sha256"]
        ):
            raise ValueError("project activation or pinned instruction changed during bootstrap")

        for name in ("AGENTS.override.md", "AGENTS.md", *adapter._fallback_instruction_names()):
            workspace_policy.require_direct(root / name)
        entry = adapter._effective_root_instruction_path(root)
        original = entry.read_bytes() if entry.is_file() else None
        current = (original or b"").decode("utf-8")
        state = adapter._managed_agents_state(current)
        span = adapter._managed_span(current, entry.name)
        if span is None:
            matches = facts.get("managed_instruction_state") == "MISSING"
        else:
            owned = adapter._normalize_line_endings(current[span[0]:span[1]])
            matches = (state.upper() == facts.get("managed_instruction_state")
                       and hashlib.sha256(owned.encode()).hexdigest() == facts.get("managed_instruction_sha256"))
        if not matches:
            raise ValueError("project instruction changed during bootstrap")
        writes: dict[str, bytes] = {}
        manual: list[str] = []
        originals = adapter._plan_policy_documents(root, writes, manual)
        if state in {"legacy", "absent"}:
            writes[entry.name] = adapter._managed_agents(current).encode()
            originals[entry.name] = original
        refresh: dict[str, object] = {"updated": sorted(writes)}
        if facts.get("project_local_profile_files_present") == "YES":
            refresh["potential_profile_shadow"] = ".codex/agents"
        if manual or state != "current":
            refresh["guidance"] = ("Use current installed Controller guidance for Thaliris procedures, "
                                   "including when a previously loaded managed span is stale. "
                                   "Preserve project customizations. Host reload is unverified.")
        if writes:
            refresh["backup"] = workspace_policy.apply(root, originals, writes)
            if (entry != adapter._effective_root_instruction_path(root)
                    or entry.read_bytes() != writes.get(entry.name, original)
                    or adapter._project_activation_marker_present(root) != "YES"):
                raise ValueError(f"project definition changed during policy refresh; backup={refresh['backup']}")
        result = {"init_invoked": False, "session_restart_required": False,
                  "workspace_policy": refresh, "preserved_manual_followup": manual}
        if state == "user":
            return {**result, "ok": False, "status": "MANUAL_ACTION_REQUIRED",
                    "manual_action_required": [entry.name], "project_definition_present": "NO",
                    **_definition_recovery_fields(facts)}
        return {**_bridge_fields(facts), **result, "ok": True, "status": "READY",
                "project_definition_present": "YES"}


def _bootstrap(workspace: Path, hook_attestation: str | None = None) -> dict[str, object]:
    """Perform one bootstrap-check and, only when absent, one init attempt."""
    executable = _trusted_executable()
    if executable is None:
        manifest = lifecycle._host_home_path() / runtime_identity.MANIFEST_NAME
        diagnosis = (runtime_identity.diagnose_manifest(manifest.read_bytes())
                     if manifest.is_file() and not manifest.is_symlink() else
                     {"status": "UNKNOWN", "error": "canonical installed manifest is unavailable", "execution_assurance": "UNKNOWN"})
        return {
            "ok": False,
            "status": "BOOTSTRAP_UNAVAILABLE",
            "manual_action_required": ["canonical_executable_unavailable"],
            "session_restart_required": False,
            "runtime_drift": diagnosis,
            "ordinary_workspace_work_allowed": True,
        }

    task = _task_preflight(workspace)
    if task["status"] == "ACTIVE":
        anchor = task_authority.check(workspace)
        if anchor is not None:
            return {"ok": True, "status": "CURRENT_CONTINUATION", "recovery": task,
                    "task_authority": {"provenance": anchor["provenance"], "execution_mode": anchor["contract"]["execution_mode"]},
                    "init_invoked": False, "session_restart_required": False}
        session_hash = lifecycle.consume_bootstrap_observation(workspace, str(task["task_id"]), hook_attestation)
        owner = task["owner_session_id_hash"]
        if session_hash is not None and owner != "UNKNOWN":
            current = session_hash == owner
            task["current_session_owner_match"] = "YES" if current else "NO"
            status = "CURRENT_CONTINUATION" if current else "FOREIGN_RECOVERY_DECISION"
        else:
            status = "UNKNOWN"
        return {"ok": False, "status": status, "recovery": task, "init_invoked": False, "session_restart_required": False}
    if task["status"] == "INVALID_STATE":
        return {"ok": False, "status": "INVALID_STATE", "init_invoked": False, "session_restart_required": False}

    facts = _invoke(executable, workspace, "bootstrap-check")
    if facts.get("ok") is not True:
        return {
            "ok": False,
            "status": "BOOTSTRAP_UNAVAILABLE",
            "probe": facts,
            "session_restart_required": _restart_required(facts),
        }
    if facts.get("session_restart_required") is True:
        return {
            "ok": False,
            "status": "EXECUTABLE_PROTOCOL_SKEW",
            "init_invoked": False,
            "error": "trusted executable emitted an obsolete restart signal",
            "session_restart_required": False,
        }
    probe_definition = facts.get("project_definition_present")
    probe_manual = facts.get("manual_action_required") or []
    if not isinstance(probe_manual, list):
        return {
            "ok": False,
            "status": "BOOTSTRAP_UNAVAILABLE",
            "probe": facts,
            "session_restart_required": _restart_required(facts),
        }
    if probe_manual:
        return {
            "ok": False,
            "status": "MANUAL_ACTION_REQUIRED",
            "init_invoked": False,
            "manual_action_required": probe_manual,
            "project_definition_present": probe_definition,
            "session_restart_required": _restart_required(facts),
            **_definition_recovery_fields(facts),
        }
    if facts.get("project_activation_marker_present") == "YES" and probe_definition in ("YES", "NO"):
        try:
            return _refresh_policy(workspace, facts)
        except (OSError, ValueError, RuntimeError) as exc:
            return {"ok": False, "status": "BOOTSTRAP_UNAVAILABLE", "error": str(exc),
                    "init_invoked": False, "session_restart_required": False}
    if probe_definition == "YES":
        return {
            "ok": True,
            "status": "READY",
            "project_definition_present": "YES",
            "init_invoked": False,
            "session_restart_required": _restart_required(facts),
            **_bridge_fields(facts),
        }
    if probe_definition != "NO":
        return {
            "ok": False,
            "status": "BOOTSTRAP_UNAVAILABLE",
            "probe": facts,
            "session_restart_required": _restart_required(facts),
        }

    task = _task_preflight(workspace)
    if task["status"] != "NO_TASK":
        return {"ok": False, "status": task["status"], "recovery": task if task["status"] == "ACTIVE" else None, "init_invoked": False, "session_restart_required": False}

    # Exactly one init attempt.  No durable fence, retry, or task-start is
    # performed by this boundary.
    initialized = _invoke(executable, workspace, "init")
    if initialized.get("ok") is not True:
        return {
            "ok": False,
            "status": "BOOTSTRAP_UNAVAILABLE",
            "init_invoked": True,
            "init": initialized,
            "session_restart_required": _restart_required(initialized),
        }
    if initialized.get("session_restart_required") is True:
        return {
            "ok": False,
            "status": "EXECUTABLE_PROTOCOL_SKEW",
            "init_invoked": True,
            "error": "trusted executable emitted an obsolete restart signal",
            "session_restart_required": False,
        }
    manual = initialized.get("manual_action_required") or []
    if not isinstance(manual, list):
        manual = [manual]
    if initialized.get("project_definition_present") != "YES" or manual:
        restart_required = _restart_required(initialized)
        return {
            "ok": False,
            "status": "MANUAL_ACTION_REQUIRED",
            "init_invoked": True,
            "manual_action_required": manual,
            "project_definition_present": initialized.get(
                "project_definition_present", "UNKNOWN"
            ),
            "session_restart_required": restart_required,
            **_definition_recovery_fields(initialized),
            **_bridge_fields(initialized),
        }
    if initialized.get("role_catalog_changed") is True:
        return {
            "ok": False,
            "status": "NEW_ROLE_CATALOG_IDENTITY_NOT_ACTIVE",
            "init_invoked": True,
            "new_role_profile_files": initialized.get("new_role_profile_files", []),
            "session_restart_required": False,
            **_bridge_fields(initialized),
        }
    return {
        "ok": True,
        "status": "READY",
        "init_invoked": True,
        "session_restart_required": False,
        **_bridge_fields(initialized),
    }


def _controller_guidance_runner() -> str:
    from . import controller_instructions
    runner = controller_instructions.runner_command(lifecycle._host_home_path() / lifecycle.HOST_RUN_SCRIPT_NAME)
    return runner


def controller_guidance_fields(acknowledged_sha256: str | None = None) -> dict[str, object]:
    """Deliver verified guidance, a bounded fallback or exact-digest deduplication metadata."""
    from . import controller_instructions
    return controller_instructions.guidance_delivery_fields(
        _controller_guidance_runner(), acknowledged_sha256
    )


def controller_guidance() -> str:
    """Return the complete normal guidance with truncation-detection markers."""
    from . import controller_instructions
    return controller_instructions.delivered_resident(_controller_guidance_runner())


def target_project(workspace: Path, launch_dir: Path | None = None) -> dict[str, str] | None:
    """Point outside callers to the selected entry without injecting project text."""
    from . import codex_adapter
    try:
        cwd = launch_dir if launch_dir is not None else Path.cwd()
        if not cwd.is_absolute() or cwd.resolve().is_relative_to(workspace):
            return None
        entry = codex_adapter._effective_root_instruction_path(workspace)
        if entry.is_file():
            return {
                "entry": str(entry),
                "guidance": "Read this entry and applicable AGENTS.md along the edit path. "
                            "Consult local scope and design docs as needed.",
            }
    except (OSError, ValueError, RuntimeError):
        pass  # A navigation hint cannot change admission.
    return None


def bootstrap(
    root: Path,
    hook_attestation: str | None = None,
    *,
    controller_guidance_sha256: str | None = None,
) -> dict[str, object]:
    from . import foreign_session, host_transition
    if foreign_session.marker() is not None:
        # An agent-started session is UNKNOWN: no init, no Controller guidance.
        return foreign_session.bootstrap_note()
    guidance = controller_guidance_fields(controller_guidance_sha256)
    if host_transition.pending(lifecycle._host_home_path()):
        return {"ok": False, "status": "HOST_TRANSITION_PENDING", "init_invoked": False,
                "session_restart_required": False, "ordinary_workspace_work_allowed": True,
                "controller_actor_assurance": "UNKNOWN",
                "recovery_action": "Replay the original standalone maintenance contract",
                **guidance}
    workspace = _repo_root(root)
    result = _bootstrap(workspace, hook_attestation)
    if result.get("status") != "BOOTSTRAP_UNAVAILABLE":
        # Read-only and non-blocking: SessionStart already attempted the
        # automatic refresh; report only a catalog that is still stale.
        from . import catalog_refresh
        catalog_state = catalog_refresh.state(lifecycle._host_home_path())
        if catalog_state.get("status") == catalog_refresh.STALE:
            result["model_catalog"] = catalog_state
    result.update(guidance)
    # Keep target navigation independent of the reusable guidance digest.
    if result.get("ok") and (target := target_project(workspace)):
        result["target_project"] = target
    identity_summary = project_identity.summary(workspace)
    if identity_summary is not None:
        result[project_identity.SUMMARY_FIELD] = identity_summary
        result["project_identity_procedure"] = f"{_controller_guidance_runner()} controller-instructions --section identity"
    assurance = lifecycle._controller_actor_assurance({})
    result.update(controller_actor_assurance=assurance, ordinary_workspace_work_allowed=True)
    if assurance != "CONTROLLER":
        result["managed_control_authority"] = "PERSISTENT_TASK_INTENT" if result.get("task_authority") else "EXPLICIT_CONTROLLER_ASSERTION_REQUIRED"
        if result.get("status") == "CURRENT_CONTINUATION" and not result.get("task_authority"):
            result["status"] = "UNKNOWN"
            result["session_owner_hash_match"] = "YES"
    return result


def main(argv: list[str] | None = None) -> int:
    """CLI helper retained for direct module use; canonical dispatch is cli.py."""
    import argparse

    class _Parser(argparse.ArgumentParser):
        # Keep direct entrypoint failures machine-readable like the canonical
        # dispatcher, including parse failures before args exists.
        def error(self, message: str) -> None:
            raise ValueError(message)

    parser = _Parser(description="Thaliris one-shot Codex bootstrap")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--controller-guidance-sha256")
    try:
        args = parser.parse_args(argv)
        result = (bootstrap(args.root) if args.controller_guidance_sha256 is None else
                  bootstrap(args.root, controller_guidance_sha256=args.controller_guidance_sha256))
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        result = {
            "ok": False,
            "status": "BOOTSTRAP_UNAVAILABLE",
            "error": str(exc),
            "session_restart_required": False,
            **controller_guidance_fields(
                getattr(locals().get("args"), "controller_guidance_sha256", None)
            ),
        }
    print(json.dumps(ordered_response(result), ensure_ascii=False, separators=(",", ":")))
    return 0 if result.get("ok") else 3


if __name__ == "__main__":
    raise SystemExit(main())
