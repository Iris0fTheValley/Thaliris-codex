"""Codex adapter for explicit handoff delivery and native lifecycle hooks."""
from __future__ import annotations

import json
import hashlib
import base64
import copy
from contextlib import contextmanager
from functools import lru_cache
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
import tomllib

from thaliris import core, errors

from . import codex_app_server, lifecycle, roles, runtime_identity, host_preflight, task_authority, native_wait_capability
from . import profile_history
from .policy_history import HISTORY
from .lifecycle import (
    MANAGED_HOOKS_DESCRIPTION,
    MANAGED_HOOK_ABI,
    HOST_HOOK_SCRIPT_NAME,
    HOST_RUN_SCRIPT_NAME,
    PROJECT_ACTIVATION_MARKER,
    handle_hook,
    host_hook_script_bytes,
    host_run_script_bytes,
    merge_host_hooks,
    remove_hooks,
    remove_host_hooks,
)

# This adapter-owned vocabulary is a CLI ingress contract. Core receives an
# opaque actor marker after this boundary has authorized the operation.
# This is the complete public CLI ingress vocabulary. Native identifiers are
# translated only at the native adapter boundary and never accepted as roles.
ROLE_CHOICES = roles.role_choices()
_PROJECT_ACTIVATION_BYTES = b'{"format":"thaliris-project-activation-v1"}\n'

def role_choices() -> tuple[str, ...]:
    return roles.role_choices()


def _role_choices() -> tuple[str, ...]:
    return role_choices()


def _native_codex_role_map() -> dict[str, str]:
    return roles.native_codex_role_map()


def _role_model_defaults() -> dict[str, tuple[str | None, str | None]]:
    return {
        role: (binding.model, binding.reasoning_effort)
        for role in roles.role_choices()
        for binding in (roles.get_codex_binding(role),)
        if binding is not None
    }


def _agent_profiles() -> dict[str, tuple[str | None, str | None, str]]:
    return roles.agent_profiles()


# Compatibility aliases retained for existing callers. Runtime paths below
# use the registry accessors so adding a role does not require another set.
_NATIVE_CODEX_ROLE_MAP = _native_codex_role_map()
_ROLE_MODEL_DEFAULTS = _role_model_defaults()
_AGENT_PROFILES = _agent_profiles()
_NATIVE_PROFILE_NAMES = roles.native_profile_names()


def _toml_multiline_basic_string(value: str) -> str:
    """Serialize an exact, readable TOML multiline basic string."""
    escaped: list[str] = []
    for index, char in enumerate(value):
        if char == "\\":
            escaped.append("\\\\")
        elif char == '"':
            escaped.append('\\"')
        elif char == "\n":
            # TOML trims a newline adjacent to a multiline delimiter. Escape
            # edge newlines so decoding preserves them exactly.
            escaped.append("\\n" if index in {0, len(value) - 1} else "\n")
        elif char == "\r":
            escaped.append("\\r")
        elif char == "\t":
            escaped.append("\\t")
        elif ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F:
            codepoint = ord(char)
            escaped.append(f"\\u{codepoint:04X}" if codepoint <= 0xFFFF else f"\\U{codepoint:08X}")
        else:
            escaped.append(char)
    return '"""' + "".join(escaped) + '"""'


def _agent_profile(name: str, role: str, model: str | None, effort: str | None) -> bytes:
    # JSON string escaping is compatible with TOML basic strings; native
    # isolation instructions contain quotes that must not terminate the value.
    binding = roles.get_codex_binding(role)
    if binding is None or not binding.generated_profile:
        raise ValueError(f"unknown generated role: {role}")
    spec = roles.profile_spec(role, name, model, effort)
    instructions = spec.instructions
    description = spec.purpose or f"Thaliris {role} execution role"
    if name in (binding.astra_medium_native_profile, binding.exceptional_native_profile):
        description = f"Controller only. Fixed Astra {effort}. {description}"
    return (
        f'name = "{name}"\n'
        f'description = {json.dumps(description, ensure_ascii=False)}\n'
        + (f'model = "{model}"\n' if model is not None else "")
        + (f'model_reasoning_effort = "{effort}"\n' if effort is not None else "")
        + "developer_instructions = " + _toml_multiline_basic_string(instructions) + "\n"
    ).encode("utf-8")


def _render_profile(filename: str, profile: tuple[str | None, str | None, str]) -> bytes:
    model, effort, role = profile
    return _agent_profile(filename.removesuffix(".toml"), role, model, effort)


def receipt_owned_profiles(home: Path) -> dict[str, str]:
    """Profile filename -> SHA-256 the authorized installer recorded writing.

    The install receipt (``thaliris-ownership.json``) is the primary owner
    record: bytes equal to its entry are Thaliris-generated whatever release
    rendered them, so a new release needs no historical hash entry. The
    receipt must bind the installed runtime manifest exactly; an absent,
    unreadable or mismatched receipt yields no ownership (fail closed to the
    legacy tables, then to user-owned).
    """
    from . import host_maintenance
    receipt = home / host_maintenance.RECEIPT_NAME
    manifest = home / runtime_identity.MANIFEST_NAME
    try:
        if any(runtime_identity._is_link(path) for path in (home, receipt, manifest)) or not receipt.is_file():
            return {}
        installed = manifest.read_bytes() if manifest.is_file() else None
        record = host_maintenance.validate_ownership(receipt.read_bytes(), installed, {})
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}
    return {name.removeprefix("agents/"): sha for name, sha in record.get("owned_bytes", {}).items()
            if isinstance(name, str) and name.startswith("agents/") and isinstance(sha, str)}


def _agent_profile_state(value: bytes, name: str, execution_constraint: str | None = None, *,
                         home: Path | None = None, owned: dict[str, str] | None = None) -> str:
    """Classify profile bytes: current render, Thaliris-owned legacy, or user.

    With a Host ``home`` (or its precomputed ``owned`` receipt map), receipt
    ownership is consulted first. A missing or unmatched entry falls back
    to independently witnessed historical bytes for this exact filename.
    """
    profile = roles.agent_profiles(execution_constraint).get(name)
    if profile is None:
        return "user"
    if value == _render_profile(name, profile):
        return "current"
    if owned is None and home is not None:
        owned = receipt_owned_profiles(home)
    digest = hashlib.sha256(value).hexdigest()
    if owned and owned.get(name) == digest:
        return "legacy"
    if digest in profile_history.WITNESSES.get(name, {}):
        return "legacy"
    # A registered extension may supply its own exact base-profile history.
    binding = roles.get_codex_binding(profile[2])
    if binding is not None and binding.profile_filename == name and digest in binding.legacy_profile_hashes:
        return "legacy"
    return "user"


def _host_profile_definition_present(codex_home: Path | None = None) -> str:
    """Report exact generated role definitions in the effective Host directory."""
    home = _codex_home(codex_home)
    agents = home / "agents"
    if home.is_symlink() or agents.is_symlink() or not agents.is_dir():
        return "NO"
    owned = receipt_owned_profiles(home)

    def generated(name: str, constraint: str | None) -> bool:
        raw = (agents / name).read_bytes()
        # Current render, or the exact bytes the authorized installer wrote
        # (receipt): a release that changes rendered text keeps its
        # previously installed definitions recognized.
        return (_agent_profile_state(raw, name, constraint) == "current"
                or owned.get(name) == hashlib.sha256(raw).hexdigest())
    try:
        return "YES" if any(all(
            not (agents / name).is_symlink()
            and (agents / name).is_file()
            and generated(name, constraint)
            for name in roles.agent_profiles(constraint)
        ) for constraint in (None, *roles.EXECUTION_CONSTRAINTS)) else "NO"
    except OSError:
        return "UNKNOWN"


EXECUTION_SEMANTICS_FORMAT = "thaliris-execution-constraint-semantics-v1"


def _execution_configs(root: Path, home: Path) -> list[tuple[Path, dict]]:
    """Parse the user and project Codex configs that can affect a role binding."""
    parsed = []
    for config in (home / "config.toml", root / ".codex" / "config.toml"):
        if not config.exists():
            continue
        runtime_identity._safe_file(config)
        try:
            value = tomllib.loads(config.read_text(encoding="utf-8"))
        except (UnicodeError, tomllib.TOMLDecodeError):
            raise ValueError("EXECUTION_PROFILE_CONFIG_UNREADABLE") from None
        agents_table = value.get("agents", {})
        # An explicitly configured native role can override file discovery.
        if isinstance(agents_table, dict) and any(isinstance(entry, dict) for entry in agents_table.values()):
            raise ValueError("EXECUTION_PROFILE_CONFIG_SHADOW")
        parsed.append((config, value))
    return parsed


def _config_binding(configs: list[tuple[Path, dict]], key: str) -> object:
    """Resolve a top-level model setting as Codex layers user then project config."""
    resolved = None
    for _, value in configs:
        profile = value.get("profile")
        profiles = value.get("profiles")
        if isinstance(profile, str) and isinstance(profiles, dict) and isinstance(profiles.get(profile), dict) \
                and key in profiles[profile]:
            resolved = profiles[profile][key]
        elif key in value:
            resolved = value[key]
    return resolved


def execution_profile_semantics(root: Path, constraint: str) -> dict:
    """Check that the installed configuration satisfies a frozen constraint.

    Computed from the installed bytes on every call; neither the bytes a
    release rendered nor an anchored snapshot is compared. Regenerated
    profiles that keep the policy pass; an edit that leaves it is refused.
    Every ordinary role profile is resolved the way the adapter would route
    it (constrained tasks disable PreToolUse routing and per-spawn overrides,
    so the profile file, then config, is the whole routing path). Actual
    native execution still requires Host rollout evidence.
    """
    policy = roles.execution_constraint_policy(constraint)
    home = _codex_home()
    agents = home / "agents"
    if any(runtime_identity._is_link(path) for path in (home, *home.parents, agents)):
        raise ValueError("EXECUTION_PROFILE_UNSAFE_PATH")
    project_agents = root / ".codex" / "agents"
    if project_agents.exists() and (project_agents.is_symlink() or any(project_agents.glob("*.toml"))):
        raise ValueError("EXECUTION_PROFILE_PROJECT_SHADOW")
    configs = _execution_configs(root, home)
    bindings: dict[str, dict[str, object]] = {}
    constrained_names: dict[str, str] = {}
    for binding in roles.iter_codex_bindings():
        if not binding.generated_profile or binding.profile_filename is None or binding.native_profile is None:
            continue
        target = agents / binding.profile_filename
        try:
            runtime_identity._safe_file(target)
            profile = tomllib.loads(target.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, tomllib.TOMLDecodeError, ValueError):
            raise ValueError("EXECUTION_PROFILE_CONSTRAINT_MISMATCH") from None
        if profile.get("name") != binding.native_profile:
            raise ValueError("EXECUTION_PROFILE_CONSTRAINT_MISMATCH")
        model = profile["model"] if "model" in profile else _config_binding(configs, "model")
        effort = (profile["model_reasoning_effort"] if "model_reasoning_effort" in profile
                  else _config_binding(configs, "model_reasoning_effort"))
        if not policy.allows(model, effort):
            raise ValueError("EXECUTION_PROFILE_CONSTRAINT_MISMATCH")
        bindings[binding.role_id] = {"profile": binding.profile_filename, "native_profile": binding.native_profile,
                                     "model": model, "reasoning_effort": effort}
        constrained_names[binding.native_profile] = binding.profile_filename
    # Another Host profile that claims a constrained native name could shadow
    # the checked file. Unparseable user files cannot define a role and stay
    # untouched; bounded so a large directory cannot stall every check.
    for index, other in enumerate(sorted(agents.glob("*.toml"))):
        if index >= 256:
            raise ValueError("EXECUTION_PROFILE_UNBOUNDED_DIRECTORY")
        if other.name in constrained_names.values():
            continue
        try:
            claimed = tomllib.loads(other.read_text(encoding="utf-8")).get("name")
        except (OSError, UnicodeError, tomllib.TOMLDecodeError):
            continue
        if isinstance(claimed, str) and claimed in constrained_names:
            raise ValueError("EXECUTION_PROFILE_SHADOW")
    return {"format": EXECUTION_SEMANTICS_FORMAT, "constraint": roles.canonical_execution_constraint(constraint),
            "status": "SATISFIED", "home": str(home), "model_family": policy.model_family,
            "efforts": sorted(policy.efforts), "roles": bindings}


def execution_profile_snapshot(root: Path, constraint: str | None) -> dict:
    """Validate the installed binding at task start, without claiming a loaded Host catalog.

    A constrained task is admitted by its policy (``execution_profile_semantics``);
    an unconstrained start on a constrained-looking installation still needs the
    exact default render. The returned digests serve only the task-start
    comparison with what the current Host session observed at its start; the
    task anchor keeps the semantic summary, never these bytes.
    """
    from . import task_authority
    home = _codex_home()
    agents = home / "agents"
    if any(runtime_identity._is_link(path) for path in (home, *home.parents, agents)):
        raise ValueError("EXECUTION_PROFILE_UNSAFE_PATH")
    snapshot: dict = {"home": str(home), "files": {}}
    if constraint is not None:
        snapshot["semantics"] = execution_profile_semantics(root, constraint)
    else:
        project_agents = root / ".codex" / "agents"
        if project_agents.exists() and (project_agents.is_symlink() or any(project_agents.glob("*.toml"))):
            raise ValueError("EXECUTION_PROFILE_PROJECT_SHADOW")
        _execution_configs(root, home)
    for config in (home / "config.toml", root / ".codex" / "config.toml"):
        snapshot["files"][str(config)] = task_authority.digest(config)
    for name, profile in roles.agent_profiles(roles.canonical_execution_constraint(constraint) if constraint else None).items():
        target = agents / name
        runtime_identity._safe_file(target)
        if constraint is None and target.read_bytes() != _render_profile(name, profile):
            raise ValueError("EXECUTION_PROFILE_CONSTRAINT_MISMATCH")
        snapshot["files"][str(target)] = task_authority.digest(target)
    return snapshot


def _installation_profile_names(home: Path, owned: dict[str, str]) -> set[str]:
    """Recognize the pre-relay inventory only for policy detection, never admission."""
    names = set(roles.agent_profiles())
    added = {"thaliris-antigravity.toml", "thaliris-claude-code.toml"}
    if added.isdisjoint(owned) and not any(os.path.lexists(home / "agents" / name) for name in added):
        return names - added
    return names


def _receipt_execution_constraint(home: Path, owned: dict[str, str], names: set[str]) -> tuple[bool, str | None]:
    """(known, constraint) from a valid receipt that owns every installed profile."""
    from . import host_maintenance
    receipt = home / host_maintenance.RECEIPT_NAME
    try:
        if runtime_identity._is_link(receipt) or not receipt.is_file():
            return False, None
        recorded = json.loads(receipt.read_bytes()).get("execution_constraint")
    except (OSError, ValueError, AttributeError):
        return False, None
    if not owned or (recorded is not None and roles.canonical_execution_constraint(recorded) is None):
        return False, None
    constraint = roles.canonical_execution_constraint(recorded) if recorded is not None else None
    agents = home / "agents"
    for name in names:
        try:
            raw = (agents / name).read_bytes()
        except OSError:
            return False, None
        if (_agent_profile_state(raw, name, constraint) != "current"
                and owned.get(name) != hashlib.sha256(raw).hexdigest()):
            return False, None
    return True, constraint


def _installed_execution_constraint() -> str | None:
    home = _codex_home()
    owned = receipt_owned_profiles(home)
    names = _installation_profile_names(home, owned)
    known, constraint = _receipt_execution_constraint(home, owned, names)
    if known:
        return constraint
    agents = home / "agents"
    profiles = roles.agent_profiles("luna-only")
    defaults = roles.agent_profiles()
    # Historical fixed defaults can share exact Luna bytes with a constrained
    # installation. Model names alone cannot prove that installation's policy.
    # Use filename-bound immutable default witnesses to avoid inventing a
    # partial frozen constraint after ordinary profiles begin inheriting.
    observed_luna_profiles = 0
    complete_luna_install = True
    for name in names:
        try:
            raw = (agents / name).read_bytes()
            prior_default, prior_luna = profile_history.installation_modes(name, hashlib.sha256(raw).hexdigest())
            known_luna = raw == _render_profile(name, profiles[name]) or prior_luna
            proven_default = raw == _render_profile(name, defaults[name]) or prior_default
        except OSError:
            known_luna = False
            proven_default = False
        observed_luna_profiles += known_luna and not proven_default
        complete_luna_install = complete_luna_install and known_luna
    if complete_luna_install:
        return "luna-only"
    if observed_luna_profiles:
        # Do not treat a partially reverted constrained installation as an
        # unconstrained legacy Host.  Every role must agree on one mapping.
        raise ValueError("EXECUTION_PROFILE_CONSTRAINT_MISMATCH")
    return None


def _project_local_profile_files_present(root: Path) -> str:
    """Report only whether known Thaliris profile filenames exist in this project."""
    agents = root / ".codex" / "agents"
    if agents.is_symlink() or not agents.is_dir():
        return "NO"
    return "YES" if any(
        not (agents / name).is_symlink() and (agents / name).is_file()
        for name in _agent_profiles()
    ) else "NO"


def _project_activation_marker_present(root: Path) -> str:
    marker = core._safe(root, PROJECT_ACTIVATION_MARKER.replace("\\", "/"))
    if marker.is_symlink() or not marker.is_file():
        return "NO"
    try:
        return "YES" if marker.read_bytes() == _PROJECT_ACTIVATION_BYTES else "NO"
    except OSError:
        return "UNKNOWN"


def role_profile_inventory(root: Path) -> dict[str, str]:
    """Report generated profile states keyed by registry-owned filenames."""
    root = core._repo_root(root)
    agents = root / ".codex" / "agents"
    if agents.is_symlink() or not agents.is_dir():
        return {name: "missing" for name in _agent_profiles()}
    return {
        name: (
            _agent_profile_state((agents / name).read_bytes(), name)
            if (agents / name).is_file() and not (agents / name).is_symlink()
            else "missing"
        )
        for name in _agent_profiles()
    }


def _activation_fields(
    root: Path,
    profile_native_active: str = "UNKNOWN",
    project_layer_activation: str = "UNKNOWN",
    compatible_profile_observed: str = "UNKNOWN",
    host_hook_runtime_observed: str = "UNKNOWN",
) -> dict[str, str]:
    return {
        "host_profile_definition_present": _host_profile_definition_present(),
        "project_local_profile_files_present": _project_local_profile_files_present(root),
        "project_activation_marker_present": _project_activation_marker_present(root),
        "profile_native_active": profile_native_active,
        "host_role_catalog_status": lifecycle.HOST_ROLE_CATALOG_UNKNOWN,
        "project_layer_activation": project_layer_activation,
        "compatible_profile_observed": compatible_profile_observed,
        "host_hook_runtime_observed": host_hook_runtime_observed,
    }


def _project_definition_facts(root: Path, codex_home: Path | None = None) -> dict[str, str]:
    """Return explicit adapter-owned facts used by the startup contract."""
    root = core._repo_root(root)
    instruction = _effective_root_instruction_path(root)
    instruction_present = "NO"
    instruction_state = "MISSING"
    instruction_sha256 = "UNKNOWN"
    if instruction.is_file():
        try:
            current = _read_text(instruction)
            span = _managed_span(current, instruction.name)
            if span is not None:
                owned = _normalize_line_endings(current[span[0]:span[1]])
                instruction_sha256 = hashlib.sha256(owned.encode("utf-8")).hexdigest()
                instruction_state = _managed_agents_state(current).upper()
                start, end = span
                # Only the adapter-owned span participates in definition
                # validity. User-owned text may use different line endings;
                # normalize the owned block before comparing it to the
                # canonical LF-rendered definition.
                expected = _normalize_line_endings(render_managed()).removesuffix("\n")
                instruction_present = "YES" if _normalize_line_endings(current[start:end]) == expected else "NO"
                if instruction_present == "YES":
                    instruction_state = "CURRENT"
        except (OSError, UnicodeError, ValueError):
            instruction_present = "NO"
            instruction_state = "UNKNOWN"
    activation = _project_activation_marker_present(root)
    host_hooks = lifecycle.host_hooks_health(_codex_home(codex_home))
    # Host integration is installed once in CODEX_HOME before a session.
    # Project init adds only the marker that lets its stable trampoline enter
    # the current executable on subsequent tool events in that same session.
    initialized = "YES" if instruction_present == "YES" and activation == "YES" else "NO"
    return {
        "project_definition_present": initialized,
        "instruction_definition_present": instruction_present,
        "managed_instruction_state": instruction_state,
        "managed_instruction_sha256": instruction_sha256,
        "expected_managed_instruction_sha256": hashlib.sha256(
            _normalize_line_endings(render_managed()).removesuffix("\n").encode("utf-8")
        ).hexdigest(),
        "managed_instruction_recovery_action": (
            f"thaliris init --accept-managed-instruction-sha256 {instruction_sha256}"
            if instruction_state == "USER"
            else "thaliris init" if instruction_state == "LEGACY" else "NONE"
        ),
        "project_activation_marker_present": activation,
        "project_local_profile_files_present": _project_local_profile_files_present(root),
        "host_profile_definition_present": _host_profile_definition_present(codex_home),
        "host_role_catalog_status": lifecycle.HOST_ROLE_CATALOG_UNKNOWN,
        "host_hook_registration_present": host_hooks["hooks_configured"],
        "legacy_project_hook_registration_present": lifecycle.legacy_project_hook_registration_present(root),
    }


def semantic_role(runtime_role: str) -> str:
    if runtime_role in _role_choices():
        return runtime_role
    raise ValueError(f"unknown Thaliris role: {runtime_role}")


def controller_actor(runtime_role: str) -> str:
    """Authorize a Controller-only adapter operation and return its marker."""
    actor = semantic_role(runtime_role)
    if actor != "controller":
        raise ValueError("only Controller may perform this operation")
    return actor


@lru_cache(maxsize=8)
def _host_wait_mode_cached(runner: str) -> dict[str, object]:
    """Observe CLI provenance only; a version cannot certify native waiting."""
    try:
        completed = subprocess.run([runner, "--version"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return {"version": "UNKNOWN", "reason": "Codex executable is unavailable"}
    match = re.fullmatch(
        r"(?:codex(?:-cli)?\s+)?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)",
        ((completed.stdout or "") + (completed.stderr or "")).strip(),
        flags=re.IGNORECASE,
    )
    if completed.returncode != 0 or match is None:
        return {"version": "UNKNOWN", "reason": "Codex version could not be determined"}
    version = match.group(1)
    return {"version": version}


def host_wait_mode(executable: str | None = None, *, wait_schema: object = None,
                   runtime_observations: object = None) -> dict[str, object]:
    from .config_capability import resolve_executable
    provenance = _host_wait_mode_cached(executable or resolve_executable() or "codex")
    return {**provenance, **native_wait_capability.classify(wait_schema, runtime_observations)}


def host_hook_shape(codex_home: Path | None = None, *, observed_tool_names: object = (),
                    runtime_gaps: object = ()) -> dict[str, object]:
    """Diagnose Host hook shape and cached config capability; never a refusal.

    Compatibility is capability and hook-shape based. A version string is
    neither consulted nor reported as support evidence here.
    """
    from . import config_capability, hook_shape
    try:
        report: dict[str, object] = hook_shape.host_report(
            codex_home=codex_home, observed_tool_names=observed_tool_names or ())
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        report = {"status": "UNKNOWN", "schema_status": "UNKNOWN", "matcher_status": "UNKNOWN",
                  "reason": "hook shape check failed: " + type(exc).__name__,
                  "runtime_refusal": "NEVER"}
    report["runtime_payload_gaps"] = list(runtime_gaps or ())[:16]
    try:
        report["config_capability"] = config_capability.cached_capabilities(hook_report=report)
    except (OSError, ValueError, TypeError):
        report["config_capability"] = "UNKNOWN"
    return report


def host_explicit_blocking_wait(executable: str | None = None, *, wait_schema: object = None,
                                runtime_observations: object = None) -> dict[str, object]:
    """Report selected schema support separately from unproven runtime facts."""
    host = (host_wait_mode(executable) if wait_schema is None and runtime_observations is None
            else host_wait_mode(executable, wait_schema=wait_schema, runtime_observations=runtime_observations))
    if host.get("status") != "PASS":
        return {"status": "UNKNOWN", "host": host}
    if host.get("explicit_timeout_supported") is not True:
        return {"status": "UNSUPPORTED", "host": host}
    return {
        "status": "PASS",
        "version": host["version"],
        "min_wait_timeout_ms": host["min"],
        "default_wait_timeout_ms": host["default"],
        "schema_max_wait_timeout_ms": host["max"],
        "release_hard_max_wait_timeout_ms": "UNAVAILABLE",
        "effective_max_wait_timeout_ms": "UNAVAILABLE",
        "explicit_timeout_supported": True,
        "runtime": host.get("runtime", {}),
    }


def native_child_completion_reenters_root(executable: str | None = None, *,
                                        runtime_observations: object = None) -> str:
    """Return only PASS, UNSUPPORTED, or UNKNOWN for native re-entry."""
    capability = (host_wait_mode(executable) if runtime_observations is None
                  else host_wait_mode(executable, runtime_observations=runtime_observations))
    result = capability.get("native_completion_reenters_root")
    return result if result in {"PASS", "UNSUPPORTED", "UNKNOWN"} else "UNKNOWN"


def selected_continuation_mode(root: Path, executable: str | None = None, *,
                               wait_schema: object = None, runtime_observations: object = None) -> str:
    continuation = (native_child_completion_reenters_root(executable) if runtime_observations is None
                    else native_child_completion_reenters_root(executable, runtime_observations=runtime_observations))
    if continuation == "PASS":
        return "EVENT_DRIVEN"
    blocking = (host_explicit_blocking_wait(executable) if wait_schema is None and runtime_observations is None
                else host_explicit_blocking_wait(executable, wait_schema=wait_schema,
                                                runtime_observations=runtime_observations))
    if blocking.get("status") == "PASS":
        return "BLOCKING_WAIT"
    # Unknown optimizations cannot revoke task intent or native dispatch.
    # The caller uses the native tool's documented ordinary staged wait and
    # observes actual wake reasons; this claims no long-wait or reentry bound.
    return "STAGED_WAIT"


def _read_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _normalize_line_endings(value: str) -> str:
    """Normalize all newline spellings for owned-block comparisons."""
    return value.replace("\r\n", "\n").replace("\r", "\n")

MANAGED_START = "<!-- thaliris:begin -->"
MANAGED_END = "<!-- thaliris:end -->"
GLOBAL_MANAGED_START = b"<!-- thaliris:global:begin -->"
GLOBAL_MANAGED_END = b"<!-- thaliris:global:end -->"
AUDIT_IGNORE_START = "# thaliris-codex:begin"
AUDIT_IGNORE_END = "# thaliris-codex:end"
AUDIT_IGNORE_RULE = ".context/audit/"


def _native_role_labels() -> list[str]:
    """Return display labels from the canonical role query boundary."""
    labels: list[str] = []
    for role in roles.role_choices():
        spec = roles.get_role(role)
        binding = roles.get_codex_binding(role)
        if spec is not None and binding is not None and binding.native_profile is not None:
            labels.append(spec.id.replace("-", " ").title())
    return labels


def _native_role_names_text(*, final_conjunction: str = "and", with_article: bool = False) -> str:
    # Compatibility prose: Fresh Investigator, Curator, Reasoning Specialist, Implementer, Verifier, and Reviewer sessions use values from this query boundary.
    labels = _native_role_labels()
    if not labels:
        return "no named roles"
    if len(labels) == 1:
        text = labels[0]
    elif len(labels) == 2:
        text = f"{labels[0]} {final_conjunction} {labels[1]}"
    else:
        text = ", ".join(labels[:-1]) + f", {final_conjunction} " + labels[-1]
    if with_article:
        article = "an" if labels[0][0].lower() in "aeiou" else "a"
        return f"{article} {text}"
    return text


def _controller_model() -> str:
    binding = roles.get_codex_binding("controller")
    return binding.model if binding is not None and binding.model is not None else "(host/task)"


def _native_profile_facts() -> str:
    """Render native model/reasoning facts without a second role list."""
    entries: list[tuple[str, str, str]] = []
    for role in roles.role_choices():
        spec = roles.get_role(role)
        binding = roles.get_codex_binding(role)
        if spec is None or binding is None or binding.native_profile is None:
            continue
        entries.append((spec.id.replace("-", " ").title(), binding.model or "(host/task)", binding.reasoning_effort or "(host/task)"))
    rendered = [f"{label} (`{model}`, `{effort}`)" for label, model, effort in entries]
    if not rendered:
        return "The native child profiles are not configured."
    if len(rendered) == 1:
        return f"The native child profiles are {rendered[0]}."
    if len(rendered) == 2:
        return f"The native child profiles are {rendered[0]} and {rendered[1]}."
    return f"The native child profiles are {', '.join(rendered[:-1])}, and {rendered[-1]}."


def render_managed() -> str:
    """Render the shared project entry between its ownership markers."""
    return _render_managed()


def _controller_bridge() -> dict[str, str]:
    """Give Controller the exact managed text to acknowledge in this session.

    A CLI result cannot promote text to Host developer instruction authority.
    The digest is an explicit Controller receipt bound to a one-shot hook
    attestation; Host instruction activation remains unproved.
    """
    content = render_managed()
    return {
        "controller_bridge_content": content,
        "controller_bridge_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "host_instruction_activation": "UNKNOWN",
    }

def _render_managed() -> str:
    return f"""{MANAGED_START}
## Thaliris shared boundaries

The owning Controller follows bootstrap guidance and owns the goal, routing and
acceptance. Authority comes from persistent Controller-asserted human intent.
Children cannot change authority, frozen constraints or Controller/security state.
Preserve isolation, readonly limits and unknown user bytes in every mode.
Live Host maintenance needs separate human approval. Disk edits prove no activation.

Children use their native role and immediate parent's selected handoff in fresh
context. Own local methods, repair and verification. Return evidence and unknowns
that could change the decision. Native completion alone cannot establish acceptance.

For details use the installed pinned runner's `controller-instructions --section <name>`
and [role docs](docs/thaliris-role-packs.md).
{MANAGED_END}
"""


MANAGED = _render_managed()

def render_role_packs() -> str:
    """Render the role-pack document with current registry facts."""
    return _render_role_packs()


def _render_role_packs() -> str:
    role_sections = "\n\n".join(f"## {label}\n\n{roles.get_role(role).instructions}" for role, label in zip((r for r in roles.role_choices() if r != "controller"), _native_role_labels()))
    return f"""<!-- thaliris-role-packs:v5 -->
# Thaliris Role Profiles

Generated from `thaliris_codex.roles`; edit canonical role instructions and render
this document and native TOMLs through the adapter. These prompts supply role-owned
responsibility, working style, delegation, endpoint and output. Project routing
selects roles; resident Controller instructions own normal orchestration, with exceptional
recovery/Host maintenance retrieved on demand. Full mechanical
design belongs to [Codex protocol](../adapter/codex/README.md), not repeated prompts.

Role meaning is separate from model/profile bindings. The Controller selects the
role, model and context under the task's authorization; model defaults and routing
appear in the [routing table](thaliris-controller.md#routing-selected-context-evidence-and-acceptance). The adapter applies
mechanical bindings and preserves readonly and task constraints. Source rendering
does not prove that a running Host loaded these profiles. Host-specific routing,
version observations and compatibility details live in the Codex protocol reference.

{role_sections}

## Detailed role procedures

{roles.demand_role_procedures()}
"""


ROLE_PACKS = _render_role_packs()
ROLE_REGISTRY_DOC = roles.render_registry_document().decode("utf-8")


def _role_registry_document() -> bytes:
    return roles.render_registry_document()


def _role_registry_state(value: bytes) -> str:
    if value == _role_registry_document():
        return "current"
    # Historical generated bytes are recognized by exact independent evidence.
    # This lets registry additions regenerate the mechanical document while
    # still treating arbitrary edits as user-owned.
    return "legacy" if hashlib.sha256(value).hexdigest() in HISTORY["registry"] else "user"


def _codex_config() -> dict[str, object]:
    base = Path(os.environ["CODEX_HOME"]) if os.environ.get("CODEX_HOME") else Path.home() / ".codex"
    path = base / "config.toml"
    if not path.is_file():
        return {}
    try:
        value = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _fallback_instruction_names(codex_config: dict[str, object] | None = None) -> tuple[str, ...]:
    value = (codex_config or _codex_config()).get("project_doc_fallback_filenames")
    if not isinstance(value, list):
        return ()
    names: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item or Path(item).name != item or item in names:
            continue
        names.append(item)
    return tuple(names)


def _root_instruction_candidates(root: Path, codex_config: dict[str, object] | None = None) -> tuple[Path, ...]:
    names = ("AGENTS.override.md", "AGENTS.md", *_fallback_instruction_names(codex_config))
    return tuple(core._safe(root, name) for name in names)


def _effective_root_instruction_path(root: Path, codex_config: dict[str, object] | None = None) -> Path:
    """Match Codex root discovery: first non-empty candidate wins.

    The adapter intentionally manages only the repository-root layer, not the
    full root-to-cwd instruction hierarchy.
    """
    candidates = _root_instruction_candidates(root, codex_config)
    for path in candidates:
        if path.is_file() and _read_text(path).strip():
            return path
    return core._safe(root, "AGENTS.md")


def _strip_managed_agents(current: str) -> str:
    span = _managed_span(current, "AGENTS.md")
    if span is None:
        return current
    start, end = span
    suffix = current[end:]
    if suffix.startswith("\r\n"):
        suffix = suffix[2:]
    elif suffix.startswith("\n"):
        suffix = suffix[1:]
    return current[:start] + suffix


def _managed_span(current: str, label: str) -> tuple[int, int] | None:
    counts = current.count(MANAGED_START), current.count(MANAGED_END)
    if counts == (0, 0):
        return None
    if counts == (1, 1):
        start, end_start = current.index(MANAGED_START), current.index(MANAGED_END)
        end = end_start + len(MANAGED_END)
    else:
        raise ValueError(f"{label} has duplicate or damaged managed markers")
    if start >= end_start:
        raise ValueError(f"{label} has duplicate or damaged managed markers")
    return start, end


def _managed_agents(current: str, accept_managed_instruction_sha256: str | None = None) -> str:
    span = _managed_span(current, "AGENTS.md")
    if span is not None:
        start, end = span
        expected = _normalize_line_endings(render_managed()).removesuffix("\n")
        if _normalize_line_endings(current[start:end]) == expected:
            # Preserve the complete document when only user-owned content
            # differs (including its line-ending convention).
            return current
        if _managed_agents_state(current) == "user":
            actual = hashlib.sha256(_normalize_line_endings(current[start:end]).encode("utf-8")).hexdigest()
            if accept_managed_instruction_sha256 != actual:
                return current
    newline = "\r\n" if "\r\n" in current else "\n"
    block = render_managed().replace("\n", newline)
    if span is None:
        return block + current
    start, end = span
    # Preserve even adjacent text, BOM, mixed outer newlines and missing EOF newline.
    return current[:start] + block.removesuffix(newline) + current[end:]


def _managed_agents_state(current: str) -> str:
    span = _managed_span(current, "AGENTS.md")
    if span is None:
        return "absent"
    owned = current[span[0]:span[1]]
    if _normalize_line_endings(owned) == _normalize_line_endings(render_managed()).removesuffix("\n"):
        return "current"
    return "legacy" if hashlib.sha256(owned.encode("utf-8")).hexdigest() in HISTORY["agents"] else "user"


def _role_pack_state(value: bytes) -> str:
    if value == render_role_packs().encode("utf-8"):
        return "current"
    return "legacy" if hashlib.sha256(value).hexdigest() in HISTORY["packs"] else "user"


def _audit_ignore(current: str, *, remove: bool = False) -> str:
    counts = tuple(current.count(marker) for marker in (AUDIT_IGNORE_START, AUDIT_IGNORE_END))
    if counts not in {(0, 0), (1, 1)}:
        raise ValueError(".gitignore has duplicate or damaged Codex managed markers")
    if counts == (0, 0):
        if remove:
            return current
        newline = "\r\n" if "\r\n" in current else "\n"
        block = newline.join((AUDIT_IGNORE_START, AUDIT_IGNORE_RULE, AUDIT_IGNORE_END)) + newline
        return current + ("" if not current or current.endswith(("\n", "\r")) else newline) + block
    start, end_start = current.index(AUDIT_IGNORE_START), current.index(AUDIT_IGNORE_END)
    if start >= end_start:
        raise ValueError(".gitignore has duplicate or damaged Codex managed markers")
    if not remove:
        return current
    end = end_start + len(AUDIT_IGNORE_END)
    suffix = current[end:]
    if suffix.startswith("\r\n"):
        suffix = suffix[2:]
    elif suffix.startswith("\n"):
        suffix = suffix[1:]
    return current[:start] + suffix


def _policy_documents() -> dict[str, tuple[bytes, frozenset[str]]]:
    """Only package renderers and independently established historical bytes."""
    from . import controller_instructions
    return {
        "docs/thaliris-controller.md": (controller_instructions.render().encode(), HISTORY["controller"]),
        "docs/thaliris-role-packs.md": (render_role_packs().encode(), HISTORY["packs"]),
        "docs/thaliris-role-registry.md": (_role_registry_document(), HISTORY["registry"]),
    }


def _plan_policy_documents(root: Path, writes: dict[str, bytes], manual: list[str]) -> dict[str, bytes | None]:
    originals: dict[str, bytes | None] = {}
    for name, (rendered, historical) in _policy_documents().items():
        path = root / name
        if (runtime_identity._is_link(path.parent) or runtime_identity._is_link(path)
                or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1))):
            manual.append(name)
            continue
        current = path.read_bytes() if path.exists() else None
        if current == rendered:
            continue
        if current is not None and hashlib.sha256(current).hexdigest() not in historical:
            manual.append(name)
            continue
        originals[name] = current
        writes[name] = rendered
    return originals


def _install_plan(
    root: Path,
    *,
    accept_managed_instruction_sha256: str | None = None,
) -> tuple[dict[str, bytes], list[str]]:
    """Plan Codex-owned files without taking a second lock or backup."""
    root = core._repo_root(root)
    codex_config = _codex_config()
    target_agents = _effective_root_instruction_path(root, codex_config)
    all_agents = _root_instruction_candidates(root, codex_config)
    for instruction in all_agents:
        if instruction.is_file():
            _managed_span(_read_text(instruction), instruction.name)
    ignore = core._safe(root, ".gitignore")
    _audit_ignore(_read_text(ignore) if ignore.is_file() else "")
    writes: dict[str, bytes] = {}
    manual: list[str] = []
    current_agents = _read_text(target_agents) if target_agents.is_file() else ""
    current_agents_state = _managed_agents_state(current_agents)
    current_span = _managed_span(current_agents, target_agents.name)
    current_span_sha256 = (
        hashlib.sha256(_normalize_line_endings(current_agents[current_span[0]:current_span[1]]).encode("utf-8")).hexdigest()
        if current_span is not None else None
    )
    accepted_current_block = (
        current_agents_state == "user"
        and isinstance(accept_managed_instruction_sha256, str)
        and re.fullmatch(r"[0-9a-f]{64}", accept_managed_instruction_sha256)
        and accept_managed_instruction_sha256 == current_span_sha256
    )
    if current_agents_state == "user" and not accepted_current_block:
        manual.append(target_agents.relative_to(root).as_posix())
    rendered_agents = _managed_agents(
        current_agents,
        accept_managed_instruction_sha256=(current_span_sha256 if accepted_current_block else None),
    )
    if current_agents != rendered_agents:
        writes[target_agents.relative_to(root).as_posix()] = rendered_agents.encode("utf-8")
    # If an override became active after an earlier install, remove only our
    # now-shadowed block from the inactive root file.
    for instruction in all_agents:
        if instruction == target_agents or not instruction.is_file():
            continue
        current = _read_text(instruction)
        if _managed_agents_state(current) == "user":
            manual.append(instruction.relative_to(root).as_posix())
            continue
        stripped = _strip_managed_agents(current)
        if stripped != current:
            writes[instruction.relative_to(root).as_posix()] = stripped.encode("utf-8")
    _plan_policy_documents(root, writes, manual)
    # Native role identities belong to the Host's user role catalog.  Project
    # init intentionally leaves any existing project-local profiles alone and
    # never creates new identities in this workspace.
    current_ignore = _read_text(ignore) if ignore.is_file() else ""
    rendered_ignore = _audit_ignore(current_ignore)
    if current_ignore != rendered_ignore:
        writes[".gitignore"] = rendered_ignore.encode("utf-8")
    marker = core._safe(root, PROJECT_ACTIVATION_MARKER.replace("\\", "/"))
    marker_name = marker.relative_to(root).as_posix()
    if marker.is_symlink():
        manual.append(marker_name)
    elif not marker.exists():
        writes[marker_name] = _PROJECT_ACTIVATION_BYTES
    else:
        try:
            if not marker.is_file() or marker.read_bytes() != _PROJECT_ACTIVATION_BYTES:
                manual.append(marker_name)
        except OSError:
            manual.append(marker_name)
    # Project hooks were the old lifecycle registration surface. Remove only
    # exact generated handlers; project init no longer installs or refreshes
    # Host hooks, and user handlers remain byte-for-byte JSON values.
    hooks = core._safe(root, ".codex/hooks.json")
    if hooks.exists():
        if hooks.is_symlink():
            manual.append(".codex/hooks.json")
        else:
            try:
                value = json.loads(_read_text(hooks))
                if not isinstance(value, dict):
                    raise ValueError("hooks root must be an object")
                if lifecycle.legacy_managed_handler_cleanup_required(value):
                    manual.append("legacy_project_hook_manual_cleanup_required")
                    manual.append(".codex/hooks.json")
                    return writes, manual
                merged, changed = remove_hooks(value)
                if changed:
                    writes[".codex/hooks.json"] = (json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            except (OSError, ValueError, json.JSONDecodeError):
                manual.append(".codex/hooks.json")
    # The current Host hook does not expose the active turn's effective cap.
    # Preserve native wait arguments unless a future trusted Host contract
    # supplies that session-bound value.
    return writes, manual


def init(
    root: Path,
    *,
    accept_managed_instruction_sha256: str | None = None,
) -> dict[str, object]:
    resolved = core._repo_root(root)
    for instruction in _root_instruction_candidates(resolved):
        if instruction.is_file():
            _managed_span(_read_text(instruction), instruction.name)
    ignore = core._safe(resolved, ".gitignore")
    if ignore.is_file():
        _audit_ignore(_read_text(ignore))
    root = core._repo_root(root)
    generic_files, generic_manual = core._init_plan(root)
    adapter_files, adapter_manual = _install_plan(
        root,
        accept_managed_instruction_sha256=accept_managed_instruction_sha256,
    )
    # Both layers contribute ignored private paths. Compose the adapter's
    # addition over the Core-rendered .gitignore before the single mutation.
    if ".gitignore" in generic_files:
        adapter_files[".gitignore"] = _audit_ignore(generic_files[".gitignore"].decode("utf-8")).encode("utf-8")
    files = generic_files | adapter_files
    manual = sorted(set(generic_manual) | set(adapter_manual))
    instruction_changed = any(path in {"AGENTS.md", "AGENTS.override.md"} for path in files)
    profile_changed = any(path.startswith(".codex/agents/") for path in files)
    new_profile_names: list[str] = []
    backup = None
    # Apply the generated files under one lock so the mutation is atomic.
    with task_authority._lock(root):
        backup = core._apply_with_backup(root, files, [], "init") if files else None
        hooks = lifecycle.hooks_health(root)
    facts = _project_definition_facts(root)
    definition_recovery_status = (
        "READY" if facts["project_definition_present"] == "YES"
        else "EXPLICIT_CONFIRMATION_REQUIRED" if any(item in manual for item in ("AGENTS.md", "AGENTS.override.md"))
        else "INIT_REQUIRED"
    )
    return {"ok": True, "changed": bool(files), "backup": backup, "files": sorted(files), "manual_action_required": [p for p in manual if not p.startswith("docs/")], "preserved_manual_followup": [p for p in manual if p.startswith("docs/")], "definition_recovery_status": definition_recovery_status, "instruction_definition_changed": instruction_changed, "hook_definition_changed": False, "project_activation_marker_changed": ".codex/thaliris.json" in files, "agent_profile_changed": profile_changed, "new_role_profile_files": new_profile_names, "role_catalog_changed": bool(new_profile_names), "hook_re_attestation_required": False, "managed_hook_abi": lifecycle.MANAGED_HOOK_ABI, "executable_adapter_protocol_version": lifecycle.CODEX_ADAPTER_PROTOCOL_VERSION, "canonical_executable_available": hooks["canonical_executable_available"], "canonical_executable_identity": hooks["canonical_executable_identity"], "session_restart_required": False, "hook_trust_required": False, "host_wait_mode": host_wait_mode(), **facts, **_activation_fields(root), **_controller_bridge()}


def _codex_home(codex_home: Path | None = None) -> Path:
    """Resolve the user's Codex home without consulting project state."""
    if codex_home is not None:
        return Path(codex_home).expanduser().absolute()
    configured = os.environ.get("CODEX_HOME")
    return (Path(configured).expanduser() if configured else Path.home() / ".codex").absolute()


def _host_install_executable(
    codex_home: Path,
    executable: str | Path | None,
    executable_sha256: str | None,
) -> tuple[Path | None, str | None, str | None]:
    """Resolve and exercise the direct executable route before installing hooks."""
    if (executable is None) != (executable_sha256 is None):
        return None, None, "host_executable_path_and_sha256_must_be_paired"
    configured = Path(executable).expanduser() if executable is not None else lifecycle._trusted_thaliris_executable()
    if configured is None and executable is None:
        found = shutil.which("thaliris")
        configured = Path(found) if found else None
    if configured is None or not configured.is_absolute() or configured.is_symlink() or not configured.is_file():
        return None, None, "host_executable_unavailable_or_not_absolute"
    try:
        resolved = configured.resolve(strict=True)
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
    except (OSError, RuntimeError):
        return None, None, "host_executable_unavailable_or_not_absolute"
    expected = executable_sha256.lower() if isinstance(executable_sha256, str) else digest
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or digest != expected:
        return None, None, "host_executable_sha256_mismatch"
    try:
        package_dir = Path(json.loads(runtime_identity.manifest_bytes(resolved))["package_dir"])
    except (OSError, RuntimeError, ValueError):
        return None, None, "host_installed_runtime_unavailable_or_unsafe"
    interpreter = resolved.parent / ("python.exe" if os.name == "nt" else "python")
    if not interpreter.is_file() or interpreter.is_symlink():
        return None, None, "host_runtime_interpreter_unavailable_or_unsafe"
    probe_env = os.environ.copy()
    probe_env.pop("PYTHONPATH", None)
    probe_env.pop("PYTHONHOME", None)
    probe_env["PYTHONNOUSERSITE"] = "1"
    probe_env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        origin = subprocess.run(
            [str(interpreter), "-I", "-B", "-c", "import thaliris_codex; print(thaliris_codex.__file__)"],
            capture_output=True, timeout=15, check=False, env=probe_env,
        )
        if origin.returncode != 0 or origin.stderr or Path(origin.stdout.decode("utf-8").strip()).resolve(strict=True) != (package_dir / "__init__.py").resolve(strict=True):
            return None, None, "host_runtime_import_origin_mismatch"
    except (OSError, UnicodeError, subprocess.SubprocessError, RuntimeError):
        return None, None, "host_runtime_import_origin_mismatch"
    # A process exit check prevents a stale installed launcher from being
    # embedded in the stable Host trampoline. This exact direct invocation
    # accepts no shell wrapper and runs from a disposable non-Thaliris repo.
    try:
        with tempfile.TemporaryDirectory(prefix="thaliris-host-abi-probe-") as probe_root:
            initialized = subprocess.run(
                ["git", "init", "-q", probe_root],
                capture_output=True,
                timeout=15,
                check=False,
            )
            if initialized.returncode != 0:
                return None, None, "host_executable_current_hook_abi_probe_failed"
            probe = subprocess.run(
                [str(resolved), "audit-hook", "PreToolUse", "--managed-hook-abi", MANAGED_HOOK_ABI],
                input=b"{}",
                cwd=probe_root,
                capture_output=True,
                timeout=15,
                check=False,
                env=probe_env,
            )
    except (OSError, subprocess.SubprocessError):
        return None, None, "host_executable_current_hook_abi_probe_failed"
    if probe.returncode != 0 or probe.stderr:
        return None, None, "host_executable_current_hook_abi_probe_failed"
    if any(character in str(resolved) for character in ('"', "%", "!", "`", "\r", "\n")):
        return None, None, "host_executable_path_not_safe_for_cmd_trampoline"
    return resolved, digest, None


@contextmanager
def _staged_host_write(path: Path, contents: bytes):
    """Flush a sibling file before the caller makes its last ownership check."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f".{path.name}.", suffix=".thaliris-install-tmp",
            dir=path.parent, delete=False,
        ) as temporary:
            temporary_name = temporary.name
            temporary.write(contents)
            temporary.flush()
            os.fsync(temporary.fileno())
        yield temporary_name
    finally:
        if temporary_name is not None:
            try:
                Path(temporary_name).unlink()
            except FileNotFoundError:
                pass


def _atomic_host_write(path: Path, contents: bytes) -> None:
    with _staged_host_write(path, contents) as temporary:
        os.replace(temporary, path)


def _write_runtime_audit(home: Path, previous: bytes, old_executable: Path) -> Path:
    """Keep exact prior pin and best-effort observed runtime identity off the active path."""
    try:
        observed = runtime_identity.manifest_identity(runtime_identity.manifest_bytes(old_executable))
    except (OSError, RuntimeError, ValueError):
        observed = "UNAVAILABLE"
    record = {
        "format": "thaliris-installed-runtime-audit-v1",
        "prior_manifest_base64": base64.b64encode(previous).decode("ascii"),
        "prior_manifest_sha256": runtime_identity.manifest_identity(previous),
        "observed_runtime_sha256": observed,
    }
    with tempfile.NamedTemporaryFile(mode="wb", prefix="thaliris-install-audit-", suffix=".json",
                                     dir=home, delete=False) as output:
        output.write((json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))
        return Path(output.name)


def _global_agents_block(executable: Path | None = None, executable_sha256: str | None = None,
                         codex_home: Path | None = None) -> bytes:
    """Shared boundaries and a compact startup and routing reminder for the owner."""
    from . import controller_instructions
    if (executable is None) != (executable_sha256 is None):
        raise ValueError("global instruction executable and SHA-256 must be paired")
    script = _codex_home(codex_home) / HOST_RUN_SCRIPT_NAME
    route = controller_instructions.runner_command(script)
    return f"""<!-- thaliris:global:begin -->
## Thaliris shared entry

Use only the installed pinned runner for managed commands.
Authority rests on persistent Controller-asserted human intent. Runtime identity
and missing actor fields grant nothing. Child, readonly, abandoned or fenced
actors cannot create, change or restore authority. Only a superior human may
change goal, scope, acceptance, mode or security baseline, or lift a fence.
Isolation and readonly always hold. Live Host maintenance needs separate explicit
approval. Source sync cannot update Host or live security anchors. Disk changes
cannot prove activation.

Managed children follow their role and selected handoff. Only the owning
Controller may bootstrap, start or abandon tasks.

### Owning Controller only

Unless the user opts out, run `{route} --root <repo> codex-bootstrap`
directly once for substantive file changes including README, config and new
projects. Skip chat and read-only work. Existing directories need no Git.
Distinguish cwd, project and Git roots. Bootstrap never runs git init.
Create repositories only within scope.

Read the project entry and full `controller_guidance` BEGIN/END frame.
For `INCLUDED_INCOMPLETE` follow `controller_guidance_next_command` then each
`next_command`. Recover clipped, filtered or changed output even with END via
`controller-instructions --resident` or `controller-instructions --resident --offset 0 --limit 1024`.
Reuse `--controller-guidance-sha256 <digest>` across roots only with a complete
copy in this active context. Use `--root <repo> controller-instructions` for
missing context, recovery or Host maintenance.

For new tasks omit `execution_mode` (default delegated) unless the user explicitly
chooses. Preserve admitted mode, ownership and quality through compaction and
persistent mode. Delegate whole outcomes where allowed. Keep same-scope work
with its active owner. Retain decisions, necessary interaction and spot-checks.

Match `thaliris-*` role descriptions to the deliverable and open decisions
within frozen constraints. Generic agents cannot substitute. For read-only
work outside a managed task select directly without bootstrap or `next_dispatch`.
Managed tasks prefer `next_dispatch.work` (`role` supported).
- `screen` fixed-rule read-only batches, `facts` evidence, `reason` synthesis.
- `operate` routine computer use, one operator per surface. Specify target
  and allowed effects. Batch and operator defaults do not carry over.
- `implement` settled edits, `design` coupled engineering, `curate` knowledge.
- `verify` read-only checks, `review` technical challenge.
- Creative work or taste only via `ideate` (read-only concepts), `creative` (make)
  or `critique` (select or assess) on exactly Astra 6.3 at high or above, or
  available user-authorized external Gemini. Others may measure, never rate.

Astra defaults too need matching standing user preference or explicit task
approval. See `--section routing` for details.

### Shared work

Within role and scope, check user-visible results with real inputs. Repair
and recheck defects. Share decisive evidence, sources, gaps and conflicts.
Keep working sets private. Coordinate writes, preserve unknown and user-owned
bytes and prove historical ownership independently. Sync from canonical sources.
Change durable knowledge or INDEX only when assigned.

<!-- thaliris:global:end -->
""".encode("utf-8")


def _global_agents_span(current: bytes) -> tuple[int, int] | None:
    """Find one well-formed owned block, including its trailing line break."""
    start_count = current.count(GLOBAL_MANAGED_START)
    end_count = current.count(GLOBAL_MANAGED_END)
    if (start_count, end_count) == (0, 0):
        if b"<!-- thaliris:global:" in current:
            raise ValueError("AGENTS.md has damaged global Thaliris markers")
        return None
    if (start_count, end_count) != (1, 1) or current.count(b"<!-- thaliris:global:") != 2:
        raise ValueError("AGENTS.md has duplicate or damaged global Thaliris markers")
    start = current.index(GLOBAL_MANAGED_START)
    end_marker = current.index(GLOBAL_MANAGED_END)
    end = end_marker + len(GLOBAL_MANAGED_END)
    if start >= end_marker or (start and current[start - 1:start] != b"\n"):
        raise ValueError("AGENTS.md has misplaced global Thaliris markers")
    if current[end:end + 2] == b"\r\n":
        end += 2
    elif current[end:end + 1] == b"\n":
        end += 1
    elif end != len(current):
        raise ValueError("AGENTS.md has misplaced global Thaliris markers")
    return start, end


def _global_agents_update(
    current: bytes, *, remove: bool = False,
    executable: Path | None = None, executable_sha256: str | None = None,
    codex_home: Path | None = None,
) -> bytes:
    span = _global_agents_span(current)
    # Project-owned markers in the user layer indicate a different ownership
    # claim. Never silently replace or combine it with the global block.
    outside = current if span is None else current[:span[0]] + current[span[1]:]
    if MANAGED_START.encode() in outside or MANAGED_END.encode() in outside:
        raise ValueError("AGENTS.md has conflicting project Thaliris markers")
    if span is None:
        return current if remove else _global_agents_block(executable, executable_sha256, codex_home) + current
    start, end = span
    return current[:start] + (b"" if remove else _global_agents_block(executable, executable_sha256, codex_home)) + current[end:]


def _install_host_hook_trust(home: Path, executable: Path, executable_sha256: str, runtime_sha256: str) -> dict[str, Any]:
    return codex_app_server.trust_installed_host_hooks(home, executable, executable_sha256, runtime_sha256)


def _owned_host_hook_commands(data: dict[str, Any], home: Path) -> dict[str, set[str]]:
    commands: dict[str, set[str]] = {event: set() for event in lifecycle.HOOK_EVENTS}
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return commands
    for event in lifecycle.HOOK_EVENTS:
        entries = hooks.get(event)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            handlers = entry.get("hooks") if isinstance(entry, dict) else None
            if not isinstance(handlers, list):
                continue
            for handler in handlers:
                if lifecycle._host_hook_command_is_managed(handler, event, home):
                    command = handler.get("command")
                    if isinstance(command, str):
                        commands[event].add(command)
    return commands


def codex_install(
    codex_home: Path | None = None,
    executable: str | Path | None = None,
    executable_sha256: str | None = None,
    execution_constraint: str | None = None,
    maintenance_contract: str | Path | None = None,
) -> dict[str, object]:
    """Host-scoped maintenance with separately selected intent and ownership."""
    from . import host_maintenance
    return host_maintenance.install(_codex_home(codex_home), executable,
        executable_sha256, execution_constraint, maintenance_contract)


def codex_uninstall(codex_home: Path | None = None,
                    maintenance_contract: str | Path | None = None) -> dict[str, object]:
    """Remove only bytes owned by an authorized installation or exact approval."""
    from . import host_maintenance
    return host_maintenance.uninstall(_codex_home(codex_home), maintenance_contract)


def _adapter_uninstall_plan(root: Path) -> tuple[dict[str, bytes], list[str], list[str], list[str]]:
    agent_paths = _root_instruction_candidates(root)
    ignore = core._safe(root, ".gitignore")
    for agents in agent_paths:
        if agents.is_file():
            _managed_span(_read_text(agents), agents.name)
    if ignore.is_file():
        _audit_ignore(_read_text(ignore))
    writes: dict[str, bytes] = {}
    deletes: list[str] = []
    kept: list[str] = []
    manual: list[str] = []
    for agents in agent_paths:
        if not agents.is_file():
            continue
        current = _read_text(agents)
        span = _managed_span(current, agents.name)
        if span is not None:
            if _managed_agents_state(current) == "user":
                kept.append(agents.relative_to(root).as_posix())
                continue
            stripped = _strip_managed_agents(current)
            name = agents.relative_to(root).as_posix()
            if stripped:
                writes[name] = stripped.encode("utf-8")
            else:
                deletes.append(name)
    audit_present = (root / ".context" / "audit").exists()
    if ignore.is_file() and not audit_present:
        current = _read_text(ignore)
        rendered = _audit_ignore(current, remove=True)
        if rendered != current:
            writes[".gitignore"] = rendered.encode("utf-8")
    marker = core._safe(root, PROJECT_ACTIVATION_MARKER.replace("\\", "/"))
    if marker.is_symlink():
        manual.append(PROJECT_ACTIVATION_MARKER.replace("\\", "/"))
    elif marker.exists():
        try:
            if marker.is_file() and marker.read_bytes() == _PROJECT_ACTIVATION_BYTES:
                deletes.append(PROJECT_ACTIVATION_MARKER.replace("\\", "/"))
            else:
                kept.append(PROJECT_ACTIVATION_MARKER.replace("\\", "/"))
        except OSError:
            manual.append(PROJECT_ACTIVATION_MARKER.replace("\\", "/"))
    from . import controller_instructions
    controller_doc = core._safe(root, "docs/thaliris-controller.md")
    if controller_doc.is_file():
        if controller_doc.read_bytes() == controller_instructions.render().encode("utf-8"):
            deletes.append("docs/thaliris-controller.md")
        else:
            kept.append("docs/thaliris-controller.md")
    packs = core._safe(root, "docs/thaliris-role-packs.md")
    if packs.is_file():
        if _role_pack_state(packs.read_bytes()) == "current":
            deletes.append("docs/thaliris-role-packs.md")
        else:
            kept.append("docs/thaliris-role-packs.md")
    role_registry = core._safe(root, "docs/thaliris-role-registry.md")
    if role_registry.is_file():
        if _role_registry_state(role_registry.read_bytes()) in {"current", "legacy"}:
            deletes.append("docs/thaliris-role-registry.md")
        else:
            kept.append("docs/thaliris-role-registry.md")
    hooks = core._safe(root, ".codex/hooks.json")
    if hooks.is_file():
        try:
            value = json.loads(_read_text(hooks))
            if not isinstance(value, dict):
                raise ValueError("hooks root must be an object")
            if lifecycle.legacy_managed_handler_cleanup_required(value):
                manual.append(".codex/hooks.json")
            else:
                cleaned, changed = remove_hooks(value)
                if changed:
                    owned_empty = value.get("description") == MANAGED_HOOKS_DESCRIPTION and set(cleaned) <= {"description", "hooks"} and cleaned.get("description") == MANAGED_HOOKS_DESCRIPTION and cleaned.get("hooks", {}) == {}
                    if owned_empty:
                        deletes.append(".codex/hooks.json")
                    else:
                        writes[".codex/hooks.json"] = (json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        except (OSError, ValueError, json.JSONDecodeError):
            manual.append(".codex/hooks.json")
    return writes, deletes, kept, manual


def uninstall(root: Path) -> dict[str, object]:
    root = core._repo_root(root)
    adapter = _adapter_uninstall_plan(root)
    generic_writes, generic_deletes, generic_kept, generic_manual = core._uninstall_plan(root)
    writes = generic_writes | adapter[0]
    deletes = sorted(set(generic_deletes) | set(adapter[1]))
    with task_authority._lock(root):
        backup = core._apply_with_backup(root, writes, deletes, "uninstall") if writes or deletes else None
    return {"ok": True, "changed": bool(writes or deletes), "backup": backup, "kept": sorted(set(generic_kept) | set(adapter[2])), "manual_action_required": sorted(set(generic_manual) | set(adapter[3]))}


def task_start(
    root: Path,
    goal: str,
    milestone: str | None,
    input_file: str | None,
    hook_attestation: str | None = None,
    controller_bridge_sha256: str | None = None,
    authority_contract: str | None = None,
    session_id: str | None = None,
) -> dict[str, object]:
    root = core._repo_root(root)
    from . import task_authority
    intent = task_authority.contract(authority_contract) if authority_contract else None
    definition = _project_definition_facts(root)
    if definition["project_definition_present"] != "YES":
        bootstrap = {
            **definition,
            "init_required": True,
            "session_restart_required": "UNKNOWN",
            "same_session_task_start": "UNKNOWN",
            "managed_runtime_after_restart": "UNVERIFIED",
        }
        if definition.get("legacy_managed_handler_cleanup") == "MANUAL_CLEANUP_REQUIRED":
            bootstrap["manual_action_required"] = "legacy_managed_handler_manual_cleanup_required"
        return {
            "ok": False,
            "status": "BOOTSTRAP_REQUIRED",
            "bootstrap": bootstrap,
        }
    # A new task does not depend on an old task ledger or authority.
    executable = lifecycle.managed_executable_health()
    # A missing trusted executable is an independent fail-closed bootstrap
    # fact. It is not represented by durable restart state.
    if hook_attestation is not None and executable["canonical_executable_available"] != "YES":
        return {
            "ok": False,
            "status": "BOOTSTRAP_REQUIRED",
            "bootstrap": {
                **definition,
                **executable,
                "init_required": False,
                "session_restart_required": False,
                "same_session_task_start": "UNKNOWN",
                "managed_runtime_after_restart": "UNVERIFIED",
                "manual_action_required": "canonical_executable_unavailable",
            },
        }
    # Direct Python callers retain the historical local API; the native hook
    # attestation path is the startup boundary whose trusted executable must
    # be explicit.
    bridge = _controller_bridge()
    if (hook_attestation is not None or controller_bridge_sha256 is not None) and controller_bridge_sha256 != bridge["controller_bridge_sha256"]:
        return {"ok": False, "status": "CONTROLLER_BRIDGE_REQUIRED", "expected_controller_bridge_sha256": bridge["controller_bridge_sha256"], "host_instruction_activation": "UNKNOWN"}
    # The explicit human contract, not a single-use Hook/session receipt,
    # admits current tasks. Preserve strict legacy proof validation whenever
    # a caller actually supplies one; missing observation stays unknown.
    session_hash = (None if intent is not None and hook_attestation is None else
        lifecycle.consume_task_start_attestation(root, hook_attestation, controller_bridge_sha256,
            task_authority.digest(Path(authority_contract)) if authority_contract else None))
    if session_hash is None and session_id is not None:
        session_hash = lifecycle._identity_hash(session_id)
    installed_constraint = _installed_execution_constraint()
    if (intent is not None and intent.get("execution_constraint") is not None) or installed_constraint is not None:
        profiles = execution_profile_snapshot(root, intent.get("execution_constraint") if intent else None)
        if hook_attestation is not None:
            observed = lifecycle._load_runtime(root / ".context" / "audit" / session_hash[:24] / "runtime.json")
            host = observed.get(lifecycle._PROFILE_FILES_PRESENT_AT_SESSION_START, {}).get("user_host", {})
            if host.get("directory") != str(_codex_home() / "agents") or any(
                host.get("sha256", {}).get(name) != profiles["files"][str(_codex_home() / "agents" / name)]
                for name in roles.agent_profiles(intent.get("execution_constraint") if intent else None)
            ):
                raise ValueError("EXECUTION_PROFILES_REQUIRE_FRESH_HOST_SESSION")
            config_snapshot = observed.get(lifecycle._PROFILE_FILES_PRESENT_AT_SESSION_START, {}).get("configuration_sha256")
            config_paths = (str(_codex_home() / "config.toml"), str(root / ".codex" / "config.toml"))
            if not isinstance(config_snapshot, dict) or any(
                config_snapshot.get(path) != profiles["files"].get(path)
                for path in config_paths
            ):
                raise ValueError("EXECUTION_CONFIGS_REQUIRE_FRESH_HOST_SESSION")
    if hook_attestation is not None:
        catalog_status = lifecycle.role_catalog_session_status(root, session_hash)
        if catalog_status == "NEW_ROLE_CATALOG_IDENTITY_NOT_ACTIVE":
            return {"ok": False, "status": catalog_status, "new_role_profile_files": lifecycle.new_role_profile_files(root, session_hash), "host_instruction_activation": "UNKNOWN"}
    mode = selected_continuation_mode(root)
    readiness = {
        "status": "PASS" if mode in {"EVENT_DRIVEN", "BLOCKING_WAIT"} else "UNKNOWN" if mode == "STAGED_WAIT" else "MANAGED_CONTINUATION_UNAVAILABLE",
        "NATIVE_CHILD_COMPLETION_REENTERS_ROOT": native_child_completion_reenters_root(),
        "HOST_EXPLICIT_BLOCKING_WAIT": host_explicit_blocking_wait().get("status"),
        "selected_continuation_mode": mode,
    }
    if mode == "UNAVAILABLE" and intent is None:
        return {"ok": False, "status": "MANAGED_CONTINUATION_UNAVAILABLE", "managed_readiness": readiness}
    if mode == "UNAVAILABLE" and intent is not None:
        # Unknown Host scheduling capability is not revocation of selected
        # human task intent. Keep the observation unknown; never invent a
        # wait cap or an automatic reentry capability from this grant.
        readiness["status"] = "UNKNOWN"
    result = core.task_start(root, goal, milestone, input_file, actor="controller")
    if intent is not None:
        task_authority.establish(root, core._load_state(root), intent, session_hash)
    if session_hash is not None:
        lifecycle.record_task_start_owner(root, str(result["task_id"]), session_hash)
    result["managed_readiness"] = {**readiness, **_activation_fields(root), "CONTROLLER_ACTIVATION_BRIDGE_ACTIVE": "YES" if hook_attestation is not None else "NOT_APPLICABLE", "HOST_INSTRUCTION_ACTIVE": "UNKNOWN", "controller_activation_bridge": "ACTIVE" if hook_attestation is not None else "NOT_APPLICABLE", "host_instruction_activation": "UNKNOWN", "role_catalog_session_status": catalog_status if hook_attestation is not None else "NOT_APPLICABLE"}
    if intent is not None:
        result["task_authority"] = {"provenance": "CONTROLLER_ASSERTED_HUMAN_INSTRUCTION", "host_actor_assurance": "UNKNOWN", "execution_mode": intent["execution_mode"]}
    return result


def task_abandon(
    root: Path, task_id: str, revision: int, state_sha256: str,
    lifecycle_sha256: str, reason: str, hook_attestation: str | None,
) -> dict[str, object]:
    """Use a current Hook PreToolUse proof for explicit ACTIVE takeover."""
    root = core._repo_root(root)
    session_hash, proof_hash = lifecycle.consume_task_abandon_attestation(root, hook_attestation)
    return lifecycle.task_abandon(
        root, task_id, revision, state_sha256, lifecycle_sha256,
        reason, session_hash, proof_hash,
    )


def task_state_schema_error(root: Path, error: core.TaskStateSchemaIncompatible) -> dict[str, object]:
    """Add lifecycle recoverability without exposing the archived task ID."""
    result = dict(error.diagnostic)
    if result.get("recoverable") is True:
        # Core words the action neutrally; the Codex adapter supplies its own command.
        digest = result.get("state_sha256")
        if isinstance(digest, str) and digest:
            action = f"thaliris --task-id <task-id> task-recover-state --expected-sha256 {digest}"
            if result.get("abandon_active_confirmation_required") is True:
                action += " --abandon-active"
            result["recovery_action"] = f"{action} --controller-bridge-sha256 <current-bridge-sha256>"
    if result.get("recoverable") is True and error.task_id is not None:
        blocker = lifecycle.task_state_recovery_blocker(core._repo_root(root), error.task_id)
        if blocker is not None:
            result["recoverable"] = False
            result["recovery_action"] = "NONE"
            result["recovery_blocker"] = blocker
    return result


def task_recover_state(
    root: Path,
    expected_sha256: str,
    abandon_active: bool,
    hook_attestation: str | None,
    controller_bridge_sha256: str | None,
) -> dict[str, object]:
    """Archive one exact incompatible ledger before a separately attested task-start."""
    root = core._repo_root(root)
    definition = _project_definition_facts(root)
    if definition["project_definition_present"] != "YES":
        return {
            "ok": False,
            "status": "BOOTSTRAP_REQUIRED",
            "bootstrap": {
                **definition,
                "init_required": True,
                "session_restart_required": "UNKNOWN",
                "same_session_task_start": "UNKNOWN",
                "managed_runtime_after_restart": "UNVERIFIED",
            },
        }
    executable = lifecycle.managed_executable_health()
    if executable["canonical_executable_available"] != "YES":
        return {
            "ok": False,
            "status": "BOOTSTRAP_REQUIRED",
            "bootstrap": {
                **definition,
                **executable,
                "init_required": False,
                "session_restart_required": False,
                "manual_action_required": "canonical_executable_unavailable",
            },
        }
    bridge = _controller_bridge()
    if controller_bridge_sha256 != bridge["controller_bridge_sha256"]:
        return {
            "ok": False,
            "status": "CONTROLLER_BRIDGE_REQUIRED",
            "expected_controller_bridge_sha256": bridge["controller_bridge_sha256"],
            "host_instruction_activation": "UNKNOWN",
        }
    session_hash = lifecycle.consume_task_start_attestation(
        root,
        hook_attestation,
        controller_bridge_sha256,
    )
    catalog_status = lifecycle.role_catalog_session_status(root, session_hash)
    if catalog_status == lifecycle.NEW_ROLE_CATALOG_IDENTITY_NOT_ACTIVE:
        return {
            "ok": False,
            "status": catalog_status,
            "new_role_profile_files": lifecycle.new_role_profile_files(root, session_hash),
            "host_instruction_activation": "UNKNOWN",
        }
    if selected_continuation_mode(root) == "UNAVAILABLE":
        return {"ok": False, "status": "MANAGED_CONTINUATION_UNAVAILABLE"}

    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise ValueError("expected task state SHA-256 must be 64 lowercase hexadecimal characters")
    state_name = core._state_path(root).relative_to(root).as_posix()
    core._safe_without_final_symlink(root, state_name)

    with task_authority._lock(root):
        state_path = core._state_path(root)
        if not state_path.is_file():
            return {"ok": False, "status": "NO_INCOMPATIBLE_TASK_STATE", "recoverable": False}
        if state_path.stat().st_size > 512 * 1024:
            return {
                "ok": False,
                "status": "STATE_SCHEMA_INCOMPATIBLE",
                "from_version": "UNKNOWN",
                "to_version": core._STATE_SCHEMA_VERSION,
                "recoverable": False,
                "recovery_action": "NONE",
                "error": "task state exceeds 512 KiB",
            }
        raw_bytes = state_path.read_bytes()
        digest = hashlib.sha256(raw_bytes).hexdigest()
        if digest != expected_sha256:
            return {
                "ok": False,
                "status": "TASK_STATE_CHANGED",
                "expected_sha256": expected_sha256,
                "observed_sha256": digest,
                "recovered": False,
            }
        try:
            raw = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {
                "ok": False,
                "status": "STATE_SCHEMA_INCOMPATIBLE",
                "from_version": "UNKNOWN",
                "to_version": core._STATE_SCHEMA_VERSION,
                "state_sha256": digest,
                "recoverable": False,
                "recovery_action": "NONE",
                "error": "task state is not valid UTF-8 JSON",
            }
        diagnostic = core._task_state_schema_diagnostic(raw, raw_bytes)
        if diagnostic is None:
            return {
                "ok": False,
                "status": "STATE_SCHEMA_NOT_RECOVERABLE",
                "to_version": core._STATE_SCHEMA_VERSION,
                "state_sha256": digest,
                "recoverable": False,
                "recovery_action": "NONE",
            }
        if diagnostic["recoverable"] is not True:
            return diagnostic
        if raw.get("status") == "ACTIVE" and not abandon_active:
            return {
                **diagnostic,
                "ok": False,
                "status": "STATE_ABANDON_CONFIRMATION_REQUIRED",
                "recovery_action": f"thaliris --task-id <task-id> task-recover-state --expected-sha256 {digest} --abandon-active --controller-bridge-sha256 <current-bridge-sha256>",
            }
        task_id = raw.get("task_id")
        blocker = lifecycle.task_state_recovery_blocker(root, task_id)
        if blocker is not None:
            return {
                **diagnostic,
                "ok": False,
                "status": "STATE_RECOVERY_BLOCKED",
                "recoverable": False,
                "recovery_action": "NONE",
                "recovery_blocker": blocker,
            }
        version = diagnostic["from_version"]
        archive_relative = f".context/recovery/task-state-v{version}-{digest}.json"
        archive_path = core._safe_without_final_symlink(root, archive_relative)
        if archive_path.exists():
            if not archive_path.is_file() or archive_path.read_bytes() != raw_bytes:
                return {
                    "ok": False,
                    "status": "STATE_ARCHIVE_COLLISION",
                    "state_sha256": digest,
                    "recoverable": False,
                    "recovery_action": "NONE",
                }
            writes: dict[str, bytes] = {}
        else:
            writes = {archive_relative: raw_bytes}
        backup = core._apply_with_backup(root, writes, [state_name], "task-state-recovery")
    return {
        "ok": True,
        "status": "STATE_ARCHIVED_FOR_RECOVERY",
        "from_version": version,
        "to_version": core._STATE_SCHEMA_VERSION,
        "state_sha256": digest,
        "preserved_state_location": archive_relative,
        "backup": backup,
        "recovered": True,
        "next_action": "bootstrap-check, then a fresh attested task-start",
    }
def bootstrap_check(root: Path, *, codex_home: Path | None = None) -> dict[str, object]:
    """Return the read-only facts needed by the external Codex bootstrap.

    This deliberately performs no initialization and creates no durable state;
    the host entrypoint uses it to decide whether one direct ``init`` call is
    necessary before handing control back to the Controller.
    """
    root = core._repo_root(root)
    facts = _project_definition_facts(root, codex_home)
    definition_recovery_status = (
        "READY" if facts["project_definition_present"] == "YES"
        else "EXPLICIT_CONFIRMATION_REQUIRED" if facts.get("managed_instruction_state") == "USER"
        else "INIT_REQUIRED"
    )
    return {"ok": True, **facts, "definition_recovery_status": definition_recovery_status, **_controller_bridge(), "managed_hook_abi": lifecycle.MANAGED_HOOK_ABI, "executable_adapter_protocol_version": lifecycle.CODEX_ADAPTER_PROTOCOL_VERSION, "session_restart_required": False}


HOOK_TRUST_RECORD_NAME = "thaliris-hook-trust.json"
HOOK_TRUST_RECORD_FORMAT = "thaliris-hook-trust-record-v1"
_HOOK_TRUST_RECOVERY = ("restart Codex once, or approve the Thaliris hooks when Codex asks, then run the "
                        "runner as one standalone command")


def managed_hook_fingerprint(home: Path) -> str | None:
    """SHA-256 of the Thaliris handler entries in the Host hooks.json, or None."""
    path = home / "hooks.json"
    try:
        if runtime_identity._is_link(path) or not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    hooks = data.get("hooks") if isinstance(data, dict) else None
    if not isinstance(hooks, dict):
        return None
    entries = []
    for event in lifecycle.HOOK_EVENTS:
        for entry in hooks.get(event) or []:
            handlers = entry.get("hooks") if isinstance(entry, dict) else None
            for handler in handlers if isinstance(handlers, list) else []:
                if lifecycle._host_hook_command_is_managed(handler, event, home):
                    entries.append({"event": event, "matcher": entry.get("matcher"), "handler": handler})
    if not entries:
        return None
    return hashlib.sha256(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def write_hook_trust_record(home: Path, trusted_hashes: dict[str, str]) -> None:
    """Remember what the installer trusted, so later diagnostics can compare.

    The Host's trust hash is an opaque token; this record pairs the exact
    token written to config.toml with the Thaliris handler entries it covered.
    """
    fingerprint = managed_hook_fingerprint(home)
    if fingerprint is None or not trusted_hashes:
        return
    record = {"format": HOOK_TRUST_RECORD_FORMAT, "handlers_sha256": fingerprint,
              "trusted_hashes": dict(sorted(trusted_hashes.items()))}
    core._atomic_write(home / HOOK_TRUST_RECORD_NAME, (json.dumps(record, sort_keys=True) + "\n").encode("utf-8"))


def remove_hook_trust_record(home: Path) -> None:
    path = home / HOOK_TRUST_RECORD_NAME
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(record, dict) and record.get("format") == HOOK_TRUST_RECORD_FORMAT and not runtime_identity._is_link(path):
        path.unlink()


def host_hook_trust_state(codex_home: Path | None = None) -> dict[str, str]:
    """Whether config.toml hook trust still matches the installed Thaliris hooks.

    A mismatch means the Host may run with the Thaliris hooks disabled (for
    example after a restart restored different hooks.json bytes): then no
    PreToolUse hook attaches the Controller identity to runner calls.
    """
    home = _codex_home(codex_home)
    fingerprint = managed_hook_fingerprint(home)
    if fingerprint is None:
        return {"status": "NOT_REGISTERED", "matches_installed_hooks": "NO",
                "reason": "hooks.json has no Thaliris handlers", "recovery": "reinstall with codex-install"}
    try:
        record = json.loads((home / HOOK_TRUST_RECORD_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    if not isinstance(record, dict) or record.get("format") != HOOK_TRUST_RECORD_FORMAT \
            or not isinstance(record.get("trusted_hashes"), dict):
        return {"status": "UNKNOWN", "matches_installed_hooks": "UNKNOWN",
                "reason": "no trust record from an install by this adapter; the Host trust hash is opaque",
                "recovery": _HOOK_TRUST_RECOVERY}
    if record.get("handlers_sha256") != fingerprint:
        return {"status": "HOOKS_CHANGED_SINCE_TRUST", "matches_installed_hooks": "NO",
                "reason": "the Thaliris entries in hooks.json differ from the ones whose trust was recorded; "
                          "the Host may keep them disabled until trust is re-recorded",
                "recovery": _HOOK_TRUST_RECOVERY}
    try:
        config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        config = {}
    state = config.get("hooks", {}).get("state", {}) if isinstance(config.get("hooks"), dict) else {}
    state = state if isinstance(state, dict) else {}
    for key, trusted in record["trusted_hashes"].items():
        entry = state.get(key)
        if not isinstance(entry, dict) or entry.get("trusted_hash") != trusted or entry.get("enabled") is False:
            return {"status": "TRUST_CHANGED_OR_DISABLED", "matches_installed_hooks": "NO",
                    "reason": "config.toml no longer carries the recorded trust for every Thaliris hook",
                    "recovery": _HOOK_TRUST_RECOVERY}
    return {"status": "MATCH", "matches_installed_hooks": "YES",
            "reason": "config.toml trust matches the installed Thaliris hooks (disk only; Host load is UNKNOWN)",
            "recovery": "NONE"}


def require_controller_owner(root: Path, task_id: str, controller_session_id_hash: str | None, purpose: str) -> str:
    """Refuse a Controller-only write with a stable, cause-specific code.

    An absent hash means the Hook never attached the identity (hooks inactive
    or awaiting trust, or a call shape the Hook cannot recognize); it says
    nothing about the ledger owner. A present but wrong or fenced hash is a
    real ownership refusal.
    """
    if controller_session_id_hash is None:
        raise core.ThalirisError(
            "THALIRIS_CONTROLLER_IDENTITY_NOT_INJECTED",
            f"{purpose}: the Thaliris PreToolUse hook did not attach the Controller identity",
            recovery=("likely causes: the Thaliris hooks are inactive or awaiting trust after a Codex restart or "
                      "reinstall, or the call shape is one the hook cannot recognize; "
                      f"{_HOOK_TRUST_RECOVERY} ({lifecycle.STANDALONE_RUNNER_FORM}). "
                      "The ledger owner is unchanged; do not re-associate or abandon the task for this"),
            details={"controller_session_id_hash": "ABSENT", "host_hook_trust": host_hook_trust_state()})
    owner = lifecycle.active_controller_owner(root, task_id)
    if owner is None or owner != controller_session_id_hash or lifecycle._session_fenced(root, owner):
        raise core.ThalirisError(
            "THALIRIS_CONTROLLER_NOT_OWNER", f"{purpose} requires an unfenced owning Controller",
            recovery="run it from the owning Controller session; a copied or fenced session hash is not current",
            details={"controller_session_id_hash": "PRESENT",
                     "owner": "ABSENT" if owner is None else "FENCED" if lifecycle._session_fenced(root, owner) else "DIFFERENT"})
    return owner


def _child_observation_interval(root: Path, task: dict, ledger: dict) -> int:
    """Earliest base proven to differ only by consecutive child observation commits."""
    current = task["revision"]
    proof = ledger.get("child_observation_interval")
    if (isinstance(proof, dict) and type(proof.get("base_revision")) is int and type(proof.get("through_revision")) is int
            and 0 <= proof["base_revision"] < current == proof.get("through_revision")
            and proof.get("state_sha256") == task_authority.digest(core._state_path(root))):
        return proof["base_revision"]
    return current


def _check_independent_append_revision(root: Path, task: dict, ledger: dict, base_revision: int,
                                       *, independent: bool) -> None:
    # A revision hint cannot prove an intervening write was evidence-only. A
    # checked, transactionally sealed interval can. Never replace the caller's
    # revision with the latest value when that proof is missing.
    if (independent and type(base_revision) is int and base_revision < task["revision"]
            and _child_observation_interval(root, task, ledger) <= base_revision):
        return
    core.check_revision(task, base_revision)


def task_evidence_register(root: Path, role: str, base_revision: int, input_file: str,
                           controller_session_id_hash: str | None = None) -> dict:
    """Extend ordinary registration with one Controller-selected next dispatch."""
    from . import dispatch, task_authority
    actor = controller_actor(role)
    payload = core._read_input(input_file)
    if set(payload) - {"requirements", "handoffs", "next_dispatch", "cancel_next_dispatch"}:
        raise ValueError("invalid evidence registration")
    cancel = payload.get("cancel_next_dispatch")
    if "cancel_next_dispatch" in payload and (not isinstance(cancel, dict) or set(cancel) not in ({"reason"}, {"reason", "task_name"})
            or "task_name" in cancel and not dispatch.valid_retry_name(cancel["task_name"])
            or not isinstance(cancel["reason"], str) or not cancel["reason"].strip() or len(cancel["reason"]) > 4096):
        raise ValueError("cancel_next_dispatch requires a nonempty reason and optional retry task_name")
    payload = {key: value for key, value in payload.items() if key != "cancel_next_dispatch"}
    selection = dispatch.resolve(payload["next_dispatch"], root=root) if "next_dispatch" in payload else None
    if selection is not None and "fulfillment" in selection:
        from . import recovery_context
        recovery_context.request_ref(selection["fulfillment"])
    with task_authority._lock(root):
        anchor = task_authority.check(root)
        if anchor is None and selection is not None:
            raise ValueError("dispatch selection requires current task authority")
        state = core._load_state(root, active=True)
        task_id = state["task_id"]
        path = lifecycle._lifecycle_path(root, task_id)
        ledger = lifecycle._load_lifecycle(path, task_id)
        _check_independent_append_revision(root, state, ledger, base_revision,
            independent=anchor is not None and set(payload) == {"next_dispatch"} and cancel is None)
        if selection is not None:
            owner = require_controller_owner(root, task_id, controller_session_id_hash, "dispatch selection")
            denial = lifecycle.controller_dispatch_denial(anchor["contract"]["execution_mode"], selection["role"])
            if denial:
                raise ValueError(f"{denial} No changes saved. To register requirements alone, send only requirements.")
            hint = dispatch.hint(root, selection, anchor["contract"].get("execution_constraint"))
        cancelled = None
        if cancel is not None:
            # Only the exact owning Controller withdraws its own selection.
            # The withdrawn selection stays as history; nothing was dispatched.
            if anchor is None:
                raise ValueError("dispatch selection cancellation requires current task authority")
            require_controller_owner(root, task_id, controller_session_id_hash, "dispatch selection cancellation")
            retries = ledger.get("dispatch_retries", {})
            name = cancel.get("task_name")
            if name is None and not ledger.get("next_evidence_dispatch") and retries:
                if len(retries) != 1:
                    raise ValueError("multiple retries available; select one task_name from task-recovery")
                name = next(iter(retries))
            cancelled = retries.pop(name, None) if name else ledger.pop("next_evidence_dispatch", None)
            if cancelled is None:
                raise ValueError("no unconsumed dispatch selection to cancel")
            if "external" in cancelled:
                from . import xhost
                revision = state["revision"]
                xhost.cancel(state, cancelled["external"]["handoff_id"], " ".join(cancel["reason"].split())[:core.FOREIGN_CANCEL_REASON_MAX])
                state["revision"] = revision  # One revision for the whole withdrawal or replacement.
            history = ledger.setdefault("evidence_dispatch_cancellations", [])
            history.append({"selection": dict(cancelled), "reason": cancel["reason"],
                            "task_revision": state["revision"], "cancelled_at_ns": time.time_ns()})
            del history[:-lifecycle.MAX_RAW_RECORDS]
            cancelled = dispatch.receipt(cancelled, name)
            if selection is None and not payload:
                state["revision"] += 1
                lifecycle._write_evidence_reservation(root, state, path, ledger)
                return {**core.task_write_response(state, ["evidence_continuity"], appended=[]),
                        "cancelled_next_dispatch": cancelled}
        if selection is None:
            appended = core._append_continuity_state(state, actor, payload, "register")
            lifecycle._write_evidence_reservation(root, state, path, ledger if cancelled is not None else None)
            response = core.task_write_response(state, ["evidence_continuity"], appended=appended)
            if cancelled is not None:
                response["cancelled_next_dispatch"] = cancelled
            return response
        lifecycle._reconcile_consumed_reservations(ledger)
        reservations = lifecycle._pending_reservations(ledger)
        # Named retries are independent of the one unused fresh selection.
        if reservations or ledger.get("next_evidence_dispatch") is not None:
            reserved = bool(reservations)
            pending = reservations[0] if reserved else ledger["next_evidence_dispatch"]
            raise core.ThalirisError(
                "EVIDENCE_DISPATCH_PENDING", "dispatch selection or reservation already pending",
                recovery=("observe the exact authorized spawn result; retain the reservation, or explicitly dispose its dependency with its handoff and current CAS values"
                          if reserved else "consume the selected profile in a fresh spawn, or explicitly replace this unconsumed selection with cancel_next_dispatch"),
                details={"kind": "authorized-reservation" if reserved else "unconsumed-selection",
                         "selection": {key: pending.get(key) for key in ("handoff_id", "role", "expected_agent_type", "candidate", "requirement_refs", "work") if key != "work" or key in pending},
                         "task_id": task_id, "base_revision": state["revision"],
                         "expected_lifecycle_sha256": task_authority.digest(path),
                         "reservation_cancelled": False})
        data = core._continuity(state)
        for field in ("requirements", "handoffs"):
            if field in payload:
                values = payload[field]
                if not isinstance(values, list) or not values:
                    raise ValueError("registration requires append-only additions")
                data[field].extend(values)
        # Requirement ``kind``/``surface`` need the verification-first schema; Core's append path
        # promotes it, and this direct extension must do the same before validating.
        state["schema_version"] = max(state["schema_version"], core._feature_schema(state))
        core._validate_continuity(state)
        # Validate using the same Core handoff contract without persisting a
        # provisional handoff. The real ID is assigned at reservation.
        identifier = "selection-validation"
        known = {item["id"] for values in data.values() for item in values}
        known.update(item["id"] for field in ("records", "evidence_refs", "artifact_refs", "verification_results")
                     for item in state[field])
        while identifier in known:
            identifier += "-next"
        prototype = {"id": identifier, "parent_handoff_id": None,
            "producer": "handoff:" + identifier, "candidate": selection["candidate"],
            "requirement_refs": selection["requirement_refs"]}
        if "durable_paths" in selection:
            if selection["role"] != "curator":
                raise ValueError("durable paths require Curator")
            prototype["durable_paths"] = selection["durable_paths"]
        core._register_evidence_handoff(state, prototype)
        # Core replaces the continuity mapping on a validated append: pop the
        # provisional prototype from the current mapping, not the stale alias.
        state["evidence_continuity"]["handoffs"].pop()
        if "external" in selection:
            from . import external_roles, xhost
            foreign = external_roles.reserve(root, state, selection)
            hint["relay_command"] = xhost.relay_command(root, task_id, foreign["handoff_id"])
        else:
            state["revision"] += 1
        hint["package_id"] = secrets.token_hex(12)
        ledger["next_evidence_dispatch"] = {**selection, "owner_session_id_hash": owner, "package_id": hint["package_id"]}
        lifecycle._write_evidence_reservation(root, state, path, ledger)
        registered = [str(item["id"]) for field in ("requirements", "handoffs") for item in payload.get(field, []) if isinstance(item, dict) and "id" in item]
        response = core.task_write_response(state, ["evidence_continuity"], appended=registered)
        if feedback := dispatch.prior_feedback(state, selection, response["evidence"]):
            hint["prior_feedback"] = feedback
        return {**response, "next_dispatch": dispatch.receipt(selection), "dispatch_hint": hint}


def _selected_handoff(root: Path, handoff_id: str) -> dict:
    state = core._load_state(root, active=True)
    matches = [item for item in state.get("evidence_continuity", {}).get("handoffs", []) if item["id"] == handoff_id]
    if len(matches) != 1:
        raise ValueError("selected handoff has no evidence association; return the observation and sources to Controller to register its exact opaque requirement/candidate association")
    return matches[0]


def namespaced_observation(handoff_id: str, payload: dict, *, existing_sources: set[str] | None = None) -> dict:
    """Assign child-local IDs and project only explicitly embedded source names."""
    prefix = handoff_id + "."
    limit = 64 - len(prefix)
    core._check_json(payload)

    def qualify(item: dict, kind: str) -> str:
        if "id" not in item:
            local = kind[0].upper() + secrets.token_hex(10)
        else:
            value = item["id"]
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]+", value):
                raise core.ThalirisError("CONTINUITY_INVALID", f"invalid {kind} id")
            local = value.removeprefix(prefix)
        if len(local) > limit:
            # Hash the whole local name, so retries collide as before and
            # pre-qualification never changes the stored identity.
            local = "h" + hashlib.sha256(local.encode("ascii")).hexdigest()[:limit - 1]
        return prefix + local

    result = {**payload, "id": qualify(payload, "observation")}
    sources = payload.get("sources")
    if not isinstance(sources, list) or not sources:
        return result
    names = {}
    stored = set()
    projected = []
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("invalid source reference")
        identifier = qualify(source, "source")
        if identifier in stored or identifier == result["id"]:
            raise core.ThalirisError("CONTINUITY_ID_COLLISION", "duplicate local evidence id",
                                    details={"id": identifier})
        stored.add(identifier)
        if "id" in source:
            names[source["id"]] = identifier
        elif "source_refs" in payload:
            raise ValueError("omit source_refs to cite all embedded sources or give each source an id")
        projected.append({**source, "id": identifier})

    # Resolve only after all names are known, including forward references.
    for item in [result, *projected]:
        refs = item.get("source_refs")
        if isinstance(refs, list) and all(isinstance(ref, str) for ref in refs):
            if existing_sources and any(ref in names and ref in existing_sources for ref in refs):
                raise core.ThalirisError("CONTINUITY_ID_COLLISION", "ambiguous local and existing source id")
            item["source_refs"] = [names.get(ref, ref) for ref in refs]
            # Core checks nested references on state write. Catch these
            # before an invalid projection can enter the recovery inbox.
            if item is not result and existing_sources is not None and any(
                    ref not in stored and ref not in existing_sources for ref in item["source_refs"]):
                raise core.ThalirisError("CONTINUITY_REFERENCE_INVALID", "unknown embedded source reference")
    result.setdefault("source_refs", [source["id"] for source in projected])
    result["sources"] = projected
    return result


def _evidence_actor(root: Path, task: dict, ledger: dict, role: str | None, handoff_id: str | None,
                    agent_id_hash: str | None, controller_session_id_hash: str | None,
                    purpose: str) -> tuple[str, dict | None]:
    actor = semantic_role(role) if role is not None else None
    if controller_session_id_hash is not None:
        if (actor not in (None, "controller") or agent_id_hash is not None
                or (actor is None and handoff_id is not None)):
            raise core.ThalirisError("THALIRIS_EVIDENCE_PRODUCER_CONFLICT", f"{purpose}: conflicting Controller and child identity")
        require_controller_owner(root, task["task_id"], controller_session_id_hash, purpose)
        return "controller", None
    if actor == "controller":
        # The caller checks ownership for local Controller evidence. Keep
        # the historical handoff import interface and refuse mixed identities.
        if agent_id_hash is not None:
            raise core.ThalirisError("THALIRIS_EVIDENCE_PRODUCER_CONFLICT", f"{purpose}: child identity cannot be used as Controller")
        return actor, None
    if isinstance(handoff_id, str) and isinstance(agent_id_hash, str) and re.fullmatch(r"[0-9a-f]{64}", agent_id_hash):
        native_roles = lifecycle._native_agent_roles()
        matches = [child for child in ledger["children"] if isinstance(child, dict)
                   and child.get("handoff_id") == handoff_id and child.get("agent_id_hash") == agent_id_hash
                   and child.get("role") in roles.role_choices() and child.get("role") != "controller"
                   and native_roles.get(child.get("agent_type")) == child.get("role")
                   and child.get("managed") is True and child.get("handoff_bound") is True
                   and child.get("management_disposition") != "ABANDONED_DEPENDENCY"
                   and not child.get("native_status_conflict") and not lifecycle._native_execution_terminal(child)
                   and lifecycle._parent_binding_matches(ledger, child, require_live=False)]
        if (len(matches) == 1 and not lifecycle._session_fenced(root, matches[0].get("session_id_hash"))
                and agent_id_hash not in lifecycle._read_abandoned_agent_hashes(root)):
            child = matches[0]
            if actor is not None and actor != child["role"]:
                raise core.ThalirisError("THALIRIS_EVIDENCE_PRODUCER_CONFLICT",
                                        f"{purpose} requires exact live native handoff producer. The supplied role differs from the bound role.",
                                        details={"supplied_role": actor, "bound_role": child["role"]})
            return child["role"], child
    raise core.ThalirisError("THALIRIS_EVIDENCE_IDENTITY_UNKNOWN", f"{purpose} requires exact live native handoff producer",
                            recovery=lifecycle.EVIDENCE_INVOCATION,
                            details={"identity": "UNKNOWN"})


def _shorthand_observation(root: Path, task: dict, handoff_id: str, text: str,
                           source_path: str | None, source_command: str | None, uncertainty: str | None) -> dict:
    if not text.strip() or (source_path is None) == (source_command is None):
        raise ValueError("--text requires a nonempty finding and exactly one of --source-path or --source-command")
    kind, locator = ("local", source_path) if source_path is not None else ("command", source_command)
    if not locator.strip() or len(locator) > 4096:
        raise ValueError("the evidence source locator must contain 1-4096 characters")
    if uncertainty is not None:
        if not uncertainty.strip():
            raise ValueError("--uncertainty must contain text when supplied")
        text += "\n\nUncertainty: " + uncertainty

    source_id = "S" + hashlib.sha256(f"{kind}\0{locator}".encode("utf-8")).hexdigest()[:20]
    qualified_source = f"{handoff_id}.{source_id}"
    known = core._task_object_ids(task)
    identifier = "O" + secrets.token_hex(10)
    while f"{handoff_id}.{identifier}" in known:
        identifier = "O" + secrets.token_hex(10)
    if qualified_source in known:
        existing = core.task_get(root, qualified_source)
        if (existing["object_type"] != "source" or existing["object"].get("kind") != kind
                or existing["object"].get("locator") != locator):
            raise core.ThalirisError("CONTINUITY_ID_COLLISION", "the generated evidence source ID is already bound to another object",
                                    details={"id": qualified_source})
        return {"id": identifier, "text": text, "source_refs": [qualified_source]}
    return {"id": identifier, "text": text, "source_refs": [source_id],
            "sources": [{"id": source_id, "kind": kind, "locator": locator,
                         "summary": "Selected evidence file" if kind == "local" else "Selected evidence command"}]}


def _self_contained_sources(body: dict) -> bool:
    refs, sources = body.get("source_refs"), body.get("sources")
    if not isinstance(refs, list) or not refs or not isinstance(sources, list):
        return False
    if any(not isinstance(source, dict) or not isinstance(source.get("id"), str) for source in sources):
        return False
    embedded = {source["id"] for source in sources}
    references = [refs, *(source.get("source_refs", []) for source in sources)]
    return all(isinstance(group, list) and all(isinstance(ref, str) and ref in embedded for ref in group)
               for group in references)


def task_observe(root: Path, role: str | None, handoff_id: str | None, agent_id_hash: str | None,
                 input_file: str | None = None, observation_json: str | None = None,
                 *, controller_session_id_hash: str | None = None, observation_text: str | None = None,
                 source_path: str | None = None, source_command: str | None = None, uncertainty: str | None = None,
                 base_dir: str | None = None) -> dict:
    """Persist one selected observation without rewriting caller-owned input."""
    from thaliris import recovery
    if sum(value is not None for value in (input_file, observation_json, observation_text)) != 1:
        raise ValueError("task-observe requires exactly one of --input, --observation-json or --text")
    if observation_text is None and any(value is not None for value in (source_path, source_command, uncertainty)):
        raise ValueError("--source-path, --source-command and --uncertainty require --text")
    # A pipe can block indefinitely. Bind the input to a producer and
    # validate the current task under the lock only after it has arrived.
    input_body = core._read_input(input_file) if input_file is not None else None
    with task_authority._lock(root):
        anchor = task_authority.check(root)
        task = core._load_state(root, active=True)
        path = lifecycle._lifecycle_path(root, task["task_id"])
        ledger = lifecycle._load_lifecycle(path, task["task_id"])
        actor, child = _evidence_actor(root, task, ledger, role, handoff_id, agent_id_hash,
                                       controller_session_id_hash, "observation")
        if observation_text is not None:
            if child is None:
                raise ValueError("--text requires a bound native handoff; Controller observations use JSON")
            body = _shorthand_observation(root, task, child["handoff_id"], observation_text, source_path, source_command, uncertainty)
        elif observation_json is not None:
            from . import observation_transport
            body = observation_transport.decode(observation_json)
            if not isinstance(body, dict):
                raise ValueError("observation JSON must be an object")
        else:
            body = input_body
        if not isinstance(body, dict):
            raise ValueError("observation must be an object")
        raw_body = dict(body)
        if base_dir is not None and "base_dir" not in raw_body:
            raw_body["base_dir"] = base_dir
        if actor == "controller" and handoff_id is None and controller_session_id_hash is None:
            require_controller_owner(root, task["task_id"], None, "Controller local observation")
        body = recovery.normalize_observation(root, body, base_dir)
        return _append_bound_observation(root, task, path, ledger, anchor, actor, child, handoff_id, body, raw_body)


def _append_bound_observation(root: Path, task: dict, path: Path, ledger: dict, anchor: dict | None, actor: str,
                              child: dict | None, handoff_id: str | None, body: dict, raw_body: dict) -> dict:
    from thaliris import recovery

    if not isinstance(body, dict):
        raise ValueError("observation must be an object")
    body = dict(body)
    if not isinstance(raw_body, dict):
        raise ValueError("raw observation must be an object")
    raw_body = dict(raw_body)
    if {"native_status", "native_status_conflict"} & set(body):
        raise ValueError("observation native execution status is assigned by the adapter")
    if actor == "controller" and handoff_id is None:
        if anchor is None or anchor["task_id"] != task["task_id"]:
            raise ValueError("Controller local observation requires the unfenced owning Controller and current task authority")
        if {"provenance", "handoff_id", "native_actor", "submitted_by", "producer", "task_id"} & body.keys():
            raise ValueError("Controller local observation provenance is assigned by the adapter; omit handoff and native identity fields")
        revision = body.pop("base_revision", None)
        if type(revision) is not int:
            raise core.ThalirisError("CONTROLLER_OBSERVATION_REVISION_REQUIRED", "Controller local observation requires base_revision",
                                    recovery="read task-status, then include its current revision as base_revision in the local fact payload")
        _check_independent_append_revision(root, task, ledger, revision, independent=_self_contained_sources(body))
        body.update(provenance="controller-local", handoff_id=None)
        trial = copy.deepcopy(task)
        core._append_continuity_state(trial, "controller", copy.deepcopy(body), "observations")
        inbox_ref = recovery.inbox_append(root, task["task_id"], "observation", None,
                                          {"body": raw_body, "projection": body})
        try:
            appended = core._append_continuity_state(task, "controller", body, "observations")
            lifecycle._write_evidence_reservation(root, task, path, None)
        except core.ThalirisError as exc:
            if exc.details is None:
                exc.details = {}
            exc.details["inbox_ref"] = inbox_ref
            raise
        lifecycle._best_effort_record(recovery.inbox_projected, root, task["task_id"], inbox_ref)
        return core.task_write_response(task, ["evidence_continuity"], appended=appended)
    if "provenance" in body:
        raise ValueError("native handoff observations cannot claim Controller local provenance")
    if actor == "controller":
        matches = [child for child in ledger["children"] if isinstance(child, dict)
                   and child.get("handoff_id") == handoff_id and child.get("managed") is True
                   and child.get("handoff_bound") is True]
        if handoff_id is None or len(matches) != 1:
            raise ValueError("Controller import requires one exact historical native handoff")
        child = matches[0]
        if (not isinstance(child.get("agent_id_hash"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", child["agent_id_hash"])):
            raise ValueError("Controller import requires the exact native handoff identity")
        submitted_by = "controller"
        native_status = child.get("native_terminal_status")
        body["native_status"] = native_status if isinstance(native_status, str) and native_status else "UNKNOWN"
        body["native_status_conflict"] = child.get("native_status_conflict") is True
    else:
        submitted_by = None
    agent_id_hash = child["agent_id_hash"]
    handoff = _selected_handoff(root, handoff_id)
    if handoff.get("producer") != "handoff:" + handoff_id:
        raise ValueError("registered handoff producer must preserve the exact native handoff")
    for key, selected in (("handoff_id", handoff_id), ("candidate", handoff["candidate"]), ("requirement_refs", handoff["requirement_refs"])):
        if key in body and body[key] != selected:
            raise ValueError("observation differs from selected native handoff: " + key)
        body[key] = selected
    if "native_actor" in body and body["native_actor"] != agent_id_hash:
        raise ValueError("observation native actor conflict")
    if "submitted_by" in body:
        raise ValueError("observation submitter is assigned by the adapter")
    body["native_actor"] = agent_id_hash
    if submitted_by is not None:
        body["submitted_by"] = submitted_by
    if submitted_by is None:
        # Sibling children choose ids independently (every child may report
        # "O1"); the handoff id makes each one task-unique.
        body = namespaced_observation(handoff_id, body, existing_sources=core._known_ids(task, "evidence_refs"))
    seal_child_append = submitted_by is None and anchor is not None
    base = _child_observation_interval(root, task, ledger) if seal_child_append else task["revision"]
    trial = copy.deepcopy(task)
    core._append_continuity_state(trial, handoff["producer"], copy.deepcopy(body), "observations")
    inbox_ref = recovery.inbox_append(root, task["task_id"], "observation", handoff_id,
                                     {"body": raw_body, "projection": body})

    def seal_interval() -> None:
        ledger["child_observation_interval"] = {"base_revision": base, "through_revision": task["revision"],
                                                "state_sha256": task_authority.digest(core._state_path(root))}

    try:
        appended = core._append_continuity_state(task, handoff["producer"], body, "observations")
        lifecycle._write_evidence_reservation(root, task, path, ledger if seal_child_append else None,
                                              after_state_write=seal_interval if seal_child_append else None)
    except core.ThalirisError as exc:
        if exc.details is not None:
            exc.details["inbox_ref"] = inbox_ref
        raise
    lifecycle._best_effort_record(recovery.inbox_projected, root, task["task_id"], inbox_ref)
    if submitted_by is not None:
        return core.task_write_response(task, ["evidence_continuity"], appended=appended)
    return {**core._task_ack(task, ["evidence_continuity"]), "appended": appended}


def task_fulfillment(root: Path, entry: dict, expected_sha256: str | None, controller_session_id_hash: str | None) -> dict:
    from thaliris import fulfillment

    with task_authority._lock(root):
        anchor = task_authority.check(root)
        state = core._load_state(root, active=True)
        require_controller_owner(root, state["task_id"], controller_session_id_hash, "fulfillment disposition")
        if anchor is None or anchor["task_id"] != state["task_id"]:
            raise ValueError("fulfillment disposition requires active Controller-asserted human authority")
        return {"ok": True, "entry": fulfillment.record(root, entry, expected_sha256)}


def task_recovery(root: Path, controller_session_id_hash: str | None, *, inbox_ref: str | None = None,
                  predecessor: bool = False, usage: bool = False) -> dict:
    """Retrieve exact recovery material for the owning Controller on demand."""
    from thaliris import recovery

    if usage:
        from .usage_projection import task_usage
        if inbox_ref is not None or predecessor:
            raise ValueError("Use --usage on the current task without an Inbox or predecessor selection.")
        with task_authority._lock(root):
            task_authority.check(root, enforce_execution_constraint=False)
            state = core._load_state(root, active=True)
            task_id = state["task_id"]
            require_controller_owner(root, task_id, controller_session_id_hash, "recovery evidence")
            ledger = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task_id), task_id)
        return {"ok": True, "task_id": task_id, "revision": state["revision"],
                "usage": task_usage(lifecycle._host_home_path(), state, ledger, detail=True)}
    with task_authority._lock(root):
        anchor = task_authority.check(root, enforce_execution_constraint=False)
        state = core._load_state(root, active=True)
        task_id = state["task_id"]
        require_controller_owner(root, task_id, controller_session_id_hash, "recovery evidence")
        continuation = recovery.continuation_link(root, state)
        if predecessor:
            if continuation is None:
                raise ValueError("the current task has no capacity continuation")
            task_id = continuation["predecessor"]["task_id"]
            if inbox_ref is not None and inbox_ref not in continuation["unresolved"]["inbox_refs"]:
                raise ValueError("the selected predecessor Inbox receipt is outside the continuation")
        if inbox_ref is not None:
            return {"ok": True, "receipt": recovery.inbox_get(root, task_id, inbox_ref)}
        if predecessor:
            return {"ok": True, "continuation": continuation}
        from . import dispatch
        ledger = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task_id), task_id) if anchor is not None else {}
        dependencies = lifecycle.dependency_recovery(root, state, ledger) if ledger else None
        exceptional = lifecycle._exceptional_handoffs(ledger)
        exceptional_view = {}
        if exceptional:
            rows = []
            for row in exceptional[-lifecycle._PACKET_LIST_MAX:]:
                try:
                    registered = core._handoff(state, row["handoff_id"], rehydrate=False)
                except core.ThalirisError as exc:
                    if exc.code not in {errors.HANDOFF_NOT_FOUND, errors.TASK_ARCHIVE_UNAVAILABLE}:
                        raise
                    registered = {}
                rows.append({"handoff_id": row["handoff_id"], "role": row.get("role"), "work": row.get("work"),
                             "candidate": registered.get("candidate"), "requirement_refs": registered.get("requirement_refs"),
                             "outcome": "terminal_conflict" if row.get("native_status_conflict") else row["native_terminal_status"]})
            exceptional_view = {"exceptional_handoffs": {"total": len(exceptional), "handoffs": rows}}
        from . import xhost
        packages = dispatch.recovery(ledger)
        for package in [packages.get("next_dispatch", {}), *packages.get("dispatch_retries", [])]:
            if "external" in package:
                package["relay_command"] = xhost.relay_command(root, task_id, package["external"]["handoff_id"])
        # On-demand recovery after a relay finishes or a direct call loses its
        # tool output. Keep the answer out of the recovery packet.
        external = [item for item in state.get("evidence_continuity", {}).get("handoffs", [])
                    if item.get("executor_host") in xhost.PROVIDERS]
        if external:
            packages["external_handoffs"] = [
                {"handoff_id": item["id"], "provider": item["executor_host"], "candidate": item["candidate"],
                 "run_state": item["run_state"], "model": (item.get("usage") or {}).get("model")}
                for index, item in enumerate(external) if item["run_state"] in core.FOREIGN_LIVE_RUN_STATES
                or index >= len(external) - lifecycle._PACKET_LIST_MAX]
        return {"ok": True, "task_id": task_id, "revision": state["revision"],
                **packages,
                **({"native_dependencies": dependencies} if dependencies else {}),
                **exceptional_view,
                "state_sha256": task_authority.digest(core._state_path(root)), "inbox_refs": recovery.inbox_pending(root, task_id),
                "has_predecessor": continuation is not None}


def document_maintain(root: Path, role: str, base_revision: int, input_file: str, handoff_id: str | None = None) -> dict:
    actor = semantic_role(role)
    if actor == "controller":
        return core.document_maintain(root, actor, base_revision, input_file)
    if actor != "curator" or handoff_id is None:
        raise ValueError("durable maintenance requires Controller or exactly selected Curator handoff")
    handoff = _selected_handoff(root, handoff_id)
    body = core._read_input(input_file)
    paths = []
    for key in ("writes", "deletes"):
        entries = body.get(key, [])
        if not isinstance(entries, list):
            raise ValueError("Curator maintenance entries must be lists")
        for item in entries:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                raise ValueError("Curator maintenance requires explicit selected document paths")
            paths.append(item["path"])
    index_update = body.get("index_update")
    if index_update is not None:
        if not isinstance(index_update, dict) or not isinstance(index_update.get("path"), str):
            raise ValueError("Curator INDEX replacement requires an explicit selected path")
        paths.append(index_update["path"])
    if not paths or not set(paths) <= set(handoff.get("durable_paths", [])):
        raise ValueError("Curator maintenance exceeds Controller-selected durable paths")
    with tempfile.TemporaryDirectory(prefix="thaliris-maintenance-") as directory:
        snapshot = Path(directory) / "maintenance.json"
        snapshot.write_text(json.dumps(body), encoding="utf-8")
        return core.document_maintain(root, actor, base_revision, str(snapshot))


def task_verify(root: Path, role: str | None, check_id: str, handoff_id: str | None = None, agent_id_hash: str | None = None,
                *, base_revision: int | None = None, controller_session_id_hash: str | None = None) -> dict[str, object]:
    """Run one declared check as the Controller or as an exact live handoff producer.

    Core runs the Controller-declared argv outside the task lock. Because that
    can take minutes, the result is appended in a second adapter transaction
    that re-checks the authority anchor and the actor binding, writes the state
    and checkpoints the anchor together: a ledger edit made during the run is
    refused as an authority conflict instead of being anchored. The result
    grants nothing; it only stops the gate withholding while it stays fresh.
    """
    from . import task_authority
    root = core._repo_root(root)

    def admitted() -> tuple[dict, str]:
        task_authority.check(root)
        state = core._load_state(root, active=True)
        ledger = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, state["task_id"]), state["task_id"])
        actor, child = _evidence_actor(root, state, ledger, role, handoff_id, agent_id_hash,
                                       controller_session_id_hash, "verification")
        if actor == "controller":
            if handoff_id is not None:
                raise ValueError("Controller verification takes no handoff or native actor")
            if controller_session_id_hash is None:
                require_controller_owner(root, state["task_id"], None, "verification")
        if base_revision is not None:
            core.check_revision(state, base_revision)
        return state, "handoff:" + child["handoff_id"] if child is not None else actor

    with task_authority._lock(root):
        state, actor = admitted()
        declaration = copy.deepcopy(core._declared_check(state, check_id))
    run = core._run_declared_check(root, declaration)
    with task_authority._lock(root):
        current, current_actor = admitted()
        if (current["task_id"] != state["task_id"] or current_actor != actor
                or core._declared_check(current, check_id) != declaration):
            raise core.ThalirisError("THALIRIS_CHECK_ADMISSION_CHANGED", "verification task, producer or check declaration changed during execution")
        state = current
        result, mechanical = core.record_check_run(root, state, actor, run)
        lifecycle._write_evidence_reservation(root, state, lifecycle._lifecycle_path(root, state["task_id"]), None)
        standing = next(entry for entry in core.verification_view(root, state, tree=str(run["tree_identity"]))["checks"]
                        if entry["id"] == declaration["id"])
    changed = ["verification_results"] + (["evidence_continuity"] if mechanical else [])
    response = core.task_write_response(state, changed) if actor == "controller" else core._task_ack(state, changed)
    response["result"] = {
        **{key: result[key] for key in ("id", "check_id", "run", "outcome", "exit_code", "duration_ms", "tree_identity",
                                        "files_changed_during_run", "output_tail", "output_bytes")},
        "tree_changed_during_run": result["tree_identity"] != result["tree_identity_before"],
        "status": standing["status"], "fresh": standing["status"] in ("green", "red"),
    }
    if "reason" in standing:
        response["result"]["reason"] = standing["reason"]
    if mechanical:
        response["mechanical_observations"] = mechanical
    return response


class _CheckpointFailed(core.ThalirisError):
    """The Core receipt is valid even if authority publication failed."""

    def __init__(self, cause: Exception, receipt: dict):
        super().__init__("TASK_AUTHORITY_CHECKPOINT_FAILED", str(cause), recovery=(
            "Core recorded the write. Do not replay it. Inspect task-status for this task and reconcile "
            "authority before proceeding. Authority recovery can restore an earlier snapshot."))
        # The outer command failed even if the Core receipt reports success.
        self.receipt = {k: v for k, v in receipt.items() if k != "ok"}

    def to_dict(self) -> dict:
        return {**self.receipt, **super().to_dict()}


def checkpoint_committed(root: Path, receipt: dict) -> None:
    try:
        task_authority.checkpoint(root)
    except Exception as exc:
        raise _CheckpointFailed(exc, receipt) from exc


def task_close(root: Path, base_revision: int, *, override_reason: str | None = None,
               expected_task_id: str | None = None, controller_session_id_hash: str | None = None,
               usage: bool | str = False) -> dict[str, object]:
    root = core._repo_root(root)
    # Closing dispatches nothing, so an unsatisfied frozen execution
    # constraint does not block it; every integrity check still runs.
    with task_authority.checked_transaction(root, enforce_execution_constraint=False):
        if expected_task_id is not None and core.selected_task(root) != expected_task_id:
            raise core.ThalirisError("TASK_IDENTITY_CONFLICT", "close task differs from the selected task",
                                     details={"expected_task_id": expected_task_id, "task_id": core.selected_task(root)})
        state = core.task_state(root)
        task_id = str(state["task_id"])
        if expected_task_id is not None or usage:
            require_controller_owner(root, task_id, controller_session_id_hash, "task-close")
        diagnostic = lifecycle.native_execution_diagnostic(root)
        if not diagnostic["closed"]:
            raise core.ThalirisError(
                "TASK_NATIVE_EXECUTION_RISK", "task-close requires resolved native execution risk",
                recovery="inspect the listed exact blockers; observe supported native terminal evidence, or explicitly decide a dependency disposition using its selector and current CAS values; disposal leaves native execution UNKNOWN",
                details={**diagnostic, "base_revision": state["revision"],
                         "product_acceptance": "CONTROLLER_DECISION"})
        # Snapshot reporting inputs under the same lock, before committing DONE.
        ledger = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task_id), task_id)
        # Only the Controller's recorded reason lifts a withheld verification gate.
        result = core.task_close(root, base_revision, expected_task_id=task_id, override_reason=override_reason,
                                 actor="controller")
        if ledger.get("dependency_dispositions"):
            result.update(task_disposition="CLOSED_BY_CONTROLLER", native_execution="UNKNOWN",
                          death_proof="UNKNOWN", writing_risk="UNKNOWN",
                          closure_basis="DEPENDENCY_DISPOSITION_WITHOUT_NATIVE_TERMINATION")
        checkpoint_committed(root, result)
    if usage or ledger.get("owner_session_id_hash"):
        try:
            from .usage_projection import task_usage, usage_view
            report = task_usage(lifecycle._host_home_path(), state, ledger, detail=bool(usage))
            result["native_usage"] = usage_view(report, roles=usage == "roles") if usage else report
        except Exception:  # Reporting cannot invalidate a committed close.
            result["native_usage"] = {"coverage": "unknown"}
    return result


def audit_hook(root: Path, event: str, payload: object, managed_hook_abi: str | None = None) -> str:
    # Tool capacity cannot choose event/dependency waiting policy or override
    # higher-level duration limits. Preserve the caller's native wait arguments;
    # lifecycle admission, isolation and completion checks remain authoritative.
    return handle_hook(root, event, payload, managed_hook_abi)


def doctor(root: Path) -> dict[str, object]:
    from .doctor import lifecycle_documents, report
    root = core._repo_root(root)
    result = {}
    home = _codex_home()
    result["host_hook_trust"] = host_hook_trust_state(home)
    manifest = home / runtime_identity.MANIFEST_NAME
    runtime_drift = (runtime_identity.diagnose_manifest(manifest.read_bytes())
                     if manifest.is_file() and not manifest.is_symlink()
                     else {"status": "UNKNOWN", "execution_assurance": "UNKNOWN", "error": "installed manifest unavailable"})
    definitions = []
    for name, expected in ((HOST_HOOK_SCRIPT_NAME, host_hook_script_bytes()),
                           (host_preflight.NAME, host_preflight.script_bytes())):
        path = home / name
        actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() and not path.is_symlink() else "UNKNOWN"
        wanted = hashlib.sha256(expected).hexdigest()
        definitions.append({"surface": "hook", "path": name, "expected": wanted, "actual": actual,
                            "status": "MATCH" if actual == wanted else "UNKNOWN" if actual == "UNKNOWN" else "CHANGED"})
    profiles = []
    try:
        execution_constraint = _installed_execution_constraint()
    except ValueError as exc:
        if str(exc) != "EXECUTION_PROFILE_CONSTRAINT_MISMATCH":
            raise
        execution_constraint = "incoherent"
    expected_constraint = execution_constraint if execution_constraint in roles.EXECUTION_CONSTRAINTS else None
    owned_profiles = receipt_owned_profiles(home)
    for name, profile in roles.agent_profiles(expected_constraint).items():
        path = home / "agents" / name
        actual = path.read_bytes() if path.is_file() and not path.is_symlink() else None
        expected = _render_profile(name, profile)
        profiles.append({"surface": "profile", "path": name,
                         "ownership": _agent_profile_state(actual, name, expected_constraint, owned=owned_profiles) if actual is not None else "missing",
                         "expected": hashlib.sha256(expected).hexdigest(),
                         "actual": hashlib.sha256(actual).hexdigest() if actual is not None else "UNKNOWN"})
    result["drift_evidence"] = {"installed_runtime": runtime_drift, "hook_definitions": definitions,
                                "profile_definitions": profiles, "ordinary_workspace_work_allowed": True,
                                "user_configuration": "PRESERVE_UNLESS_EXPLICITLY_AUTHORIZED",
                                "cli_version": host_wait_mode().get("version", "UNKNOWN"),
                                "daemon_version": "UNKNOWN", "daemon_control_authority": "UNKNOWN",
                                "controller_actor_assurance": lifecycle._controller_actor_assurance({}),
                                "host_topology": "UNKNOWN",
                                "decision": "CONTROLLER_REPAIR_RESTORE_OR_ACCEPT_WITHIN_USER_AUTHORIZATION"}
    registry_path = root / "docs" / "thaliris-role-registry.md"
    registry_state = (
        _role_registry_state(registry_path.read_bytes())
        if registry_path.is_file()
        else "missing"
    )
    result["role_registry"] = {
        "roles": list(_role_choices()),
        "installed_execution_constraint": execution_constraint,
        "native_profiles": sorted(roles.native_profile_names()),
        "host_profile_definition_present": _host_profile_definition_present(),
        "project_local_profile_files_present": _project_local_profile_files_present(root),
        "host_role_catalog_status": lifecycle.HOST_ROLE_CATALOG_UNKNOWN,
        "profile_inventory": role_profile_inventory(root),
        "generated_role_document": "CURRENT" if registry_state == "current" else "MISSING_OR_USER"
        if registry_state != "missing" else "MISSING",
    }
    result["durable_index_integrity"] = core.durable_index_check(root)
    result["managed_task_state"] = lifecycle.managed_task_state(root)[0]
    latest = None
    by_tool = {}
    invalid_metrics = set()
    events: set[str] = set()
    pretool_tools: set[str] = set()
    host_tool_names: set[str] = set()
    hook_shape_gaps: list[dict[str, object]] = []
    unattributed_gaps: list[dict[str, object]] = []
    stale_gaps = 0
    # Raw binary attribution is only needed for recorded gaps. Keep its
    # distinct semantics for launchers and binaries without readable schemas.
    gap_stamp = lru_cache(maxsize=1)(lifecycle._host_binary_stamp)
    compatible_profile_observed = False
    orchestration = {
        "wait_calls": 0,
        "wait_timeouts": 0,
        "list_agents_calls": 0,
        **{
            binding.orchestration_metric: 0
            for binding in roles.iter_codex_bindings()
            if binding.orchestration_metric is not None
        },
    }

    def observe(runtime: dict, current: bool) -> None:
        nonlocal stale_gaps, compatible_profile_observed, latest
        samples = runtime.get("execution_observations") if current else None
        if current and isinstance(runtime.get("events_observed"), dict):
            events.update(name for name, observed in runtime["events_observed"].items() if observed is True)
        if current and isinstance(runtime.get("pretool_tools_observed"), list):
            pretool_tools.update(tool for tool in runtime["pretool_tools_observed"] if isinstance(tool, str))
        if current and isinstance(runtime.get("tool_names_observed"), list):
            host_tool_names.update(tool for tool in runtime["tool_names_observed"] if isinstance(tool, str))
        if current and isinstance(runtime.get("collaboration_tool_names_observed"), list):
            host_tool_names.update(tool for tool in runtime["collaboration_tool_names_observed"] if isinstance(tool, str))
        if isinstance(runtime.get("host_hook_shape"), list):
            for gap in runtime["host_hook_shape"]:
                if not isinstance(gap, dict) or gap in hook_shape_gaps:
                    continue
                # Only gaps stamped with the currently resolved Host binary are
                # current; others came from another (or an unidentified) binary.
                gap_binary = gap_stamp()
                if gap_binary != "UNKNOWN" and gap.get("host_binary_sha256") == gap_binary:
                    if len(hook_shape_gaps) < 16:
                        hook_shape_gaps.append(gap)
                elif gap_binary == "UNKNOWN" and gap.get("host_binary_sha256") in (None, "UNKNOWN"):
                    # Neither side can name a binary (a .cmd launcher, or no Host
                    # found): list the gap instead of hiding it as "not current".
                    marked = {**gap, "attribution": "UNATTRIBUTED"}
                    if len(unattributed_gaps) < 16 and marked not in unattributed_gaps:
                        unattributed_gaps.append(marked)
                else:
                    stale_gaps += 1
        if current and isinstance(runtime.get("subagent_start_agent_types"), list):
            compatible_profile_observed = compatible_profile_observed or any(
                isinstance(value, str) and value in roles.native_profile_names()
                for value in runtime["subagent_start_agent_types"]
            )
        if isinstance(samples, list):
            for item in samples:
                if not isinstance(item, dict):
                    continue
                try:
                    order = (int(item.get("observed_at_ns", runtime.get("observed_at_ns", 0))),
                             int(runtime.get("observation_sequence", 0)))
                except (TypeError, ValueError, OverflowError):
                    continue
                # Preserve the former max and stable-sort tie rules respectively.
                if latest is None or order > latest[0]:
                    latest = (order, item)
                tool = item.get("tool")
                if isinstance(tool, str) and (tool not in by_tool or order >= by_tool[tool][0]):
                    by_tool[tool] = (order, item)
        metrics = runtime.get("orchestration_metrics") if current else None
        if isinstance(metrics, dict):
            for key, source in (("wait_calls", "wait_agent_calls"), ("wait_timeouts", "wait_timeouts"),
                                ("list_agents_calls", "list_agents_calls")):
                try:
                    orchestration[key] += int(metrics.get(source, 0))
                except (TypeError, ValueError, OverflowError):
                    invalid_metrics.add(key)

    evidence = lifecycle.runtime_evidence(root, observe)
    latest_item = latest[1] if latest is not None else None
    tool_schemas = {tool: sample for tool, (_, sample) in by_tool.items()}
    lifecycle_start = lifecycle_stop = lifecycle_bound = False
    terminal_scopes: set[str] = set()
    identity_sources: set[str] = set()
    routing_counts = {field: {status: 0 for status in ("MATCH", "MISMATCH", "INVALID", "UNKNOWN")}
                      for field in ("model", "reasoningEffort")}
    child_started = False
    for raw, started in lifecycle_documents(root):
        child_started |= started
        try:
            lifecycle_state = lifecycle.migrate_lifecycle_state(raw)
        except ValueError:
            continue
        if not lifecycle.lifecycle_stamp_compatible(lifecycle_state):
            continue
        routing_rows = lifecycle_state.get("native_routing_observations")
        for observation in routing_rows if isinstance(routing_rows, list) else ():
            routing = observation.get("routing") if isinstance(observation, dict) else None
            if isinstance(routing, dict):
                for field, counts in routing_counts.items():
                    fact = routing.get(field)
                    status = fact.get("status") if isinstance(fact, dict) else None
                    if isinstance(status, str) and status in counts:
                        counts[status] += 1
        children = lifecycle_state.get("children")
        if not isinstance(children, list):
            continue
        for child in children:
            if isinstance(child, dict):
                bound = (child.get("managed") is True and child.get("handoff_bound") is True
                    and isinstance(child.get("handoff_id"), str))
                lifecycle_bound = lifecycle_bound or bound
                if bound and isinstance(child.get("native_identity_source"), str):
                    identity_sources.add(child["native_identity_source"])
                lifecycle_stop = lifecycle_stop or isinstance(child.get("stop_observed"), int)
                if lifecycle._native_execution_terminal(child) and not child.get("native_status_conflict"):
                    source = child.get("native_terminal_source")
                    if source in ("list_agents", "wait_agent", "interrupt_agent", "close_agent"):
                        terminal_scopes.add("legacy_thread_snapshot")
                    elif (bound and source == "task_complete" and child["native_terminal_status"] == "completed"
                          and child.get("native_status_identity_scope") == "exact_turn"):
                        terminal_scopes.add("exact_turn")
            if isinstance(child, dict) and isinstance(child.get("started"), int):
                lifecycle_start = True
                binding = roles.get_codex_binding(child.get("role")) if isinstance(child.get("role"), str) else None
                metric = binding.orchestration_metric if binding is not None else None
                if metric is not None:
                    orchestration[metric] += 1
    result = {**report(root, evidence=evidence, child_started=child_started), **result}
    health = result["lifecycle_hooks"]
    result["verification_attestation"] = {
        "host_hook_registration_present": health["hooks_configured"],
        # Stored observations are intentionally useful diagnostics, but they
        # cannot prove that the session asking for this doctor report loaded
        # the current Host hook registration.
        "current_session_observed": "UNKNOWN",
        "task_start_attestation": "CURRENT_SESSION_REQUIRED",
        "adapter_protocol_current": "YES" if events or latest is not None else "UNKNOWN",
        "verification_shell_surface": "Bash",
        "verification_terminal_status": "UNAVAILABLE",
        "observed_outcome": latest_item.get("outcome") if latest_item is not None else "UNKNOWN",
        "hook_trust": "UNKNOWN",
        "detail": "No version-pinned terminal-status attestation is recorded; no automatic PASSED attestation is emitted.",
    }
    result["managed_readiness"] = {
        "CORE_READY": "YES",
        "HOST_HOOK_REGISTRATION_PRESENT": health["hooks_configured"],
        "CODEX_RUNTIME_OBSERVED": health["runtime_observed"],
        "CURRENT_SESSION_OBSERVED": "UNKNOWN",
        "TASK_START_ATTESTATION": "CURRENT_SESSION_REQUIRED",
        "CODEX_MANAGED_READY": "UNKNOWN",
        "spawn_pretool_observed": "YES" if "spawn_agent" in pretool_tools else "UNKNOWN",
        "subagent_start_observed": "YES" if lifecycle_start else "UNKNOWN",
        "subagent_stop_observed": "YES" if lifecycle_stop else "UNKNOWN",
        "explicit_handoff_binding_observed": "YES" if lifecycle_bound else "UNKNOWN",
        "native_dispatch_identity_sources": sorted(identity_sources),
        "CONTROLLER_ACTIVATION_BRIDGE_ACTIVE": "UNKNOWN",
        "HOST_INSTRUCTION_ACTIVE": "UNKNOWN",
        "controller_activation_bridge": "UNKNOWN",
        "NATIVE_CHILD_COMPLETION_REENTERS_ROOT": native_child_completion_reenters_root(),
        "HOST_EXPLICIT_BLOCKING_WAIT": host_explicit_blocking_wait().get("status"),
        "EFFECTIVE_WAIT_MAXIMUM": host_explicit_blocking_wait().get("effective_max_wait_timeout_ms", "UNAVAILABLE"),
        "BLOCKING_WAIT_MODE": "PASS" if selected_continuation_mode(root) == "BLOCKING_WAIT" else "FAIL",
        "selected_continuation_mode": selected_continuation_mode(root),
        **_activation_fields(
            root,
            profile_native_active="UNKNOWN",
            project_layer_activation="UNKNOWN",
            compatible_profile_observed="YES" if compatible_profile_observed else "UNKNOWN",
            host_hook_runtime_observed="YES" if events else "UNKNOWN",
        ),
    }
    # Keep Host registration and project marker disk facts separate from live
    # session observations; neither can stand in for a native hook run, a deny,
    # or a Reviewer sandbox observation.
    host = result.get("host_capability") if isinstance(result.get("host_capability"), dict) else {}
    host.update({
        "hook_runtime_observed": "YES" if events else "UNKNOWN",
        "controller_pretool_observed": "YES" if "PreToolUse" in events else "UNKNOWN",
        "subagent_lifecycle_observed": "YES" if lifecycle_start and lifecycle_stop else "UNKNOWN",
        "hook_hash_match": "YES" if events else host.get("hook_hash_match", "UNKNOWN"),
        "hook_trust_status": "UNKNOWN",
        "controller_deny_observed": "UNKNOWN",
        "controller_side_effect_prevented": "UNKNOWN",
        "reviewer_native_readonly_observed": "UNKNOWN",
        "trusted_runtime_isolation_observed": "UNKNOWN",
        "effective_wait_maximum": host_explicit_blocking_wait().get("effective_max_wait_timeout_ms", "UNAVAILABLE"),
    })
    result["host_capability"] = host
    result["host_hook_shape"] = host_hook_shape(home, observed_tool_names=host_tool_names,
                                                runtime_gaps=hook_shape_gaps)
    result["host_hook_shape"]["runtime_payload_gaps_not_current"] = stale_gaps
    result["host_hook_shape"]["runtime_payload_gaps_unattributed"] = unattributed_gaps
    posttool_schema = "PASS" if any(item.get("native_response_contract") in {"CURRENT_V2", "LEGACY_V1"}
        for tool, item in tool_schemas.items() if tool in lifecycle._COLLABORATION_TOOL_NAMES) else "UNKNOWN"
    result["lifecycle_reconciliation"] = {
        "subagent_stop_path": "PASS" if lifecycle_stop else "UNKNOWN",
        "managed_child_turn_notification_ingress": "UNKNOWN",
        "native_status_identity_scope": "mixed" if len(terminal_scopes) > 1 else next(iter(terminal_scopes), "UNKNOWN"),
        # The pinned source supplies these shapes, but a
        # Host hook must observe a real payload before this is a live PASS.
        "native_terminal_reconciliation": "PASS" if terminal_scopes else ("LIVE_NOT_OBSERVED" if posttool_schema == "PASS" else "UNKNOWN"),
        "PostToolUse_source_schema_support": posttool_schema,
        "PostToolUse_live_host_hook": "PASS" if "PostToolUse" in events else "LIVE_NOT_OBSERVED",
        "tool_response_schemas": tool_schemas,
        "recorded_routing_status_counts": routing_counts,
    }
    result["cost_regression"] = {
        # This Hook surface has no model-turn/token/context counter.  Leaving
        # these unavailable is safer than deriving model cost from wait calls.
        "root_model_activations": "UNAVAILABLE",
        "child_model_activations": "UNAVAILABLE",
        "root_input_tokens": "UNAVAILABLE",
        "child_input_tokens": "UNAVAILABLE",
        "root_context_size_per_activation": "UNAVAILABLE",
        "ROOT_ACTIVATIONS_WITHOUT_NEW_INFORMATION": "UNAVAILABLE",
        "ROOT_MODEL_ACTIVATIONS_PER_CHILD": "UNAVAILABLE",
        **orchestration,
        **{key: "UNKNOWN" for key in invalid_metrics},
    }
    return result
