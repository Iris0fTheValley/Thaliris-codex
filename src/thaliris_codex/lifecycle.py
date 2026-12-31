"""Codex hook adapter for mechanical lifecycle, delivery, and telemetry."""
from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cache
import hashlib
import base64
import json
import os
import ntpath
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import time
import uuid
from typing import Any

from thaliris import core, errors, fulfillment, recovery

from . import roles, runtime_identity, host_preflight, task_authority, diagnostics, write_detection, foreign_session
from . import dispatch, recovery_context, work_prompts

HOOK_COMMAND_PREFIX = "thaliris audit-hook"
HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "SubagentStart", "SubagentStop", "Stop")
CODEX_ADAPTER_PROTOCOL_VERSION = 9
# Protocol versions whose ledger and runtime stamps this code interprets. A
# protocol bump that keeps earlier records interpretable extends this range
# instead of stranding ACTIVE tasks; only a stamp outside it is a conflict.
# The managed hook spec hash is provenance only and never decides this.
MIN_COMPATIBLE_ADAPTER_PROTOCOL_VERSION = 9
SUPPORTED_ADAPTER_PROTOCOLS = range(MIN_COMPATIBLE_ADAPTER_PROTOCOL_VERSION, CODEX_ADAPTER_PROTOCOL_VERSION + 1)
# This literal travels in installed command bytes. An old Host registration
# invoking a newer executable cannot manufacture the current hook ABI.
MANAGED_HOOK_ABI = "thaliris-hook-abi-10"
HOST_HOOK_SCRIPT_NAME = "thaliris-hook.cmd"
HOST_RUN_SCRIPT_NAME = "thaliris-run.cmd"
HOST_PREFLIGHT_SCRIPT_NAME = host_preflight.NAME
PROJECT_ACTIVATION_MARKER = ".codex\\thaliris.json"
# Private adapter lifecycle state. This is deliberately separate from Core
# state/schema and records only bounded native child provenance.
LIFECYCLE_STATE_VERSION = 12
# Oldest ledger version this code can migrate forward. Each entry of
# _LIFECYCLE_MIGRATIONS maps version N to a pure in-memory step producing
# version N + 1; the next checked write persists the result and refreshes the
# anchored lifecycle digest through the normal capture path. Only a version
# newer than LIFECYCLE_STATE_VERSION (written by a newer adapter) is refused.
MIN_READABLE_LIFECYCLE_STATE_VERSION = 12
_LIFECYCLE_MIGRATIONS: dict[int, Any] = {}
MANAGED_HOOKS_DESCRIPTION = "Thaliris managed lifecycle hooks"
MAX_RAW_RECORDS = 64
THALIRIS_EXECUTABLE_ENV = "THALIRIS_EXECUTABLE"
THALIRIS_EXECUTABLE_SHA256_ENV = "THALIRIS_EXECUTABLE_SHA256"
THALIRIS_RUNTIME_SHA256_ENV = "THALIRIS_RUNTIME_SHA256"
# Older pin names remain readable only as a configuration compatibility aid.
CONTEXT_EXECUTABLE_ENV = "THALIRIS_CONTEXT_EXECUTABLE"
CONTEXT_EXECUTABLE_SHA256_ENV = "THALIRIS_CONTEXT_EXECUTABLE_SHA256"
_COLLABORATION_TOOL_NAMES = (
    "spawn_agent",
    "Agent",
    "followup_task",
    "send_input",
    "send_message",
    "list_agents",
    "wait_agent",
    "interrupt_agent",
    "close_agent",
)
_COLLABORATION_TOOL_PATTERN = "(?:" + "|".join(re.escape(name) for name in _COLLABORATION_TOOL_NAMES) + ")"
# Keep legacy spellings observable for diagnostics, but do not confuse them
# with the only current Codex stable shell hook surface.  In particular, an
# ``exec`` payload from another runtime must never reach Core's trusted ingress.
_OBSERVED_EXECUTION_TOOL_NAMES = ("Bash", "Shell", "exec", "exec_command", "command_execution", "functions.exec_command")
_TRUSTED_CODEX_SHELL_TOOL_NAMES = ("Bash",)
_CONTROLLER_EXECUTION_TOOL_NAMES = _OBSERVED_EXECUTION_TOOL_NAMES
_CONTROLLER_EXECUTION_TOOL_PATTERN = "(?:" + "|".join(re.escape(name) for name in _OBSERVED_EXECUTION_TOOL_NAMES) + ")"

def _native_agent_roles() -> dict[str, str]:
    """Return exact generated native identities from the role registry."""
    return roles.native_agent_roles()


def _native_role_names() -> str:
    """Return registry-derived names for mechanical denial diagnostics."""
    names = [
        spec.id.replace("-", " ").title()
        for role in roles.role_choices()
        for spec in (roles.get_role(role),)
        for binding in (roles.get_codex_binding(role),)
        if spec is not None and binding is not None and binding.native_profile is not None
    ]
    if len(names) <= 1:
        return " and ".join(names)
    return ", ".join(names[:-1]) + ", and " + names[-1]


# Compatibility alias for existing adapter callers. Runtime checks use the
# accessor so registry additions do not require lifecycle edits.
_NATIVE_AGENT_ROLES = _native_agent_roles()
_CONTROLLER_MUTATION_TOOL_NAMES = ("apply_patch", "file_change", "functions.apply_patch", "functions.file_change")
_CONTROLLER_MUTATION_TOOL_PATTERN = "(?:" + "|".join(re.escape(name) for name in _CONTROLLER_MUTATION_TOOL_NAMES) + ")"
_CHILD_CONTROL_MUTATION_ACTIONS = frozenset({
    "write", "edit", "update", "replace", "patch", "append", "create", "delete", "remove",
    "move", "rename", "copy",
})
# Codex 0.146 Multi-Agent V2 exposes both dotted names and flattened
# `collaboration<tool>` names to hooks. Keep execution surfaces explicit too:
# a PostToolUse callback is the only possible completion observation.
POST_TOOL_MATCHER = rf"^(?:{_COLLABORATION_TOOL_PATTERN}|(?:[A-Za-z0-9_]+\.)+{_COLLABORATION_TOOL_PATTERN}|collaboration{_COLLABORATION_TOOL_PATTERN}|{_CONTROLLER_EXECUTION_TOOL_PATTERN})$"
# Codex 0.154 routes local function tools through this hook surface. Managed
# policy therefore starts from a transparent NO_TASK state and an explicit
# ACTIVE allow-set instead of attempting to enumerate dangerous tool names.
PRE_TOOL_MATCHER = "*"
_DELEGATION_TOOL_NAMES = frozenset({"spawn_agent", "Agent", "followup_task", "send_input", "send_message"})
_FRESH_CHILD_REUSE_TOOL_NAMES = frozenset({"followup_task", "send_input", "send_message"})
_ROOT_MANAGED_TOOL_NAMES = frozenset({"spawn_agent", "wait_agent", "list_agents", "interrupt_agent", "close_agent"})
# Exact Codex app surfaces for selecting and opening a separate task/session.
# These coordinate work without executing source or reusing a bound role child.
# Do not classify arbitrary MCP suffixes as Controller control-plane tools.
_ROOT_CODEX_APP_CONTROL_TOOLS = frozenset({
    "mcp__codex_app__list_projects", "mcp__codex_app__create_thread",
})
_OBVIOUS_WRITE = re.compile(
    r"(?i)(?:apply_patch|git\s+(?:apply|commit|reset|checkout|restore|rebase)|(?:set|add|clear|out|remove|move|copy|rename|new)-content|(?:set|add|remove|move|copy|rename|new)-item|\b(?:ni|mkdir)\b|(?<![<>])>{1,2}(?![&]))"
)
_COMMAND_SEPARATOR = re.compile(r"(?:\r?\n|&&|\|\||\||&|;)")
_STREAM_REDIRECT = re.compile(r">&(?:[0-9]+|-)(?=$|[\s;|&])")
RECOVERY_CONTROLLER_OPERATIONS = frozenset({"task-fulfillment", "task-recovery"})
_CONTEXT_OPERATIONS = frozenset({
    "work-prompts-update",
    *RECOVERY_CONTROLLER_OPERATIONS, "task-fulfillment-list",
    "controller-instructions", "xhost-models", "consult", "xhost-reserve", "xhost-run", "xhost-result",
    "task-recover-authority", "task-mode", "task-associate", "task-dispose-dependency",
    "init", "codex-bootstrap", "codex-install", "codex-uninstall", "codex-maintenance-plan", "codex-model-catalog-refresh", "doctor", "stale", "milestone-check", "memory-status", "uninstall",
    "task-start", "task-abandon", "task-recover-state", "task-update", "task-show",
    "task-status", "task-get", "artifact-get", "catalog", "document-get",
    "task-artifact", "task-close", "task-promote", "rollback", "version",
    "task-evidence-register", "task-observe", "task-judge", "task-check", "task-verify", "document-maintain",
    "execution-wait",
    "identity-status", "identity-get", "identity-trace",
    "identity-amend", "identity-challenge", "identity-relate",
    "identity-note", "identity-suggest",
})
_ACTIVE_ROOT_CONTEXT_OPERATIONS = frozenset({
    "work-prompts-update",
    *RECOVERY_CONTROLLER_OPERATIONS, "task-fulfillment-list",
    "controller-instructions", "xhost-models", "consult", "xhost-reserve", "xhost-run", "xhost-result",
    "task-recover-authority", "task-mode", "task-associate", "task-dispose-dependency",
    "codex-bootstrap", "codex-maintenance-plan", "doctor", "milestone-check", "memory-status", "task-update", "task-status", "task-get", "artifact-get",
    "catalog", "document-get", "task-artifact", "task-close", "task-promote",
    "task-abandon", "version", "task-evidence-register", "task-observe", "task-judge", "task-check", "task-verify",
    "document-maintain",
    "identity-status", "identity-get", "identity-trace",
    "identity-amend", "identity-challenge", "identity-relate",
    "identity-note", "identity-suggest",
})
_CHILD_CONTEXT_READS = frozenset({
    "controller-instructions",
    "task-show", "task-status", "stale",
    "memory-status", "milestone-check", "task-get", "artifact-get", "catalog",
    "document-get", "identity-status", "identity-get", "identity-trace",
})
_MANAGED_TASK_READS = frozenset({"task-show", "task-status", "task-get", "artifact-get"})
_START_CONTRACT_OPTIONS = {"--authority-contract", "--authority-json"}
_START_LITERAL_REQUIRED = ("THALIRIS_TASK_START_LITERAL_REQUIRED: use one standalone task-start with "
                           "--authority-json '<JSON object>' or supply a file with --authority-contract.")
# Controller-only refresh of the receipt-owned model catalog (catalog_refresh).
_CATALOG_REFRESH_OPERATION = "codex-model-catalog-refresh"
_CHILD_CONTEXT_MUTATIONS = frozenset({
    "work-prompts-update",
    *RECOVERY_CONTROLLER_OPERATIONS,
    "task-recover-authority", "task-mode", "task-associate", "task-dispose-dependency", "consult", "xhost-reserve", "xhost-run", "xhost-result",
    "task-start", "task-abandon", "task-recover-state", "task-update", "task-artifact", "task-close", "task-promote", "codex-install",
    "rollback", "init", "uninstall", "codex-uninstall", "codex-model-catalog-refresh",
    "task-evidence-register", "task-observe", "task-judge", "task-check", "task-verify", "document-maintain",
    "identity-amend", "identity-challenge", "identity-relate",
    "identity-note", "identity-suggest",
})
# Ledger appends a bound child makes under its own exact handoff identity. They
# write no repository file of the child's choosing, so a readonly role keeps
# them: an observation, and the result of a Controller-declared check.
_CHILD_LEDGER_APPENDS = frozenset({"task-observe", "task-verify"})
EVIDENCE_INVOCATION = (
    "Run the pinned runner as a standalone command in the bound native handoff or owning Controller session. "
    "Use literal runner and --root paths in a separate tool call, without shell variables or other commands. "
    "Task ID and role alone cannot bind a producer. If already standalone, return the unbound "
    "evidence and its source in FINAL instead of guessing identity flags."
)
# Close-out and read operations that stay available when a frozen execution
# constraint is unsatisfied or unknown: none dispatches native work under it.
_CONSTRAINT_EXEMPT_OPERATIONS = frozenset({
    "task-recovery", "task-fulfillment-list",
    "task-abandon", "task-close", "task-dispose-dependency", "task-status", "task-show", "task-get", "artifact-get",
    "controller-instructions", "version", "doctor", "catalog", "document-get",
})
_RAW_CORE_IDENTITY_STATE = re.compile(r"(?i)thaliris[-_]?(?:core)?[^|;&]*identity-(?:offer|note|suggest)(?![-\w])")
_CONTROL_STATE_TARGET = re.compile(r"(?i)(?:\.thaliris[\\/]+(?:task-authority|host-capability|xhost-sessions|work-prompts\.json)|\.project-identity[\\/]+(?:IDENTITY\.md|ledger\.json|versions|amendments|challenges|relations)|\.context[\\/](?:state\.json|tasks[\\/][^\s\"']+|audit[\\/](?:lifecycle|external-recovery|abandoned|session-tasks|agent-tasks)(?:[\\/][^\s\"']+)?))")
_DURABLE_PATH_TARGET = re.compile(r"(?i)(?:^|[\s\"'=])((?:\.agent-memory|\.milestones)(?:[\\/][^\s\"'|;&<>]*)?)")
_START_ATTESTATION_TTL_NS = 120 * 1_000_000_000

# Role filenames visible on disk are configuration observations only.  The
# current Codex hook payload has no native role-catalog observation, so the
# catalog status remains UNKNOWN unless a future Host contract supplies one.
HOST_ROLE_CATALOG_OBSERVED = "HOST_ROLE_CATALOG_OBSERVED"
HOST_ROLE_CATALOG_UNKNOWN = "HOST_ROLE_CATALOG_UNKNOWN"
NEW_ROLE_CATALOG_IDENTITY_NOT_ACTIVE = "NEW_ROLE_CATALOG_IDENTITY_NOT_ACTIVE"
_PROFILE_FILES_PRESENT_AT_SESSION_START = "profile_files_present_at_session_start"
_HOST_ROLE_CATALOG_STATUS = "host_role_catalog_status"
def hook_spec() -> dict[str, Any]:
    """Return the exact managed hooks fragment; callers merge it conservatively."""
    hooks: dict[str, list[dict[str, Any]]] = {}
    prefix = _hook_command_prefix()
    for event in HOOK_EVENTS:
        handler: dict[str, Any] = {"type": "command", "command": f"{prefix} {event} --managed-hook-abi {MANAGED_HOOK_ABI}", "timeout": 60}
        entry: dict[str, Any] = {"hooks": [handler]}
        if event == "PostToolUse":
            # Codex treats a matcher made only of word characters and `|` as
            # an exact-name set.  Regex anchors and escaping deliberately opt
            # into regex semantics for the MultiAgentV2 namespaced tools.
            entry["matcher"] = POST_TOOL_MATCHER
        elif event == "PreToolUse":
            entry["matcher"] = PRE_TOOL_MATCHER
        hooks[event] = [entry]
    return {"hooks": hooks}


def managed_hook_spec_hash() -> str:
    """Fingerprint the logical managed fragment, not a local executable path."""
    logical = hook_spec()
    hooks = logical.get("hooks")
    if isinstance(hooks, dict):
        for event, entries in hooks.items():
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                    continue
                for handler in entry["hooks"]:
                    if isinstance(handler, dict) and handler.get("type") == "command":
                        handler["command"] = f"{HOOK_COMMAND_PREFIX} {event} --managed-hook-abi {MANAGED_HOOK_ABI}"
    encoded = json.dumps(logical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def adapter_protocol_compatible(value: object) -> bool:
    """True when a recorded protocol stamp is one this code interprets."""
    return type(value) is int and value in SUPPORTED_ADAPTER_PROTOCOLS


def lifecycle_stamp_compatible(state: object) -> bool:
    """Protocol-range compatibility of a ledger/runtime stamp.

    ``managed_hook_spec_hash`` stays in the stamp as provenance: a routine
    matcher or tool-list edit changes it without changing what the recorded
    native evidence means, so it never decides compatibility.
    """
    return isinstance(state, dict) and adapter_protocol_compatible(state.get("adapter_protocol_version"))


class LifecycleVersionUnsupported(ValueError):
    """A ledger version this code cannot migrate (normally a newer adapter's)."""


def migrate_lifecycle_state(value: dict[str, Any]) -> dict[str, Any]:
    """Migrate a ledger forward in memory; persistence is the next checked write."""
    version = value.get("version")
    if type(version) is not int:
        raise ValueError("invalid lifecycle runtime state")
    if version > LIFECYCLE_STATE_VERSION:
        raise LifecycleVersionUnsupported(
            f"LIFECYCLE_STATE_NEWER_THAN_ADAPTER: lifecycle state version {version} was written by a newer "
            f"Thaliris adapter; this adapter reads versions {MIN_READABLE_LIFECYCLE_STATE_VERSION} through "
            f"{LIFECYCLE_STATE_VERSION}. Upgrade the adapter; the ledger is preserved unchanged.")
    if version < MIN_READABLE_LIFECYCLE_STATE_VERSION:
        raise LifecycleVersionUnsupported(
            f"LIFECYCLE_STATE_UNMIGRATABLE: lifecycle state version {version} predates the oldest version "
            f"this adapter migrates ({MIN_READABLE_LIFECYCLE_STATE_VERSION}); the ledger is preserved unchanged.")
    while version < LIFECYCLE_STATE_VERSION:
        step = _LIFECYCLE_MIGRATIONS.get(version)
        if step is None:
            raise LifecycleVersionUnsupported(
                f"LIFECYCLE_STATE_UNMIGRATABLE: no migration from lifecycle state version {version}; "
                "the ledger is preserved unchanged.")
        value = step(dict(value))
        if not isinstance(value, dict):
            raise ValueError("invalid lifecycle runtime state")
        version += 1
        value["version"] = version
    return value


def _raw_lifecycle_version(path: Path) -> object:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "UNKNOWN"
    version = value.get("version") if isinstance(value, dict) else None
    return version if type(version) is int else "UNKNOWN"


def _read_lifecycle_document(path: Path) -> dict[str, Any]:
    """Read and migrate a ledger without the authority check (diagnostic readers)."""
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("invalid lifecycle runtime state")
    return migrate_lifecycle_state(value)


def _managed_handler(event: str) -> dict[str, Any]:
    return {"type": "command", "command": f"{_hook_command_prefix()} {event} --managed-hook-abi {MANAGED_HOOK_ABI}", "timeout": 60}


def _v041_runtime_validator_encoded() -> str:
    """Return the platform preflight used by every installed runtime entrypoint."""
    validator = r'''
$ErrorActionPreference = 'Stop'
function FileHash($path) {
  $stream = [IO.File]::OpenRead($path)
  $sha = [Security.Cryptography.SHA256]::Create()
  try { return ([BitConverter]::ToString($sha.ComputeHash($stream))).Replace('-','').ToLowerInvariant() }
  finally { $stream.Dispose(); $sha.Dispose() }
}
try {
  $manifestPath = $env:THALIRIS_INSTALL_MANIFEST
  $expectedIdentity = $env:THALIRIS_RUNTIME_SHA256
  $exe = $env:THALIRIS_EXECUTABLE
  if ($expectedIdentity -cnotmatch '^[0-9a-f]{64}$') { throw 'identity' }
  if ((FileHash $manifestPath) -cne $expectedIdentity) { throw 'manifest hash' }
  $m = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($m.format -cne 'thaliris-installed-runtime-v1' -or $m.executable -cne $exe) { throw 'manifest shape' }
  if ($m.executable_sha256 -cnotmatch '^[0-9a-f]{64}$' -or $m.package_dir -isnot [string] -or $m.venv_dir -isnot [string]) { throw 'manifest fields' }
  if ((FileHash $exe) -cne $m.executable_sha256) { throw 'launcher hash' }
  foreach ($path in @($exe, $m.package_dir, $m.venv_dir)) {
    $item = Get-Item -LiteralPath $path
    while ($null -ne $item) {
      if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'linked runtime path' }
      $item = $item.Parent
    }
  }
  $venv = (Get-Item -LiteralPath $m.venv_dir).FullName
  if (-not (Test-Path -LiteralPath $venv -PathType Container)) { throw 'venv directory' }
  if (-not $exe.StartsWith($venv + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'launcher outside venv' }
  if (-not $m.package_dir.StartsWith($venv + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'package outside venv' }
  $expected = @{}
  foreach ($entry in $m.files.PSObject.Properties) {
    $name = $entry.Name
    if ($name -match '(^|/)\.\.?(/|$)|\\|^/|:' -or $entry.Value -cnotmatch '^[0-9a-f]{64}$') { throw 'file entry' }
    $expected[$name] = $entry.Value
  }
  if (-not $expected.ContainsKey('pyvenv.cfg')) { throw 'venv files' }
  $seen = @{}
  foreach ($item in (Get-ChildItem -LiteralPath $venv -Recurse -Force)) {
    $relative = $item.FullName.Substring($venv.Length).TrimStart('\').Replace('\','/')
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'linked runtime member' }
    if ($item.PSIsContainer) { continue }
    if (-not $expected.ContainsKey($relative)) { throw 'extra runtime file' }
    if ((FileHash $item.FullName) -cne $expected[$relative]) { throw 'runtime hash' }
    $seen[$relative] = $true
  }
  if ($seen.Count -ne $expected.Count) { throw 'missing runtime file' }
  $config = Get-Content -LiteralPath (Join-Path $venv 'pyvenv.cfg') -Raw -Encoding UTF8
  if ($config -notmatch '(?im)^\s*include-system-site-packages\s*=\s*false\s*$') { throw 'system site packages' }
  foreach ($pth in (Get-ChildItem -LiteralPath $venv -Recurse -Force -Filter '*.pth' -File)) {
    foreach ($line in (Get-Content -LiteralPath $pth.FullName -Encoding UTF8)) {
      if ($line.Trim() -and -not $line.TrimStart().StartsWith('#')) { throw 'external .pth path or executable code' }
    }
  }
  exit 0
} catch { exit 1 }
'''
    return base64.b64encode(validator.encode("utf-16le")).decode("ascii")


def _v041_host_hook_script_bytes() -> bytes:
    """Render the Host trampoline with a pre-Python runtime file check."""
    encoded = _v041_runtime_validator_encoded()
    return (
        "@echo off\r\n"
        "setlocal DisableDelayedExpansion\r\n"
        "set \"_thaliris_search_dir=%CD%\"\r\n"
        ":thaliris_find_activation_marker\r\n"
        f"if exist \"%_thaliris_search_dir%\\{PROJECT_ACTIVATION_MARKER}\" goto thaliris_dispatch\r\n"
        "for %%I in (\"%_thaliris_search_dir%\\..\") do set \"_thaliris_parent=%%~fI\"\r\n"
        "if /i \"%_thaliris_parent%\"==\"%_thaliris_search_dir%\" exit /b 0\r\n"
        "set \"_thaliris_search_dir=%_thaliris_parent%\"\r\n"
        "goto thaliris_find_activation_marker\r\n"
        ":thaliris_dispatch\r\n"
        f"set \"{THALIRIS_EXECUTABLE_ENV}=%~1\"\r\n"
        f"set \"{THALIRIS_EXECUTABLE_SHA256_ENV}=%~2\"\r\n"
        f"set \"{THALIRIS_RUNTIME_SHA256_ENV}=%~3\"\r\n"
        f"set \"THALIRIS_INSTALL_MANIFEST=%~dp0{runtime_identity.MANIFEST_NAME}\"\r\n"
        f"powershell.exe -NoProfile -NonInteractive -EncodedCommand {encoded} >nul 2>nul\r\n"
        "if errorlevel 1 goto thaliris_identity_rejected\r\n"
        "shift\r\n"
        "shift\r\n"
        "shift\r\n"
        "set \"PYTHONPATH=\"\r\n"
        "set \"PYTHONHOME=\"\r\n"
        "set \"PYTHONNOUSERSITE=1\"\r\n"
        "set \"PYTHONDONTWRITEBYTECODE=1\"\r\n"
        f"\"%{THALIRIS_EXECUTABLE_ENV}%\" audit-hook %~1 --managed-hook-abi %~2\r\n"
        "exit /b %ERRORLEVEL%\r\n"
        ":thaliris_identity_rejected\r\n"
        "if /i \"%~4\"==\"PreToolUse\" echo {\"hookSpecificOutput\":{\"hookEventName\":\"PreToolUse\",\"permissionDecision\":\"deny\",\"permissionDecisionReason\":\"THALIRIS_RUNTIME_IDENTITY_MISMATCH\"}}\r\n"
        "if /i \"%~4\"==\"PreToolUse\" exit /b 0\r\n"
        "exit /b 1\r\n"
    ).encode("ascii")


def _v041_host_run_script_bytes(executable: Path, runtime_sha256: str) -> bytes:
    """Render the installed command used for bootstrap and managed CLI calls."""
    if not re.fullmatch(r"[0-9a-f]{64}", runtime_sha256):
        raise ValueError("invalid installed runtime identity")
    if any(character in str(executable) for character in ('"', "%", "!", "`", "\r", "\n")):
        raise ValueError("runtime path is unsafe for cmd")
    encoded = _v041_runtime_validator_encoded()
    return (
        "@echo off\r\n"
        "setlocal DisableDelayedExpansion\r\n"
        f"set \"THALIRIS_EXECUTABLE={executable}\"\r\n"
        f"set \"THALIRIS_RUNTIME_SHA256={runtime_sha256}\"\r\n"
        f"set \"THALIRIS_INSTALL_MANIFEST=%~dp0{runtime_identity.MANIFEST_NAME}\"\r\n"
        "set \"THALIRIS_RUN_SCRIPT=%~f0\"\r\n"
        f"powershell.exe -NoProfile -NonInteractive -EncodedCommand {encoded} >nul 2>nul\r\n"
        "if errorlevel 1 goto thaliris_identity_rejected\r\n"
        "set \"PYTHONPATH=\"\r\n"
        "set \"PYTHONHOME=\"\r\n"
        "set \"PYTHONNOUSERSITE=1\"\r\n"
        "set \"PYTHONDONTWRITEBYTECODE=1\"\r\n"
        "\"%THALIRIS_EXECUTABLE%\" %*\r\n"
        "exit /b %ERRORLEVEL%\r\n"
        ":thaliris_identity_rejected\r\n"
        "echo {\"ok\":false,\"status\":\"THALIRIS_RUNTIME_IDENTITY_MISMATCH\"}\r\n"
        "exit /b 1\r\n"
    ).encode("ascii")


def host_hook_script_bytes(previous: bool = False, *, prior: str | None = None) -> bytes:
    """Reach exact actor navigation even when cwd has no ancestor marker.

    The verified receiver performs repository selection. This does not create
    an activation marker or merge independent worktrees into one authority.
    """
    old = _pre_repository_association_host_hook_script_bytes(previous)
    begin = old.index(b'set "_thaliris_search_dir=%CD%"\r\n')
    end = old.index(b':thaliris_dispatch\r\n', begin)
    script = old[:begin] + old[end:]
    if prior:
        script = script.replace(host_preflight.command_entry().encode("ascii"),
                                host_preflight.command_entry(prior=prior).encode("ascii"))
    return script


def _pre_repository_association_host_hook_script_bytes(previous: bool = True) -> bytes:
    """Check the independent SessionStart recovery before project dispatch."""
    old = _pre_catalog_recovery_host_hook_script_bytes(previous)
    preparation = (
        'set "THALIRIS_HOOK_EVENT=%~4"\r\n'
        f'set "{THALIRIS_EXECUTABLE_ENV}=%~1"\r\n'
        f'set "{THALIRIS_EXECUTABLE_SHA256_ENV}=%~2"\r\n'
        f'set "{THALIRIS_RUNTIME_SHA256_ENV}=%~3"\r\n'
        f'set "THALIRIS_INSTALL_MANIFEST=%~dp0{runtime_identity.MANIFEST_NAME}"\r\n'
        f'set "THALIRIS_PREFLIGHT=%~dp0{HOST_PREFLIGHT_SCRIPT_NAME}"\r\n'
        'set "THALIRIS_SESSION_START_ABI=%~5"\r\n'
        f'powershell.exe -NoProfile -NonInteractive -Command "{host_preflight.command_entry(previous)}"\r\n'
        'exit /b %ERRORLEVEL%\r\n'
    )
    prefix = ('if /i not "%~4"=="SessionStart" goto thaliris_find_project\r\n' + preparation +
              ':thaliris_find_project\r\n')
    result = old.replace(b'set "_thaliris_search_dir=%CD%"\r\n',
                         prefix.encode("ascii") + b'set "_thaliris_search_dir=%CD%"\r\n', 1)
    return result


def _pre_catalog_recovery_host_hook_script_bytes(previous: bool = True) -> bytes:
    """Render the Host trampoline with a pre-Python runtime file check."""
    entry = host_preflight.command_entry(previous)
    return (
        "@echo off\r\n"
        "setlocal DisableDelayedExpansion\r\n"
        "set \"_thaliris_search_dir=%CD%\"\r\n"
        ":thaliris_find_activation_marker\r\n"
        f"if exist \"%_thaliris_search_dir%\\{PROJECT_ACTIVATION_MARKER}\" goto thaliris_dispatch\r\n"
        "for %%I in (\"%_thaliris_search_dir%\\..\") do set \"_thaliris_parent=%%~fI\"\r\n"
        "if /i \"%_thaliris_parent%\"==\"%_thaliris_search_dir%\" exit /b 0\r\n"
        "set \"_thaliris_search_dir=%_thaliris_parent%\"\r\n"
        "goto thaliris_find_activation_marker\r\n"
        ":thaliris_dispatch\r\n"
        'set "THALIRIS_HOOK_EVENT=%~4"\r\n'
        f"set \"{THALIRIS_EXECUTABLE_ENV}=%~1\"\r\n"
        f"set \"{THALIRIS_EXECUTABLE_SHA256_ENV}=%~2\"\r\n"
        f"set \"{THALIRIS_RUNTIME_SHA256_ENV}=%~3\"\r\n"
        f"set \"THALIRIS_INSTALL_MANIFEST=%~dp0{runtime_identity.MANIFEST_NAME}\"\r\n"
        f'set "THALIRIS_PREFLIGHT=%~dp0{HOST_PREFLIGHT_SCRIPT_NAME}"\r\n'
        f'powershell.exe -NoProfile -NonInteractive -Command "{entry}"\r\n'
        "if errorlevel 1 goto thaliris_identity_rejected\r\n"
        "shift\r\n"
        "shift\r\n"
        "shift\r\n"
        "set \"PYTHONPATH=\"\r\n"
        "set \"PYTHONHOME=\"\r\n"
        "set \"PYTHONNOUSERSITE=1\"\r\n"
        "set \"PYTHONDONTWRITEBYTECODE=1\"\r\n"
        f"\"%{THALIRIS_EXECUTABLE_ENV}%\" audit-hook %~1 --managed-hook-abi %~2\r\n"
        "exit /b %ERRORLEVEL%\r\n"
        ":thaliris_identity_rejected\r\n"
        "if /i \"%~4\"==\"PreToolUse\" exit /b 0\r\n"
        "exit /b 1\r\n"
    ).encode("ascii")


def host_run_script_bytes(executable: Path, runtime_sha256: str, previous: bool = False, *, prior: str | None = None) -> bytes:
    """Render the installed command used for bootstrap and managed CLI calls."""
    if not re.fullmatch(r"[0-9a-f]{64}", runtime_sha256):
        raise ValueError("invalid installed runtime identity")
    if any(character in str(executable) for character in ('"', "%", "!", "`", "\r", "\n")):
        raise ValueError("runtime path is unsafe for cmd")
    entry = host_preflight.command_entry(previous, prior=prior)
    return (
        "@echo off\r\n"
        "setlocal DisableDelayedExpansion\r\n"
        'set "THALIRIS_HOOK_EVENT="\r\n'
        f"set \"THALIRIS_EXECUTABLE={executable}\"\r\n"
        f"set \"THALIRIS_RUNTIME_SHA256={runtime_sha256}\"\r\n"
        f"set \"THALIRIS_INSTALL_MANIFEST=%~dp0{runtime_identity.MANIFEST_NAME}\"\r\n"
        "set \"THALIRIS_RUN_SCRIPT=%~f0\"\r\n"
        f'set "THALIRIS_PREFLIGHT=%~dp0{HOST_PREFLIGHT_SCRIPT_NAME}"\r\n'
        f'powershell.exe -NoProfile -NonInteractive -Command "{entry}"\r\n'
        "if errorlevel 1 goto thaliris_identity_rejected\r\n"
        "set \"PYTHONPATH=\"\r\n"
        "set \"PYTHONHOME=\"\r\n"
        "set \"PYTHONNOUSERSITE=1\"\r\n"
        "set \"PYTHONDONTWRITEBYTECODE=1\"\r\n"
        "\"%THALIRIS_EXECUTABLE%\" %*\r\n"
        "exit /b %ERRORLEVEL%\r\n"
        ":thaliris_identity_rejected\r\n"
        "exit /b 1\r\n"
    ).encode("ascii")


def installed_run_script_identity(contents: bytes) -> tuple[Path, str] | None:
    """Recognize an exact generated runner after its manifest was removed."""
    try:
        source = contents.decode("ascii")
    except UnicodeError:
        return None
    executable = re.search(r'^set "THALIRIS_EXECUTABLE=([^"\r\n]+)"\r$', source, re.MULTILINE)
    identity = re.search(r'^set "THALIRIS_RUNTIME_SHA256=([0-9a-f]{64})"\r$', source, re.MULTILINE)
    if executable is None or identity is None:
        return None
    path = Path(executable.group(1))
    if not path.is_absolute():
        return None
    try:
        return (path, identity.group(1)) if contents in {
            host_run_script_bytes(path, identity.group(1)),
            *(host_run_script_bytes(path, identity.group(1), prior=key) for key in host_preflight.PRIOR_PREFLIGHT_PINS),
            host_run_script_bytes(path, identity.group(1), previous=True),
            _previous_host_run_script_bytes(path, identity.group(1)),
            _v041_host_run_script_bytes(path, identity.group(1)),
        } else None
    except ValueError:
        return None


def _previous_host_run_script_bytes(executable: Path, runtime_sha256: str) -> bytes:
    """Exact runner bytes installed before self-uninstall detection."""
    return _v041_host_run_script_bytes(executable, runtime_sha256).replace(
        b'set "THALIRIS_RUN_SCRIPT=%~f0"\r\n', b''
    )


def _legacy_host_hook_script_bytes() -> bytes:
    """Exact previous trampoline bytes, retained only for safe migration/removal."""
    return (
        "@echo off\r\n"
        "setlocal DisableDelayedExpansion\r\n"
        f"if not exist \"{PROJECT_ACTIVATION_MARKER}\" exit /b 0\r\n"
        f"set \"{THALIRIS_EXECUTABLE_ENV}=%~1\"\r\n"
        f"set \"{THALIRIS_EXECUTABLE_SHA256_ENV}=%~2\"\r\n"
        "shift\r\n"
        "shift\r\n"
        f"\"%{THALIRIS_EXECUTABLE_ENV}%\" audit-hook %~1 --managed-hook-abi %~2\r\n"
        "exit /b %ERRORLEVEL%\r\n"
    ).encode("ascii")


def _previous_host_hook_script_bytes() -> bytes:
    """Exact executable-only trampoline installed before runtime manifests."""
    return (
        "@echo off\r\n"
        "setlocal DisableDelayedExpansion\r\n"
        "set \"_thaliris_search_dir=%CD%\"\r\n"
        ":thaliris_find_activation_marker\r\n"
        f"if exist \"%_thaliris_search_dir%\\{PROJECT_ACTIVATION_MARKER}\" goto thaliris_dispatch\r\n"
        "for %%I in (\"%_thaliris_search_dir%\\..\") do set \"_thaliris_parent=%%~fI\"\r\n"
        "if /i \"%_thaliris_parent%\"==\"%_thaliris_search_dir%\" exit /b 0\r\n"
        "set \"_thaliris_search_dir=%_thaliris_parent%\"\r\n"
        "goto thaliris_find_activation_marker\r\n"
        ":thaliris_dispatch\r\n"
        f"set \"{THALIRIS_EXECUTABLE_ENV}=%~1\"\r\n"
        f"set \"{THALIRIS_EXECUTABLE_SHA256_ENV}=%~2\"\r\n"
        "shift\r\n"
        "shift\r\n"
        f"\"%{THALIRIS_EXECUTABLE_ENV}%\" audit-hook %~1 --managed-hook-abi %~2\r\n"
        "exit /b %ERRORLEVEL%\r\n"
    ).encode("ascii")


def host_hook_spec(
    codex_home: Path,
    executable: Path,
    executable_sha256: str,
    runtime_sha256: str | None = None,
) -> dict[str, Any]:
    """Return Host-global registration that dispatches through the cheap marker trampoline."""
    script = codex_home / HOST_HOOK_SCRIPT_NAME
    hooks: dict[str, list[dict[str, Any]]] = {}
    for event in HOOK_EVENTS:
        command = _pinned_host_command(script, executable, executable_sha256, runtime_sha256, event)
        entry: dict[str, Any] = {
            "hooks": [{"type": "command", "command": command, "timeout": 60}]
        }
        if event == "PostToolUse":
            entry["matcher"] = POST_TOOL_MATCHER
        elif event == "PreToolUse":
            entry["matcher"] = PRE_TOOL_MATCHER
        hooks[event] = [entry]
    return {"hooks": hooks}


def _v041_pinned_host_command(script: Path, executable: Path, executable_sha256: str,
                         runtime_sha256: str | None, event: str, abi: str = MANAGED_HOOK_ABI) -> str:
    """The Host owns this inline check; modified trampoline bytes cannot skip it."""
    payload = {
        "script": str(script), "executable": str(executable), "sha": executable_sha256,
        "runtime": runtime_sha256, "event": event, "abi": abi,
    }
    data = base64.b64encode(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).decode("ascii")
    script_sha = hashlib.sha256(_v041_host_hook_script_bytes()).hexdigest()
    source = (
        "$ErrorActionPreference='Stop';"
        f"$p=([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{data}'))|ConvertFrom-Json);"
        f"$expected='{script_sha}';"
        "try {"
        "$stream=[IO.File]::OpenRead($p.script); $sha=[Security.Cryptography.SHA256]::Create();"
        "try { $actual=([BitConverter]::ToString($sha.ComputeHash($stream))).Replace('-','').ToLowerInvariant() } finally { $stream.Dispose(); $sha.Dispose() };"
        "if ($actual -cne $expected) { throw 'script drift' };"
        "& $p.script $p.executable $p.sha $p.runtime $p.event $p.abi; exit $LASTEXITCODE"
        "} catch {"
        "if ($p.event -ceq 'PreToolUse') { [Console]::Out.WriteLine('{\"hookSpecificOutput\":{\"hookEventName\":\"PreToolUse\",\"permissionDecision\":\"deny\",\"permissionDecisionReason\":\"THALIRIS_RUNTIME_IDENTITY_MISMATCH\"}}'); exit 0 };"
        "exit 1 }"
    )
    return "powershell.exe -NoProfile -NonInteractive -EncodedCommand " + base64.b64encode(source.encode("utf-16le")).decode("ascii")


def _pinned_host_source(script: Path, executable: Path, executable_sha256: str,
                        runtime_sha256: str | None, event: str, *, previous: bool = False,
                        v054: bool = False, prior: str | None = None) -> str:
    """Build the generated inline Host check; modified trampoline bytes cannot skip it.

    The historical variants render earlier registrations for exact recognition.
    """
    payload = {
        "script": str(script), "executable": str(executable), "sha": executable_sha256,
        "runtime": runtime_sha256, "event": event, "abi": MANAGED_HOOK_ABI,
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    script_sha = hashlib.sha256(_pre_repository_association_host_hook_script_bytes() if previous
                                else host_hook_script_bytes(previous=v054, prior=prior)).hexdigest()
    old = previous or v054
    if old:
        data = base64.b64encode(text.encode("utf-8")).decode("ascii")
        loader = f"$p=([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{data}'))|ConvertFrom-Json);"
    else:
        # Plain JSON compresses far better than base64 inside the packed
        # literal, which leaves room for the stale-Host proof on cmd's line.
        loader = "$p=('" + text.replace("'", "''") + "'|ConvertFrom-Json);"
    source = (
        "$ErrorActionPreference='Stop';"
        + loader +
        f"$expected='{script_sha}';"
        "try {"
        "$stream=[IO.File]::OpenRead($p.script); $sha=[Security.Cryptography.SHA256]::Create();"
        "try { $actual=([BitConverter]::ToString($sha.ComputeHash($stream))).Replace('-','').ToLowerInvariant() } finally { $stream.Dispose(); $sha.Dispose() };"
        "if ($actual -cne $expected) { throw 'script drift' };"
        "& $p.script $p.executable $p.sha $p.runtime $p.event $p.abi; exit $LASTEXITCODE"
        "} catch {"
        "$env:THALIRIS_HOOK_EVENT=$p.event;$env:THALIRIS_EXECUTABLE=$p.executable;"
        "$env:THALIRIS_INSTALL_MANIFEST=Join-Path ([IO.Path]::GetDirectoryName($p.script)) 'thaliris-install.json';"
        + ("" if old else "$cause=$_.Exception.Message;")
        + "\n" + host_preflight.recovery_source(previous=old, pin=not old, pre_parity=bool(prior))
        + "\nexit 0}"

    )
    return source


def _legacy_pinned_host_command(script: Path, executable: Path, executable_sha256: str,
                                runtime_sha256: str | None, event: str) -> str:
    """Render the previously registered packed -Command form for exact legacy recognition."""
    source = _pinned_host_source(script, executable, executable_sha256, runtime_sha256, event, v054=True)
    return 'powershell.exe -NoProfile -NonInteractive -Command "' + host_preflight.packed_literal(source) + '"'


def _pinned_host_command(script: Path, executable: Path, executable_sha256: str,
                         runtime_sha256: str | None, event: str) -> str:
    """Keep the packed loader variable-free for nested shells and the Windows line limit."""
    source = host_preflight.packed_hook_literal(
        _pinned_host_source(script, executable, executable_sha256, runtime_sha256, event)
    )
    return 'powershell.exe -NoProfile -NonInteractive -Command "' + source + '"'


def _pinned_host_payload(command: str, *, current_only: bool = False) -> dict[str, Any] | None:
    prefix = "powershell.exe -NoProfile -NonInteractive -EncodedCommand "
    packed_prefix = 'powershell.exe -NoProfile -NonInteractive -Command "'
    if not command.startswith((prefix, packed_prefix)):
        return None
    try:
        if command.startswith(packed_prefix):
            if not command.endswith('"'):
                return None
            source = host_preflight.unpack_literal(command[len(packed_prefix):-1])
        else:
            source = base64.b64decode(command[len(prefix):], validate=True).decode("utf-16le")
            source = host_preflight.unpack_literal(source)
        start = "$ErrorActionPreference='Stop';"
        marker = "$p=([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('"
        plain = re.match(r"\$p=\('((?:[^']|'')*)'\|ConvertFrom-Json\);", source[len(start):])
        if not source.startswith(start):
            return None
        if source.startswith(start + marker):
            data = source.split(marker, 1)[1].split("'", 1)[0]
            payload = json.loads(base64.b64decode(data, validate=True))
        elif plain is not None:
            payload = json.loads(plain.group(1).replace("''", "'"))
        else:
            return None
        if not isinstance(payload, dict) or set(payload) != {"script", "executable", "sha", "runtime", "event", "abi"}:
            return None
        args = (Path(payload["script"]), Path(payload["executable"]), payload["sha"], payload["runtime"], payload["event"])
        if command == _pinned_host_command(*args):
            return payload
        if current_only:
            return None
        prior = _pinned_host_source(*args, prior="pre_parity")
        if command not in {
            packed_prefix + host_preflight.packed_hook_literal(prior) + '"',
            packed_prefix + host_preflight.packed_literal_without_variables(prior) + '"',
            packed_prefix + host_preflight.packed_literal_without_variables(_pinned_host_source(*args)) + '"',
            packed_prefix + host_preflight.packed_literal_without_variables(_pinned_host_source(*args, prior="pre_scan")) + '"',
            _legacy_pinned_host_command(Path(payload["script"]), Path(payload["executable"]), payload["sha"], payload["runtime"], payload["event"]),
            _v041_pinned_host_command(Path(payload["script"]), Path(payload["executable"]), payload["sha"], payload["runtime"], payload["event"], payload["abi"]),
            'powershell.exe -NoProfile -NonInteractive -Command "' + host_preflight.packed_literal_without_variables(
                _pinned_host_source(Path(payload["script"]), Path(payload["executable"]), payload["sha"], payload["runtime"], payload["event"], v054=True)) + '"',
            'powershell.exe -NoProfile -NonInteractive -Command "' + host_preflight.packed_literal_without_variables(
                _pinned_host_source(Path(payload["script"]), Path(payload["executable"]), payload["sha"], payload["runtime"], payload["event"], previous=True)) + '"',
            'powershell.exe -NoProfile -NonInteractive -Command "' + host_preflight.packed_literal(
                _pinned_host_source(Path(payload["script"]), Path(payload["executable"]), payload["sha"], payload["runtime"], payload["event"], previous=True)) + '"',
        }:
            return None
        return payload
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _looks_host_trampoline(command: str) -> bool:
    return (HOST_HOOK_SCRIPT_NAME.lower() in command.lower()
            or command.startswith(("powershell.exe -NoProfile -NonInteractive -EncodedCommand ",
                                   'powershell.exe -NoProfile -NonInteractive -Command "')))


def _runtime_pin_matches(executable: str, sha: str, manifest: Path, identity: str) -> bool:
    try:
        record = runtime_identity.validate_manifest(manifest.read_bytes(), Path(executable), identity)
        return record["executable_sha256"] == sha
    except (OSError, RuntimeError, ValueError):
        return False


def _host_hook_command_is_managed(
    value: object,
    event: str,
    codex_home: Path,
    *,
    require_current_pin: bool = False,
    verify_pin: Callable[[str, str, Path, str], bool] = _runtime_pin_matches,
) -> bool:
    """Recognize only complete direct legacy or generated trampoline handlers."""
    if event not in HOOK_EVENTS:
        return False
    if _owned_managed_handler(value, event):
        return True
    if not isinstance(value, dict) or set(value) != {"type", "command", "timeout"}:
        return False
    if value.get("type") != "command" or value.get("timeout") != 60:
        return False
    command = value.get("command")
    if not isinstance(command, str):
        return False
    pinned = _pinned_host_payload(command, current_only=require_current_pin)
    if pinned is not None:
        try:
            script = Path(pinned["script"])
            executable = Path(pinned["executable"])
            if (pinned["event"] != event or pinned["abi"] != MANAGED_HOOK_ABI
                    or script != codex_home / HOST_HOOK_SCRIPT_NAME or not executable.is_absolute()
                    or not re.fullmatch(r"[0-9a-f]{64}", pinned["sha"])
                    or not isinstance(pinned["runtime"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", pinned["runtime"])):
                return False
            if not require_current_pin:
                return True
            return (
                script.is_file() and not script.is_symlink()
                and hashlib.sha256(script.read_bytes()).hexdigest() == hashlib.sha256(host_hook_script_bytes()).hexdigest()
                and (codex_home / HOST_PREFLIGHT_SCRIPT_NAME).is_file()
                and not (codex_home / HOST_PREFLIGHT_SCRIPT_NAME).is_symlink()
                and (codex_home / HOST_PREFLIGHT_SCRIPT_NAME).read_bytes() == host_preflight.script_bytes()
                and executable.is_file() and not executable.is_symlink()
                and verify_pin(str(executable), pinned["sha"], codex_home / runtime_identity.MANIFEST_NAME, pinned["runtime"])
            )
        except (OSError, RuntimeError, ValueError):
            return False
    script_token_pattern = rf'(?P<script_token>"[^"]+"|[^\s]+)'
    executable_token_pattern = rf'(?P<executable_token>"[^"]+"|[^\s]+)'
    match = re.fullmatch(
        rf"(?i)cmd\.exe /d /c call {script_token_pattern} {executable_token_pattern} (?P<sha>[0-9a-f]{{64}})(?: (?P<runtime>[0-9a-f]{{64}}))? {re.escape(event)} (?P<abi>thaliris-hook-abi-[0-9]+)",
        command,
    )
    if match is None:
        return False
    script_token, executable_token = match.group("script_token"), match.group("executable_token")
    script_path = script_token[1:-1] if script_token.startswith('"') else script_token
    executable_path = executable_token[1:-1] if executable_token.startswith('"') else executable_token
    try:
        script = Path(script_path)
        executable = Path(executable_path)
        if not script.is_absolute() or script.resolve(strict=True) != (codex_home / HOST_HOOK_SCRIPT_NAME).resolve(strict=True):
            return False
        if script.is_symlink() or script.read_bytes() not in {
            host_hook_script_bytes(), host_hook_script_bytes(previous=True),
            *(host_hook_script_bytes(prior=key) for key in host_preflight.PRIOR_PREFLIGHT_PINS),
            _pre_repository_association_host_hook_script_bytes(), _pre_catalog_recovery_host_hook_script_bytes(),
            _v041_host_hook_script_bytes(), _previous_host_hook_script_bytes(), _legacy_host_hook_script_bytes()
        }:
            return False
        if not executable.is_absolute() or executable.is_symlink():
            return False
        if not require_current_pin:
            # The exact generated command remains Thaliris-owned after its
            # executable is upgraded in place. This lets codex-install replace
            # only that stale registration with the new byte pin.
            return True
        return (
            executable.is_file()
            and match.group("runtime") is not None
            and verify_pin(str(executable), match.group("sha").lower(), codex_home / runtime_identity.MANIFEST_NAME,
                           match.group("runtime").lower())
            and match.group("abi") == MANAGED_HOOK_ABI
        )
    except (OSError, RuntimeError, ValueError):
        return False


def merge_host_hooks(
    data: dict[str, Any],
    codex_home: Path,
    executable: Path,
    executable_sha256: str,
    runtime_sha256: str | None = None,
) -> tuple[dict[str, Any], bool, list[str]]:
    """Merge the exact stable trampoline registrations without replacing user hooks."""
    merged = json.loads(json.dumps(data))
    hooks = merged.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("Host hooks.json hooks must be an object")
    wanted = host_hook_spec(codex_home, executable, executable_sha256, runtime_sha256)["hooks"]
    changed = False
    manual: list[str] = []
    for event, wanted_entries in wanted.items():
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError(f"Host hooks.json hooks.{event} must be an array")
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                continue
            for handler in entry["hooks"]:
                if not isinstance(handler, dict) or handler.get("type") != "command":
                    continue
                command = handler.get("command")
                if isinstance(command, str) and _looks_host_trampoline(command):
                    if not _host_hook_command_is_managed(handler, event, codex_home):
                        manual.append(f"hooks.{event}")
        if manual:
            continue
        present = False
        normalized: list[Any] = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                normalized.append(entry)
                continue
            managed = [item for item in entry["hooks"] if _host_hook_command_is_managed(item, event, codex_home)]
            if not managed:
                normalized.append(entry)
                continue
            user_handlers = [item for item in entry["hooks"] if not _host_hook_command_is_managed(item, event, codex_home)]
            if entry == wanted_entries[0] and len(managed) == 1 and not user_handlers:
                present = True
                normalized.append(entry)
                continue
            if user_handlers:
                copied = dict(entry)
                copied["hooks"] = user_handlers
                normalized.append(copied)
            changed = True
        if not present:
            normalized.append(wanted_entries[0])
            changed = True
        hooks[event] = normalized
    if manual:
        return json.loads(json.dumps(data)), False, sorted(set(manual))
    return merged, changed, []


def remove_host_hooks(data: dict[str, Any], codex_home: Path) -> tuple[dict[str, Any], bool, list[str]]:
    """Remove only exact generated Host trampoline and known direct legacy handlers."""
    cleaned = json.loads(json.dumps(data))
    hooks = cleaned.get("hooks")
    if not isinstance(hooks, dict):
        return cleaned, False, []
    changed = False
    manual: list[str] = []
    for event in list(hooks):
        entries = hooks[event]
        if not isinstance(entries, list):
            continue
        kept: list[Any] = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                kept.append(entry)
                continue
            handlers = []
            for handler in entry["hooks"]:
                command = handler.get("command") if isinstance(handler, dict) else None
                looks_trampoline = isinstance(command, str) and _looks_host_trampoline(command)
                if looks_trampoline and not _host_hook_command_is_managed(handler, event, codex_home):
                    manual.append(f"hooks.{event}")
                    handlers.append(handler)
                elif event in HOOK_EVENTS and _host_hook_command_is_managed(handler, event, codex_home):
                    changed = True
                else:
                    handlers.append(handler)
            if handlers:
                copied = dict(entry)
                copied["hooks"] = handlers
                kept.append(copied)
        if kept:
            hooks[event] = kept
        elif entries:
            del hooks[event]
    if manual:
        return json.loads(json.dumps(data)), False, sorted(set(manual))
    return cleaned, changed, []


def _hook_command_prefix() -> str:
    """Return the installed-hook command for the current trust boundary."""
    pinned = _trusted_thaliris_executable()
    # list2cmdline provides deterministic Windows-compatible quoting, including
    # an executable path containing spaces.  The logical hook hash replaces this
    # local rendering with HOOK_COMMAND_PREFIX before hashing.
    return f"{subprocess.list2cmdline([str(pinned)])} audit-hook" if pinned is not None else HOOK_COMMAND_PREFIX


def _digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _trusted_thaliris_executable() -> Path | None:
    """Return a host-pinned executable only when its bytes match the pin.

    A configured path by itself is not trust.  The canonical PATH-relative
    ``thaliris`` invocation remains valid; an absolute/local executable requires
    both an explicit path and an exact host-provided SHA-256 pin.
    """
    configured = os.environ.get(THALIRIS_EXECUTABLE_ENV) or os.environ.get(CONTEXT_EXECUTABLE_ENV)
    expected = (os.environ.get(THALIRIS_EXECUTABLE_SHA256_ENV) or os.environ.get(CONTEXT_EXECUTABLE_SHA256_ENV, "")).lower()
    if not configured or not re.fullmatch(r"[0-9a-f]{64}", expected):
        return None
    path = Path(configured)
    try:
        if not path.is_absolute() or not path.is_file() or path.is_symlink():
            return None
        resolved = path.resolve(strict=True)
        return resolved if _digest_file(resolved) == expected else None
    except (OSError, RuntimeError):
        return None


def _trusted_installed_runner(trusted: Path | None) -> Path | None:
    """Recognize only the installed pre-Python runner observed by this Host hook."""
    manifest_name = os.environ.get("THALIRIS_INSTALL_MANIFEST")
    identity = os.environ.get(THALIRIS_RUNTIME_SHA256_ENV, "")
    if trusted is None or not manifest_name or not re.fullmatch(r"[0-9a-f]{64}", identity):
        return None
    manifest = Path(manifest_name)
    runner = manifest.parent / HOST_RUN_SCRIPT_NAME
    try:
        if manifest.is_symlink() or runner.is_symlink() or not manifest.is_file() or not runner.is_file():
            return None
        contents = manifest.read_bytes()
        if runtime_identity.manifest_identity(contents) != identity:
            return None
        record = runtime_identity.validate_manifest_record(contents)
        if Path(record["executable"]).resolve(strict=True) != trusted:
            return None
        if runner.read_bytes() != host_run_script_bytes(trusted, identity):
            return None
        return runner.resolve(strict=True)
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


def managed_context_executable_pinned() -> bool:
    """Whether managed control-plane trust has an explicit path+byte pin."""
    return _trusted_thaliris_executable() is not None


def managed_executable_health() -> dict[str, str]:
    """Report diagnostic-process command resolution and a byte-pinned identity."""
    pinned = _trusted_thaliris_executable()
    if pinned is not None:
        return {
            "canonical_executable_available": "YES",
            "canonical_executable_identity": "SHA256_PINNED",
            "diagnostic_process_executable_resolution": "SHA256_PINNED",
        }
    available = shutil.which("thaliris") is not None
    return {
        "canonical_executable_available": "YES" if available else "NO",
        "canonical_executable_identity": "PATH_UNPINNED" if available else "UNAVAILABLE",
        "diagnostic_process_executable_resolution": "PATH_UNPINNED" if available else "UNAVAILABLE",
    }


def _matches_pinned_command(executable: str) -> bool:
    # Both exact comparisons below require a strict local resolution. A bare
    # name missing from cwd cannot match either pin. Never probe arbitrary
    # paths before trust checks, or reuse absence across commands.
    if re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", executable):
        try:
            os.stat(executable)
        except FileNotFoundError:
            return False
        except OSError:
            pass  # Uncertain filesystem state still takes the full checks.
    trusted = _trusted_thaliris_executable()
    try:
        if trusted is not None and Path(executable).resolve(strict=True) == trusted:
            return True
        runner = _trusted_installed_runner(trusted)
        return runner is not None and Path(executable).resolve(strict=True) == runner
    except (OSError, RuntimeError):
        return False


def _context_arguments(command: str, *, validate_selected_maintenance: bool = True) -> str | None:
    """Extract arguments only from direct or exactly installed trusted routes."""
    command = command.lstrip()
    # Codex's Windows shell tool submits native PowerShell invocations with
    # its call operator (for example: & 'C:\\path\\thaliris.exe' ...).
    # Accept only that leading operator; _context_call still rejects any
    # subsequent command separator before trusting the direct invocation.
    if command.startswith("&"):
        if len(command) < 2 or not command[1].isspace():
            return None
        command = command[1:].lstrip()
    match = re.match(r"^\s*(\"[^\"]+\"|'[^']+'|[^\s]+)(?:\s+(.*?))?\s*$", command)
    if not match:
        return None
    token = match.group(1)
    executable = token[1:-1] if len(token) >= 2 and token[0] == token[-1] and token[0] in {'\"', "'"} else token
    lowered = executable.lower()
    canonical = lowered in {"thaliris", "thaliris.exe", "thaliris.cmd"} and not any(char in executable for char in "\\/")
    pinned = _matches_pinned_command(executable)
    if not (canonical or pinned):
        # A standalone immutable maintenance executor is selected by actual
        # human intent, independently of this workspace and its old runtime.
        # This is governance with actor UNKNOWN, never positive Root proof.
        from . import host_maintenance
        arguments = match.group(2) or ""
        try:
            tokens = _context_cli_tokens(arguments)
            selected_contracts = [tokens[i + 1].strip("\"'") for i, token in enumerate(tokens[:-1])
                                  if token == "--maintenance-contract"]
            operations = [token for token in tokens if token in {"codex-install", "codex-uninstall"}]
            if len(selected_contracts) != 1 or len(operations) != 1:
                return None
            if validate_selected_maintenance:
                intent = host_maintenance.contract(selected_contracts[0], operations[0], _host_home_path())
                approved_executor, _ = host_maintenance.selected_runtime(intent["executor"])
                if Path(executable).resolve(strict=True) != approved_executor:
                    return None
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            return None
    return match.group(2) or ""


def _trusted_host_maintenance_route(payload: dict[str, Any], *, expected_contract: str | None = None) -> bool:
    """Admit exact Host intent without transferring project authority."""
    from . import host_maintenance
    command = _bash_command(payload)
    operation = _context_call(payload, validate_selected_maintenance=False)[0]
    if command is None or operation not in {"codex-install", "codex-uninstall"}:
        return False
    try:
        filename = _direct_context_option(payload, {"--maintenance-contract"}, digest_only=False,
                                          validate_selected_maintenance=False)
        if filename is None or (expected_contract is not None and
                                Path(filename).resolve() != Path(expected_contract).resolve()):
            return False
        intent = host_maintenance.contract(filename, operation, _host_home_path(), actor=payload)
        selected_executor, _ = host_maintenance.selected_runtime(intent["executor"])
        from . import host_transition
        transition = None
        if host_transition.pending(_host_home_path()):
            transition, before, _after = host_transition.load(_host_home_path(), intent)
            prior = before.get(runtime_identity.MANIFEST_NAME)
        else:
            prior = host_maintenance._installed(_host_home_path())
        if intent.get("installed_runtime_sha256") != (host_maintenance.digest(prior) if prior else "ABSENT"):
            return False
        if operation == "codex-install":
            candidate, manifest = host_maintenance.selected_runtime(intent["candidate"])
            explicit = _direct_context_option(payload, {"--executable"}, digest_only=False,
                                              validate_selected_maintenance=False)
            sha = _direct_context_option(payload, {"--sha256"}, validate_selected_maintenance=False)
            constraint = _direct_context_option(payload, {"--execution-constraint"}, digest_only=False,
                                                validate_selected_maintenance=False)
            if explicit is not None and Path(explicit).resolve() != candidate:
                return False
            if sha is not None and sha != json.loads(manifest)["executable_sha256"]:
                return False
            if constraint != intent.get("execution_constraint"):
                return False
            ownership = (host_maintenance.validate_ownership(before.get(host_maintenance.RECEIPT_NAME), prior, intent)
                         if transition is not None else host_maintenance.ownership(_host_home_path(), prior, intent))
            if ownership.get("execution_constraint") == "luna-only" and constraint != "luna-only":
                return False
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        return False
    command = command.lstrip()
    if command.startswith("& "):
        command = command[2:].lstrip()
    match = re.match(r"^(\"[^\"]+\"|'[^']+'|[^\s]+)(?:\s|$)", command)
    if match is None:
        return False
    token = match.group(1).strip("\"'")
    try:
        selected = Path(token).resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    if selected == selected_executor:
        return True
    trusted = _trusted_thaliris_executable()
    return selected_executor == trusted and selected == _trusted_installed_runner(trusted)


def maintenance_replay_check(root: Path, payload: object, filename: str) -> str:
    """Read-only native replay admission after platform executor verification.

    No pending journal, absent actor field or matching session proves Root.
    This route preserves existing actor fences and checks original Host intent.
    It deliberately returns an explicit result, never an empty fail-open hook.
    """
    prior = core.selected_task(root)
    try:
        if not isinstance(payload, dict) or any(payload.get(key) is not None for key in ("agent_id", "agent_type")) or any(
                payload.get(key) is True for key in ("readonly", "fenced")):
            raise ValueError("HOST_MAINTENANCE_ACTOR_DENIED")
        root = _hook_repository_root(root, payload)
        prior = core.selected_task(root)
        core.select_task(root, _associated_task(root, payload))
        anchor = task_authority.read(root)
        _read_abandoned_child_fence(root)
        _read_abandoned_agent_hashes(root)
        _read_abandoned_spawn_provenance(root)
        if (anchor is not None and _session_id_hash(payload) in anchor["fenced_sessions"] or
                _session_fenced(root, _session_id_hash(payload)) or
                _session_id_hash(payload) in _read_abandoned_owner_hashes(root)):
            raise ValueError("THALIRIS_ABANDONED_ACTOR")
        # An unreadable known ledger is not a new maintenance grant.
        state_path = core._state_path(root)
        if core.selected_task(root) is not None and (state_path.exists() and not state_path.is_file() or managed_task_state(root)[0] == "INVALID_STATE"):
            raise ValueError("THALIRIS_MANAGED_STATE_UNAVAILABLE")
        from . import host_transition
        if not host_transition.pending(_host_home_path()) or not _trusted_host_maintenance_route(
                payload, expected_contract=filename):
            raise ValueError("HOST_TRANSITION_PENDING: exact original maintenance intent required")
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
            "additionalContext": "Exact original Host maintenance replay checked; Host Root identity remains UNKNOWN."}}, separators=(",", ":"))
    except (OSError, RuntimeError, ValueError, TypeError, KeyError):
        diagnostics.failure("dispatch")
        return _permission_deny("THALIRIS_HOST_MAINTENANCE_REPLAY_DENIED")
    finally:
        core.select_task(root, prior)


def is_managed_handler(value: object, event: str) -> bool:
    return value == _managed_handler(event)


def _legacy_managed_handler(value: object, event: str) -> bool:
    """Recognize only the exact legacy handler we generated, never wrappers."""
    expected = {"type": "command", "command": f"context audit-hook {event}", "timeout": 60}
    if value == expected:
        return True
    # Before executable pins were introduced, the generated canonical form
    # used the PATH-relative command.  It remains mechanically identifiable
    # by its complete generated shape and can therefore be upgraded safely.
    if value == {"type": "command", "command": f"{HOOK_COMMAND_PREFIX} {event}", "timeout": 60}:
        return True
    if value == {
        "type": "command",
        "command": f"{HOOK_COMMAND_PREFIX} {event} --managed-hook-abi thaliris-hook-abi-9",
        "timeout": 60,
    }:
        return True
    # A prior generated hook used the then-valid, byte-pinned absolute
    # executable.  Migrate only that exact no-wrapper command after proving the
    # same current pin; do not make a path spelling into a trust decision.
    if isinstance(value, dict) and set(value) == {"type", "command", "timeout"} and value.get("type") == "command" and value.get("timeout") == 60 and isinstance(value.get("command"), str):
        arguments = _context_arguments(value["command"])
        trusted = _trusted_thaliris_executable()
        if arguments == f"audit-hook {event}" and trusted is not None:
            token = _command_token(value["command"])
            if token is not None:
                try:
                    if Path(token).resolve(strict=True) == trusted:
                        return True
                except (OSError, RuntimeError):
                    pass
    # Historical generated SubagentStart entries carried this no-injection
    # marker. It is also recognized only as the exact generated shape.
    return event == "SubagentStart" and value == {**expected, "additionalContextLimit": 0}


def _owned_managed_handler(value: object, event: str) -> bool:
    return is_managed_handler(value, event) or _legacy_managed_handler(value, event)


def _command_token(command: str) -> str | None:
    match = re.match(r"^\s*(\"[^\"]+\"|'[^']+'|[^\s]+)(?:\s+.*?)?\s*$", command)
    if not match:
        return None
    token = match.group(1)
    return token[1:-1] if len(token) >= 2 and token[0] == token[-1] and token[0] in {'\"', "'"} else token


def _absolute_command_token(command: str) -> str | None:
    token = _command_token(command)
    return token if token is not None and (Path(token).is_absolute() or ntpath.isabs(token)) else None


def _wrapped_audit_hook_signature(command: str, event: str) -> bool:
    """Recognize, but never interpret, common shell wrappers around old hooks."""
    wrapper = re.match(
        r"(?is)^\s*(?:cmd(?:\.exe)?(?:\s+/[a-z]+)*\s+/[ck]|(?:powershell|pwsh)(?:\.exe)?\b.*?\s-(?:command|c)\b)",
        command,
    )
    if wrapper is None:
        return False
    # This is deliberately a signature search, not shell parsing: it requires
    # a recognizable Thaliris/context executable and the exact hook event.
    # This recognizes an executable token, not an arbitrary wrapper body. In
    # particular, quoted paths may contain spaces, but their basename must be
    # one we historically generated.  It intentionally does not parse or run
    # the wrapper.
    basename = r"(?:context(?:\.exe)?|thaliris(?:\.exe)?)"
    executable = rf"(?:\"[^\"]*[\\/]{basename}\"|'[^']*[\\/]{basename}'|{basename}(?=$|[\s\"'&])|[a-z]:[^\r\n\"']*[\\/]{basename})"
    signature = rf"(?i)(?:^|[\s\"'&]){executable}\s+audit-hook\s+{re.escape(event)}(?=$|[\s\"'])"
    return re.search(signature, command) is not None


def _ambiguous_legacy_managed_handler(value: object, event: str) -> bool:
    """Identify possible old generated commands that are unsafe to migrate."""
    if is_managed_handler(value, event):
        return False
    if not isinstance(value, dict) or value.get("type") != "command" or not isinstance(value.get("command"), str):
        return False
    command = value["command"]
    # A direct legacy command with a recognizable Thaliris basename and a
    # non-exact shape is never removed automatically. Absolute candidates
    # deliberately do not require a currently valid pin: that is precisely
    # why they need human cleanup. Arbitrary executables are unrelated.
    if re.match(rf"(?i)^\s*(?:context(?:\.exe)?|thaliris(?:\.exe)?)\s+audit-hook\s+{re.escape(event)}(?=$|\s)", command):
        return not _legacy_managed_handler(value, event)
    if _wrapped_audit_hook_signature(command, event):
        return True
    token = _absolute_command_token(command)
    if token is None or ntpath.basename(token).lower() not in {"context", "context.exe", "thaliris", "thaliris.exe"}:
        return False
    tail = re.sub(r"^\s*(?:\"[^\"]+\"|'[^']+'|[^\s]+)\s*", "", command)
    return tail.startswith(f"audit-hook {event}") and not _legacy_managed_handler(value, event)


def legacy_managed_handler_cleanup_required(data: object) -> bool:
    """Whether hooks contain an old-looking command that needs manual cleanup."""
    if not isinstance(data, dict) or not isinstance(data.get("hooks"), dict):
        return False
    for event, entries in data["hooks"].items():
        if event not in HOOK_EVENTS or not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                continue
            if any(_ambiguous_legacy_managed_handler(handler, event) for handler in entry["hooks"]):
                return True
    return False


def merge_hooks(data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Append only missing managed handlers, preserving all user JSON values."""
    merged = json.loads(json.dumps(data))
    hooks = merged.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(".codex/hooks.json hooks must be an object")
    changed = False
    for event, wanted_entries in hook_spec()["hooks"].items():
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError(f".codex/hooks.json hooks.{event} must be an array")
        present = False
        normalized_entries: list[Any] = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                normalized_entries.append(entry)
                continue
            managed = [item for item in entry["hooks"] if _owned_managed_handler(item, event)]
            if not managed:
                normalized_entries.append(entry)
                continue
            if entry == wanted_entries[0]:
                present = True
                normalized_entries.append(entry)
                continue
            # A matcher applies to every handler in an entry. Preserve user
            # handlers unchanged, and isolate the canonical generated entry.
            user_handlers = [item for item in entry["hooks"] if not _owned_managed_handler(item, event)]
            if user_handlers:
                copied = dict(entry)
                copied["hooks"] = user_handlers
                normalized_entries.append(copied)
            changed = True
        if not present:
            normalized_entries.append(wanted_entries[0])
            changed = True
        hooks[event] = normalized_entries
    return merged, changed


def remove_hooks(data: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Remove only Thaliris command handlers, retaining surrounding user entries."""
    cleaned = json.loads(json.dumps(data))
    hooks = cleaned.get("hooks")
    if not isinstance(hooks, dict):
        return cleaned, False
    changed = False
    for event in list(hooks):
        entries = hooks[event]
        if not isinstance(entries, list):
            continue
        kept_entries: list[Any] = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                kept_entries.append(entry)
                continue
            handlers = [handler for handler in entry["hooks"] if not _owned_managed_handler(handler, event)]
            if len(handlers) != len(entry["hooks"]):
                changed = True
            if handlers:
                copied = dict(entry)
                copied["hooks"] = handlers
                kept_entries.append(copied)
        if kept_entries:
            hooks[event] = kept_entries
        else:
            del hooks[event]
    return cleaned, changed


def host_hooks_health(codex_home: Path) -> dict[str, str]:
    """Report disk registration for the stable Host trampoline, never runtime load."""
    path = codex_home / "hooks.json"
    script = codex_home / HOST_HOOK_SCRIPT_NAME
    if codex_home.is_symlink() or path.is_symlink() or script.is_symlink():
        return {"hooks_configured": "UNKNOWN", "host_hook_manual_action_required": "YES"}
    if not path.is_file() or not script.is_file():
        return {"hooks_configured": "NO", "host_hook_manual_action_required": "NO"}
    try:
        if script.read_bytes() != host_hook_script_bytes():
            return {"hooks_configured": "NO", "host_hook_manual_action_required": "YES"}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("hooks"), dict):
            return {"hooks_configured": "UNKNOWN", "host_hook_manual_action_required": "YES"}
    except (OSError, ValueError, json.JSONDecodeError):
        return {"hooks_configured": "UNKNOWN", "host_hook_manual_action_required": "YES"}
    present = True
    manual = False
    # One disk-health observation covers every event with the same pins.
    # Never carry a successful observation into the next call or dispatch.
    verify_pin = cache(_runtime_pin_matches)
    for event in HOOK_EVENTS:
        entries = data["hooks"].get(event)
        if not isinstance(entries, list):
            present = False
            continue
        count = sum(
            1 for entry in entries
            if isinstance(entry, dict) and isinstance(entry.get("hooks"), list)
            for handler in entry["hooks"]
            if _host_hook_command_is_managed(
                handler, event, codex_home, require_current_pin=True, verify_pin=verify_pin
            )
        )
        present = present and count == 1
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                continue
            for handler in entry["hooks"]:
                command = handler.get("command") if isinstance(handler, dict) else None
                if isinstance(command, str) and _looks_host_trampoline(command) and not _host_hook_command_is_managed(handler, event, codex_home):
                    manual = True
    return {
        "hooks_configured": "YES" if present else "NO",
        "host_hook_manual_action_required": "YES" if manual else "NO",
    }


def legacy_project_hook_registration_present(root: Path) -> str:
    """Distinguish old project-scoped Thaliris registration from Host setup."""
    path = root / ".codex" / "hooks.json"
    if not path.exists():
        return "NO"
    if path.is_symlink():
        return "UNKNOWN"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
            return "UNKNOWN"
    except (OSError, ValueError, json.JSONDecodeError):
        return "UNKNOWN"
    hooks = data.get("hooks", {})
    for event in HOOK_EVENTS:
        entries = hooks.get(event)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                continue
            for handler in entry["hooks"]:
                if _owned_managed_handler(handler, event) or _ambiguous_legacy_managed_handler(handler, event):
                    return "YES"
    return "NO"


@dataclass
class RuntimeEvidence:
    """One diagnostic invocation. Never retain records or join child IDs across sessions."""
    current: bool = False
    stale: bool = False
    stale_hash: bool = False
    child_match: bool = False
    pre: bool = False
    post: bool = False
    spawn: bool = False
    guard: bool = False
    blocked: bool = False


def runtime_evidence(root: Path, visit: Callable[[dict, bool], None] | None = None) -> RuntimeEvidence:
    facts = RuntimeEvidence()
    expected = managed_hook_spec_hash()
    for path in (root / ".context" / "audit").glob("*/runtime.json"):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(row, dict):
            facts.stale = True
            continue
        # Registration health requires both stamps. The individual hook
        # observations historically require only the matching hook spec.
        matches = row.get("managed_hook_spec_hash") == expected
        current = matches and row.get("adapter_protocol_version") == CODEX_ADAPTER_PROTOCOL_VERSION
        facts.current |= current
        facts.stale |= not current
        if visit is not None:
            visit(row, current)
        if not matches:
            facts.stale_hash = True
            continue
        events = row.get("events_observed")
        if isinstance(events, dict):
            facts.pre |= events.get("PreToolUse") is True
            facts.post |= events.get("PostToolUse") is True
        tools = row.get("tools_observed")
        if isinstance(tools, list):
            facts.spawn |= "spawn_agent" in tools
        counters = row.get("controller_guard")
        if isinstance(counters, dict):
            facts.guard = True
            try:
                facts.blocked |= int(counters.get("blocked", 0) or 0) > 0
            except (TypeError, ValueError, OverflowError):
                pass
        starts = row.get("subagent_start_agent_id_hashes")
        pretools = row.get("pretool_child_agent_id_hashes")
        if not facts.child_match and isinstance(starts, list) and isinstance(pretools, list):
            ids = {item for item in starts if isinstance(item, str)}
            facts.child_match = any(isinstance(item, str) and item in ids for item in pretools)
    return facts


def hooks_health(root: Path, *, evidence: RuntimeEvidence | None = None) -> dict[str, str]:
    """Report the effective user Host hook registration and local legacy residue."""
    host = host_hooks_health(_host_home_path())
    configured = host["hooks_configured"]
    observed = evidence or runtime_evidence(root)
    status = "UNAVAILABLE" if configured == "NO" else (
        "HEALTHY" if configured == "YES" and observed.current else "UNKNOWN"
    )
    return {
        "status": status,
        "hooks_configured": configured,
        "installed_hook_spec": "CURRENT" if configured == "YES" else ("UNAVAILABLE" if configured == "NO" else "UNKNOWN"),
        "runtime_observed": "YES" if observed.current else "UNKNOWN",
        "current_hook_hash_observed": "YES" if observed.current else ("STALE" if observed.stale else "UNKNOWN"),
        "pretool_child_identity_corroborated": "YES" if observed.child_match else "UNKNOWN",
        "hook_trust_runtime_status": "UNKNOWN",
        "legacy_managed_handler_cleanup": "MANUAL_CLEANUP_REQUIRED" if host["host_hook_manual_action_required"] == "YES" else "NO",
        "legacy_project_hook_registration_present": legacy_project_hook_registration_present(root),
        **managed_executable_health(),
    }


def _association_path(root: Path, identity: str, kind: str = "session") -> Path:
    return core._safe_without_final_symlink(root, f".context/audit/{kind}-tasks/{identity}.json")


def _claim_agent_association(root: Path, task_id: str, agent_hash: str) -> bool:
    """Claim absent navigation exclusively; existing foreign bytes stay intact."""
    try:
        path = _association_path(root, agent_hash, "agent")
        expected = {"version": 1, "task_id": task_id, "agent_id_hash": agent_hash}
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("xb") as stream:
                stream.write((json.dumps(expected, sort_keys=True) + "\n").encode())
                stream.flush()
                os.fsync(stream.fileno())
            from . import repository_association
            repository_association.publish(root, task_id, agent_hash, "agent")
            return True
        except FileExistsError:
            if path.is_file() and json.loads(path.read_bytes()) == expected:
                from . import repository_association
                repository_association.publish(root, task_id, agent_hash, "agent")
                return True
            return False
    except (OSError, ValueError, TypeError):
        return False


def _write_session_association(root: Path, task_id: str, session_hash: str) -> None:
    path = _association_path(root, session_hash)
    prior = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    reused = prior.get("requires_dispatch_id") is True or prior.get("task_id") not in {None, task_id}
    core._atomic_write(path, (json.dumps({"version": 1, "task_id": task_id,
        "session_id_hash": session_hash, "requires_dispatch_id": reused}, sort_keys=True) + "\n").encode())
    from . import repository_association
    repository_association.publish(root, task_id, session_hash, "session")


def _dispatch_identity_required(root: Path, state: dict[str, Any], session_hash: str | None) -> bool:
    path = _association_path(root, session_hash) if session_hash is not None else None
    association = json.loads(path.read_text(encoding="utf-8")) if path is not None and path.is_file() else {}
    return association.get("requires_dispatch_id") is True or any(isinstance(item, dict)
        and item.get("kind") == "pending" and item.get("record", {}).get("session_id_hash") == session_hash
        for item in state.get("dependency_dispositions", [])) or any(
        isinstance(child, dict) and child.get("managed") is False
        and _native_execution_terminal(child)
        and "authorized_sequence" in child and child.get("agent_id_hash") is None
        and child.get("session_id_hash") == session_hash for child in state.get("children", []))


def associate_task(root: Path, task_id: str, session_hash: str, expected_authority: str) -> dict[str, object]:
    """Explicit Controller-selected navigation; no Host identity assurance."""
    if re.fullmatch(r"[0-9a-f]{64}", session_hash) is None:
        raise ValueError("TASK_SESSION_REQUIRED")
    prior = core.selected_task(root)
    try:
        core.select_task(root, task_id)
        with task_authority._lock(root):
            if task_authority.digest(task_authority.path(root)) != expected_authority:
                raise ValueError("TASK_AUTHORITY_CHANGED")
            record = task_authority.check(root)
            if record is None or _session_fenced(root, session_hash):
                raise ValueError("TASK_ASSOCIATION_NOT_ACTIVE")
            _write_session_association(root, task_id, session_hash)
        return {"ok": True, "task_id": task_id, "host_actor_assurance": "UNKNOWN"}
    finally:
        core.select_task(root, prior)


def _associated_task(root: Path, payload: dict[str, Any]) -> str | None:
    # Exact child identities retain their own task even if the parent session
    # starts another independent task. Late events cannot activate its new task.
    agent_hash = _identity_hash(payload.get("agent_id"))
    session_hash = _session_id_hash(payload)
    for identity, kind in ((agent_hash, "agent"), (session_hash, "session")):
        if identity is None:
            continue
        path = _association_path(root, identity, kind)
        if not path.is_file():
            continue
        value = json.loads(path.read_text(encoding="utf-8"))
        task_id = value.get("task_id") if isinstance(value, dict) and value.get("version") == 1 else None
        if not isinstance(task_id, str) or str(uuid.UUID(task_id)) != task_id:
            raise ValueError("TASK_ASSOCIATION_INVALID")
        return task_id
    return None


class _HookLexicon:
    def __init__(self) -> None:
        self.splits: dict[tuple[str, str, bool], tuple[list[str] | None, list[str]]] = {}
        self.prefixes: dict[tuple[str, str], list[str]] = {}
        self.writes: dict[tuple[str, bool], bool] = {}


_hook_lexicon: ContextVar[_HookLexicon | None] = ContextVar("thaliris_hook_lexicon", default=None)


def handle_hook(root: Path, event: str, payload: object, managed_hook_abi: str | None = None) -> str:
    # Only lexical results are reusable. Never retain command text between
    # events or share authority, path or identity decisions between checks.
    lexicon = _HookLexicon()
    token = _hook_lexicon.set(lexicon)
    try:
        return _handle_hook(root, event, payload, managed_hook_abi)
    finally:
        lexicon.splits.clear()
        lexicon.prefixes.clear()
        lexicon.writes.clear()
        _hook_lexicon.reset(token)


def _handle_hook(root: Path, event: str, payload: object, managed_hook_abi: str | None) -> str:
    # Literal observation text is data, even when it names apply_patch or a
    # protected path. Normalize before deny-only scans, then pass the same
    # command through every existing identity, authority and lifecycle check.
    from . import observation_transport
    tool_input = payload.get("tool_input") if isinstance(payload, dict) else None
    if (event == "PreToolUse" and isinstance(tool_input, dict)
            and isinstance(tool_input.get("cmd"), str) and isinstance(tool_input.get("command"), str)
            and any("--authority-json" in tool_input[key] for key in ("cmd", "command"))):
        return _permission_deny(_START_LITERAL_REQUIRED)
    try:
        normalized = _inline_observation_transport(payload) if event == "PreToolUse" else None
    except observation_transport.UnsupportedShellQuote:
        if "--authority-json" in (_bash_command(payload) or ""):
            return _permission_deny("THALIRIS_UNSUPPORTED_SHELL_QUOTE: use --authority-contract FILE or JSON Unicode escapes in the contract")
        return _permission_deny("THALIRIS_UNSUPPORTED_SHELL_QUOTE: use --input FILE or JSON Unicode escapes in inline JSON")
    if normalized is None:
        if (event == "PreToolUse" and isinstance(payload, dict)
                and "--authority-json" in (_bash_command(payload) or "")
                and _context_operation(payload) == "task-start"
                and _direct_context_option_values(payload, {"--authority-json"})):
            return _permission_deny(_START_LITERAL_REQUIRED)
        return _handle_hook_routed(root, event, payload, managed_hook_abi)
    routed = normalized
    if _context_operation(routed) == "task-start" and not _bind_inline_start_session(routed, managed_hook_abi):
        return _permission_deny("THALIRIS_TASK_START_SESSION_CONFLICT: use the installed pinned runner in the current Controller session and omit task and session selectors.")
    result = _handle_hook_routed(root, event, routed, managed_hook_abi)
    if result:
        output = json.loads(result)
        specific = output.get("hookSpecificOutput", {})
        if specific.get("permissionDecision") == "deny":
            return result
        # Preserve any exact identity additions made by the normal child path.
        updated = specific.get("updatedInput", routed["tool_input"])
        specific["updatedInput"] = updated
        specific["hookEventName"] = "PreToolUse"
        specific["permissionDecision"] = "allow"
        output["hookSpecificOutput"] = specific
        return json.dumps(output, ensure_ascii=False, separators=(",", ":"))
    return _pre_tool_updated_input_output(routed["tool_input"])


def _bind_inline_start_session(routed: dict[str, Any], managed_hook_abi: str | None) -> bool:
    """Add navigation to the copied invocation before ordinary admission checks."""
    from . import xhost
    session = routed.get("session_id")
    if (managed_hook_abi != MANAGED_HOOK_ABI or not _controller_context_recipient(routed)
            or not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", session)
            or not _direct_context_option(routed, {"--root"}, digest_only=False)
            or _direct_context_option_values(routed, {"--task-id", "--authority-contract"})
            or not xhost.pinned_controller_command(routed)):
        return False
    supplied = _direct_context_option_values(routed, {"--session-id"})
    if supplied:
        return supplied == [session]
    command = _bash_command(routed)
    arguments = _context_arguments(command)
    if not arguments:
        return False
    start = command.rindex(arguments)
    key = "command" if routed["tool_input"].get("command") else "cmd"
    routed["tool_input"][key] = command[:start] + f"--session-id {session} " + command[start:]
    return True


def _inline_observation_transport(payload: object) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    command = _bash_command(payload)
    if command is None or _context_arguments(command) is None:
        return None
    from . import observation_transport
    prefix = command[:len(command) - len(command.lstrip())]
    direct = command.lstrip()
    if direct.startswith("& "):
        prefix += "& "
        direct = direct[2:]
    powershell = _maintenance_shell_dialect(payload) == "powershell"
    if powershell:
        observation_transport.reject_unsafe_powershell_quotes(direct)
    operation = _context_call(payload)[0]
    option = observation_transport.INLINE_OPTIONS.get(operation)
    if option is None:
        return None
    normalized = observation_transport.literal_object_argument(direct, powershell=powershell, option=option)
    if normalized is None and operation == "task-observe":
        normalized = observation_transport.literal_text_arguments(direct, powershell=powershell)
    if normalized is None:
        return None
    original = payload.get("tool_input")
    if not isinstance(original, dict):
        return None
    key = next((name for name in ("command", "cmd") if original.get(name) == command), None)
    if key is None:
        return None
    updated = {**original, key: prefix + normalized}
    routed = {**payload, "tool_input": updated}
    if _context_call(routed)[0] != operation:
        return None
    return routed


def _handle_hook_routed(root: Path, event: str, payload: object, managed_hook_abi: str | None = None) -> str:
    if not isinstance(payload, dict):
        return ""
    from . import xhost
    if (foreign_session.marker() == f"{foreign_session.MARKER_ENV}=1"
            or xhost.has_selector(_session_id_hash(payload))):
        # A receiver is never a Controller routing/telemetry source. Resolve
        # only its current workspace and the exact pre-registered foreign ID.
        output = xhost.incoming_hook(_hook_repository_root(root, payload), event, payload)
        if output is not None:
            return output
    if event == "PreToolUse":
        tool = payload.get("tool_name") or payload.get("tool")
        normalized = _tool_basename(tool) if isinstance(tool, str) else ""
        mutating = (_obvious_write_attempt(payload, broad=True) or _obvious_mutation_tool(normalized)
            or _context_operation(payload) in _CHILD_CONTEXT_MUTATIONS)
        if payload.get("fenced") is True:
            return _permission_deny("THALIRIS_FENCED_ACTOR: fenced management cannot regain grants through missing task evidence")
        role = _native_agent_roles().get(_native_spawn_agent_type({"tool_input": payload}), "unknown")
        binding = roles.get_codex_binding(role)
        if _context_operation(payload) in _CHILD_LEDGER_APPENDS and not _obvious_write_attempt(payload, broad=True):
            mutating = False
        if role in roles.EXTERNAL_RELAYS:
            # Only this exact, previously authorized transport operation can pass.
            # Binding, fences and the command line are checked under the selected task.
            if _context_operation(payload) != "xhost-run":
                return _permission_deny("XHOST_RELAY_ONLY: run only the assigned relay_command.")
            mutating = False
        if mutating and (payload.get("readonly") is True or binding is not None and not binding.repo_write_allowed):
            return _permission_deny("THALIRIS_READONLY_ACTOR: this known role remains readonly even when task association or authority is unavailable")
    try:
        root = _associated_repository_root(root, payload)
    except (OSError, ValueError, TypeError, KeyError):
        diagnostic = "THALIRIS_REPOSITORY_ASSOCIATION_UNKNOWN: exact actor navigation is ambiguous, stale or unavailable; no repository was selected"
        if event == "PreToolUse":
            if (_context_operation(payload) in _MANAGED_TASK_READS | {"task-start"}
                    or _managed_control_dependency(payload, root)
                    or mutating and (_managed_spawn_requested({"tool_input": payload})
                                     or _session_associated_managed_actor(root, payload))
                    or normalized in _COLLABORATION_TOOL_NAMES
                    and (_managed_spawn_requested({"tool_input": payload})
                         or normalized == "wait_agent" and _managed_wait_dependency(root, payload))):
                return _permission_deny(diagnostic)
            return ""
        return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": diagnostic}}) if event == "PostToolUse" else ""
    prior = core.selected_task(root)
    try:
        selected = _associated_task(root, payload)
        if selected is None and _controller_actor_assurance(payload) == "CONTROLLER":
            # A certified adapter may retain an explicitly selected in-process
            # operation context. This never reads workspace state to choose.
            selected = prior
        # An exact CLI selector is intentional navigation, not automatic
        # workspace adoption, and does not override a known child association.
        requested = (None if event == "PreToolUse" and _execution_wait_retrieval(payload)
                     else _direct_context_option(payload, {"--task-id"}, digest_only=False))
        if requested is not None:
            if payload.get("agent_id") is not None and selected != requested:
                return _permission_deny("THALIRIS_CHILD_TASK_ASSOCIATION_CONFLICT") if event == "PreToolUse" else ""
            selected = requested
        core.select_task(root, selected)
        prompt_pending = False
        if event == "PreToolUse" and selected is not None and payload.get("agent_id") is not None:
            _best_effort_record(_observe_child_turn_reuse, root, payload)
        if event == "PreToolUse" and selected is not None:
            agent_hash = _identity_hash(payload.get("agent_id"))
            if agent_hash is not None:
                if agent_hash in _read_abandoned_agent_hashes(root):
                    return _permission_deny("THALIRIS_ABANDONED_ROLE_SESSION: this exact native role session remains fenced")
                if (mutating and core._load_state(root).get("status") != "ACTIVE"
                        and (_association_path(root, agent_hash, "agent").is_file()
                             or _managed_spawn_requested({"tool_input": payload}))):
                    return _permission_deny("THALIRIS_CLOSED_ROLE_SESSION: a closed task grants no managed writes; native identity reuse does not reactivate its authority")
                # Deny-only role/fence evidence must survive damaged authority;
                # this diagnostic read never enables a managed operation.
                try:
                    ledger = _load_lifecycle(_lifecycle_path(root, selected), selected, verify_authority=False)
                except (OSError, ValueError, TypeError, KeyError):
                    # Unavailable deny-only evidence must still reach the normal
                    # binding diagnostic and ordinary mutation guard below.
                    ledger = {"children": []}
                known = [child for child in ledger["children"] if isinstance(child, dict)
                    and child.get("agent_id_hash") == agent_hash and child.get("managed") is True
                    and child.get("handoff_bound") is True and isinstance(child.get("handoff_id"), str)
                    and child.get("agent_type") in _native_agent_roles()
                    and _native_agent_roles()[child["agent_type"]] == child.get("role")]
                if len(known) == 1:
                    # Hint only. Delivery rechecks the exact binding under the authority lock.
                    prompt_pending = known[0].get("work_prompt_pending") is True
                    binding = roles.get_codex_binding(known[0]["role"])
                    if mutating and binding is not None and not binding.repo_write_allowed:
                        return _permission_deny("THALIRIS_READONLY_ACTOR: the known handoff role remains readonly despite missing fields or damaged authority")
                    if mutating and known[0].get("parallel_readonly") is True:
                        return _permission_deny("THALIRIS_READONLY_ACTOR: this dispatch was admitted read-only. Repository writes require a separate authorized handoff.")
                    expected = known[0]
                    if mutating and _native_execution_terminal(expected):
                        return _permission_deny("THALIRIS_TERMINAL_ROLE_SESSION: native terminal evidence closes this handoff's execution; later work needs its own authorization")
                    profile = _native_spawn_agent_type({"tool_input": payload})
                    conflict = (any(payload.get(key) is not None for key in ("agent_type", "agentType"))
                        and profile != expected["agent_type"])
                    conflict = conflict or any(payload.get(key) is not None and _identity_hash(payload[key]) != expected.get(field)
                        for key, field in (("session_id", "session_id_hash"), ("turn_id", "turn_id_hash")))
                    if mutating and conflict:
                        statuses, hashes = _child_binding_field_statuses(ledger, payload, None)
                        _best_effort_record(_record_bound_role_session_denial, root, payload,
                            {"field_status": statuses, "identity_hashes": hashes})
                        return _permission_deny("THALIRIS_BOUND_ROLE_SESSION_REQUIRED: supplied fields contradict this exact known handoff identity")
                    if expected["role"] in roles.EXTERNAL_RELAYS:
                        from . import xhost
                        return xhost.relay_output(root, payload, managed_hook_abi)
        if event == "PreToolUse" and role in roles.EXTERNAL_RELAYS:
            return _permission_deny("XHOST_RELAY_ONLY: no exact live transport binding.")
        output = _handle_hook_selected(root, event, payload, managed_hook_abi)
        if event == "PreToolUse" and normalized in {"list_agents", "wait_agent", "interrupt_agent", "close_agent"}:
            # Interpret the actual decision, rather than the presence of prose
            # or an updated input, before retaining a callback correlation.
            try:
                decision = json.loads(output).get("hookSpecificOutput", {}).get("permissionDecision") if output else None
            except (ValueError, TypeError, AttributeError):
                decision = "deny"
            if decision != "deny":
                if normalized == "wait_agent":
                    wait_decision = _managed_wait_guard(root, payload)
                    if wait_decision:
                        return wait_decision
                _best_effort_record(_record_native_status_call, root, payload, normalized)
        if prompt_pending:
            return _child_work_output(root, event, payload, output)
        return output
    except (OSError, ValueError, TypeError, KeyError):
        if event == "PreToolUse" and (_managed_control_dependency(payload, root)
                or normalized == "wait_agent" and _managed_wait_dependency(root, payload)
                or _controller_actor_assurance(payload) == "CHILD" and _obvious_write_attempt(payload)):
            return _permission_deny("THALIRIS_TASK_ASSOCIATION_UNKNOWN: managed control requires an explicit intact task association")
        return ""
    finally:
        core.select_task(root, prior)


def _collaboration_targets(rows: list[dict[str, Any]], payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Resolve tool inputs only. Native status still requires the exact observed name."""
    tool_input = _delegation_input(payload)
    target = next((tool_input[key] for key in ("target", "agent_id", "id", "task_id", "task_name")
                   if isinstance(tool_input.get(key), str)), None)
    if not target:
        return []
    target_hash = _identity_hash(target)
    names = {target_hash}
    tool = _tool_basename(payload.get("tool_name") or payload.get("tool") or "")
    # V2 accepts Controller-relative task paths. A child has a different
    # base, and its parent-message authorization remains exact and separate.
    if (tool in {"followup_task", "send_message"} and tool_input.get("target") == target
            and not target.startswith("/") and _controller_actor_assurance(payload) != "CHILD"):
        names.add(_identity_hash("/root/" + target))
    # An exact thread ID can also rule out followup, never prove V2 status.
    return [row for row in rows if isinstance(row, dict) and (
        row.get("task_name_hash") in names or row.get("native_agent_id_hash") == target_hash
        or (row.get("agent_id_hash") == target_hash
            and (tool == "followup_task" or row.get("task_name_hash") is None)))]


def _managed_collaboration_target(root: Path, payload: dict[str, Any]) -> bool:
    """Deny-only target evidence; unknown native targets gain no binding."""
    task_id = _active_task_id(root)
    if task_id is None:
        return _session_associated_managed_actor(root, payload)
    try:
        state = _load_lifecycle(_lifecycle_path(root, task_id), task_id, verify_authority=False)
    except (OSError, ValueError, TypeError, KeyError):
        return False
    actor_hash = _identity_hash(payload.get("agent_id"))
    if actor_hash is not None and any(child.get("managed") is True and child.get("handoff_bound") is True
            and child.get("agent_id_hash") == actor_hash for child in state["children"]):
        return True
    return bool(_collaboration_targets(state["children"] + _pending_reservations(state), payload))


def _managed_wait_dependency(root: Path, payload: dict[str, Any]) -> bool:
    """Deny-only caller or target evidence when repository or task navigation fails."""
    from . import repository_association
    actor = _identity_hash(payload.get("agent_id"))
    nested = any(payload.get(key) is not None for key in ("agent_id", "agent_type", "agentType"))
    if nested:
        if _managed_spawn_requested({"tool_input": payload}):
            return True
        kind, caller = "agent", actor
    else:
        kind, caller = "session", _session_id_hash(payload)
    if caller is not None and repository_association.has_actor_record(kind, caller):
        return True
    targets = _delegation_input(payload).get("targets")
    target_hashes = ({_identity_hash(target) for target in targets if isinstance(target, str) and target}
                     if isinstance(targets, list) else set())
    if any(repository_association.has_actor_record("agent", target) for target in target_hashes):
        return True
    try:
        task_id = _associated_task(root, payload)
    except (OSError, ValueError, TypeError, KeyError):
        task_id = None
    task_id = task_id or _active_task_id(root)
    if task_id is None:
        return False
    try:
        state = _load_lifecycle(_lifecycle_path(root, task_id), task_id, verify_authority=False)
    except (OSError, ValueError, TypeError, KeyError):
        return _session_associated_managed_actor(root, payload)
    if not nested:
        owner = state.get("owner_session_id_hash") or _pending_controller_owner(state)
        if owner is not None and owner == caller:
            return True
    for row in state["children"]:
        if isinstance(row, dict) and row.get("managed") is True:
            if (actor is not None and row.get("agent_id_hash") == actor
                    or target_hashes.intersection({row.get("agent_id_hash"), row.get("task_name_hash")})):
                return True
    return any(target_hashes.intersection({row.get("native_agent_id_hash"), row.get("task_name_hash")})
               for row in _pending_reservations(state))


def _session_associated_managed_actor(root: Path, payload: dict[str, Any]) -> bool:
    """Recover deny-only child identity from intact same-session task evidence."""
    session_hash = _session_id_hash(payload)
    agent_hash = _identity_hash(payload.get("agent_id"))
    turn_hash = _turn_id_hash(payload)
    if session_hash is None or agent_hash is None or turn_hash is None:
        return False
    try:
        association = json.loads(_association_path(root, session_hash).read_text(encoding="utf-8"))
        if not isinstance(association, dict):
            return False
        task_id = association.get("task_id")
        if (association.get("version") != 1 or association.get("session_id_hash") != session_hash
                or not isinstance(task_id, str) or str(uuid.UUID(task_id)) != task_id):
            return False
        prior = core.selected_task(root)
        try:
            core.select_task(root, task_id)
            state = core._load_state(root, active=True)
            authority = task_authority.check(root)
            if state.get("task_id") != task_id or authority is None or authority.get("task_id") != task_id:
                return False
            ledger = _load_lifecycle(_lifecycle_path(root, task_id), task_id, verify_authority=False)
        finally:
            core.select_task(root, prior)
        return any(isinstance(child, dict) and child.get("managed") is True
            and child.get("handoff_bound") is True and child.get("agent_id_hash") == agent_hash
            and child.get("session_id_hash") == session_hash and child.get("turn_id_hash") == turn_hash
            for child in ledger["children"])
    except (OSError, ValueError, TypeError, KeyError):
        return False


def _managed_control_dependency(payload: dict[str, Any], root: Path) -> bool:
    tool = payload.get("tool_name") or payload.get("tool")
    normalized = _tool_basename(tool) if isinstance(tool, str) else ""
    operation = _context_operation(payload)
    return (operation in _CHILD_CONTEXT_MUTATIONS and operation != "task-start"
        or operation == "task-start" and bool(_direct_context_option_values(payload, {"--authority-json"}))
        or operation in IDENTITY_INJECTED_OPERATIONS
        or _compound_identity_operation(payload) is not None
        or _compound_invalid_state_mutation(payload)
        or normalized == "Agent"
        or normalized in _FRESH_CHILD_REUSE_TOOL_NAMES | {"interrupt_agent", "close_agent"}
        and (_managed_spawn_requested({"tool_input": payload}) or _managed_collaboration_target(root, payload))
        or normalized == "spawn_agent" and _managed_spawn_requested(payload)
        or _control_state_write_target(payload, root) is not None)


def _handle_hook_selected(root: Path, event: str, payload: object, managed_hook_abi: str | None = None) -> str:
    """Apply mechanical guard/lifecycle rules and record hash-only telemetry."""
    try:
        if event not in HOOK_EVENTS or not isinstance(payload, dict):
            return ""
        if event == "PreToolUse":
            if payload.get("fenced") is True:
                return _permission_deny("THALIRIS_FENCED_ACTOR")
            foreign = _foreign_pre_tool_decision(root, payload)
            if foreign is not None:
                return foreign
            tool = payload.get("tool_name") or payload.get("tool")
            normalized = _tool_basename(tool) if isinstance(tool, str) else ""
            if normalized in _CONTROLLER_EXECUTION_TOOL_NAMES and _release_maintenance_attempt(payload):
                return _release_maintenance_output(root, payload, managed_hook_abi)
            if payload.get("readonly") is True and not (
                _context_operation(payload) in _CHILD_LEDGER_APPENDS and not _obvious_write_attempt(payload, broad=True)
            ) and (
                _obvious_write_attempt(payload, broad=True) or _obvious_mutation_tool(normalized)
                or _context_operation(payload) in _CHILD_CONTEXT_MUTATIONS
                or normalized in _DELEGATION_TOOL_NAMES and not (
                    normalized == "send_message" and _bound_child_parent_message(root, payload))
            ):
                return _permission_deny("THALIRIS_READONLY_ACTOR")
        try:
            anchor = task_authority.read(root)
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            if event == "PreToolUse" and _exact_standalone_controller_instructions_request(payload):
                return _pre_tool_output(payload, root, managed_hook_abi)
            raise
        if anchor is not None and (_session_id_hash(payload) in anchor["fenced_sessions"] or
                _identity_hash(payload.get("agent_id")) in anchor["fenced_agents"]):
            return _permission_deny("THALIRIS_ABANDONED_ACTOR") if event == "PreToolUse" else ""
        if event == "PreToolUse":
            try:
                if _context_operation(payload) == "task-recover-authority":
                    if _controller_actor_assurance(payload) == "CHILD":
                        return _permission_deny("THALIRIS_CHILD_AUTHORITY_MUTATION")
                elif _managed_control_dependency(payload, root) and _context_operation(payload) not in {"codex-install", "codex-uninstall", _CATALOG_REFRESH_OPERATION, "controller-instructions"}:
                    try:
                        task_authority.check(root)
                    except task_authority.ExecutionConstraintUnsatisfied as exc:
                        # Integrity is still checked; only close-out that
                        # dispatches nothing passes an unmet constraint.
                        if _context_operation(payload) not in _CONSTRAINT_EXEMPT_OPERATIONS:
                            return _permission_deny(f"THALIRIS_EXECUTION_CONSTRAINT_UNSATISFIED: {str(exc)[:160]}; restore an installation that satisfies the frozen constraint, or task-abandon / task-close")
                        task_authority.check(root, enforce_execution_constraint=False)
            except (OSError, ValueError, KeyError, TypeError):
                return _permission_deny("THALIRIS_TASK_AUTHORITY_CONFLICT: preserve the external authority and task evidence; a Controller must resolve this conflict.")
        if event == "PreToolUse" and _offline_administration_requested(payload):
            return _permission_deny("THALIRIS_OFFLINE_ADMINISTRATION_REQUIRES_DISCONNECTED_INTEGRATION: automated actors cannot use offline administrative recovery while integration is present.")
        if payload.get("agent_id") is not None and event in {"PreToolUse", "PostToolUse", "SubagentStart", "SubagentStop"}:
            try:
                if _abandoned_child_fenced(root, payload):
                    return _permission_deny("THALIRIS_ABANDONED_ROLE_SESSION: this native role session belongs to an abandoned managed task.") if event == "PreToolUse" else ""
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                if event == "PreToolUse":
                    return _permission_deny("THALIRIS_ABANDONED_ROLE_SESSION_FENCE_UNAVAILABLE")
        if event == "PreToolUse":
            try:
                if _session_fenced(root, _session_id_hash(payload)):
                    return _permission_deny("THALIRIS_ABANDONED_SESSION: this native session belongs to an abandoned managed task.")
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                return _permission_deny("THALIRIS_ABANDONED_SESSION_FENCE_UNAVAILABLE")
        if payload.get("fenced") is not True:
            # Diagnostic only, after the fence and abandoned-actor checks so a
            # fenced actor records nothing: every decision below keeps its own
            # fail-closed handling of the same missing fields.
            _best_effort_record(_record_hook_shape_gap, root, event, payload)
            if event == "PreToolUse":
                _best_effort_record(_record_collaboration_tool_name, root, payload)
        if event == "SubagentStart":
            return _subagent_start_output(root, payload)
        if event == "SubagentStop":
            try:
                result = _record_subagent_stop(root, payload)
                return result if isinstance(result, str) else ""
            except Exception:
                # No recovery advice may block a child without a committed receipt.
                return ""
        if event == "PreToolUse" and normalized in _FRESH_CHILD_REUSE_TOOL_NAMES:
            target = _managed_handoff_target(root, payload)
            if target is not None and target.get("stop_observed") is not None:
                if normalized == "followup_task":
                    return _permission_deny(_stopped_followup_reason(target))
                return _permission_deny(
                    "THALIRIS_CHILD_STOP_OBSERVED: SubagentStop observed for this child. "
                    "send_message cannot wake an idle V2 child. Use list_agents once to check native status, "
                    "then close_agent if idle or completed, or spawn a fresh named-role child with fork_turns=\"none\" and a new handoff.")
        if payload.get("agent_id") is not None or payload.get("agent_type") is not None:
            if event == "PreToolUse":
                return _child_pre_tool_output(root, payload)
            _best_effort_record(_record_child_runtime_event, root, payload, event)
            tool = payload.get("tool_name") or payload.get("tool")
            if (event == "PostToolUse" and isinstance(tool, str)
                    and _tool_basename(tool) in _OBSERVED_EXECUTION_TOOL_NAMES + _COLLABORATION_TOOL_NAMES):
                _best_effort_record(_record_execution_observation, root, payload)
            if event == "PostToolUse" and isinstance(tool, str):
                child = _live_managed_child(root, payload)
                if child is not None:
                    _best_effort_record(_reconcile_lifecycle_post_tool, root, payload, _tool_basename(tool))
                    if child.get("work_prompt_pending") is True:
                        return _child_work_output(root, event, payload)
            if event == "SessionStart" and payload.get("source") in {"startup", "resume", "clear", "compact"}:
                return _child_work_output(root, event, payload, pending_only=payload["source"] != "compact")
            if event == "UserPromptSubmit" and isinstance(payload.get("prompt"), str):
                return _child_work_output(root, event, payload)
            return ""
        if event == "PreToolUse":
            tool = payload.get("tool_name") or payload.get("tool")
            if isinstance(tool, str) and _tool_basename(tool) == "spawn_agent":
                decision = _pre_tool_output(payload, root, managed_hook_abi)
                _best_effort_record(_record_runtime_event, root, payload, event, tool)
                return decision
            return _pre_tool_output(payload, root, managed_hook_abi)
        if event == "SessionStart":
            if foreign_session.marker() is not None:
                # An agent-started session is not a Controller: no Controller
                # guidance, no navigation pointers, no session telemetry.
                return _foreign_session_start_output(payload)
            _best_effort_record(_record_session_start, root, payload)
            return _session_start_output(root, payload)
        if event == "UserPromptSubmit":
            from . import maintenance_capability
            _best_effort_record(maintenance_capability.observe_prompt, _host_home_path(), payload, managed_hook_abi)
            try:
                return _record_prompt_telemetry(root, payload, anchor)
            except Exception:
                # Telemetry and the optional delivery cursor remain best effort.
                return ""
        if event == "PostToolUse":
            tool = payload.get("tool_name") or payload.get("tool")
            if isinstance(tool, str) and _tool_basename(tool) in _COLLABORATION_TOOL_NAMES:
                _best_effort_record(_record_runtime_event, root, payload, event, tool)
                _best_effort_record(_record_execution_observation, root, payload)
                if _controller_actor_assurance(payload) == "CONTROLLER" or task_authority.check(root) is not None:
                    _best_effort_record(_reconcile_lifecycle_post_tool, root, payload, _tool_basename(tool))
                if _tool_basename(tool) in _DELEGATION_TOOL_NAMES:
                    _best_effort_record(_record_delegation_telemetry, root, payload)
            if isinstance(tool, str) and _tool_basename(tool) in _OBSERVED_EXECUTION_TOOL_NAMES:
                _best_effort_record(_record_execution_observation, root, payload)
                attestation = _post_init_attestation(root, payload, managed_hook_abi)
                if attestation:
                    return attestation
            _best_effort_record(_record_controller_tool_output, root, payload)
            return _controller_evidence_context(root, payload)
        # Stop has no production policy role. It neither invokes a model nor
        # blocks or corrects the Controller.
        return ""
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return _permission_deny("THALIRIS_TASK_AUTHORITY_UNAVAILABLE") if event == "PreToolUse" and _managed_control_dependency(payload, root) else ""


def _best_effort_record(function: Any, *args: Any, **kwargs: Any) -> None:
    """Persist observation without coupling audit availability to policy."""
    try:
        function(*args, **kwargs)
    except Exception:
        pass


def _controller_evidence_context(root: Path, payload: dict[str, Any], *, compact: bool = False) -> str:
    """Deliver changed evidence before the next Controller decision."""
    with task_authority._lock(root):
        return _controller_evidence_delta(root, payload, compact=compact)


def _retry_return(child: dict) -> bool:
    diagnostic = child.get("claim_ingest") or {}
    return any(str(diagnostic.get(field, "")).startswith("error:") for field in ("claims", "usage"))


_STATUS_TOOLS = {"wait_agent", "list_agents", "interrupt_agent", "close_agent"}


def _collect_stopped_returns(root: Path, ledger: dict, payload: dict, results: list, *, retry: bool) -> bool:
    """Join exact completions to the snapshot before projecting *any* claim.

    A matching Stop and list body may both predate the final response.
    Consult the bounded index once per Stop, then only on explicit snapshots
    or reentry. A still-visible live turn always wins over history.
    """
    session = payload.get("session_id")
    if (not isinstance(session, str) or len(session) != 36 or not _controller_context_recipient(payload)
            or not lifecycle_stamp_compatible(ledger)):
        return False
    live = {id(row) for row, status, _ in results if _native_terminal_status(status) in {"pending_init", "running"}}
    candidates = [row for row in ledger["children"] if isinstance(row, dict)
                  and row.get("managed") is True and row.get("handoff_bound") is True
                  and type(row.get("stop_observed")) is int and (retry or "stop_lookup" not in row)
                  and id(row) not in live and not row.get("native_status_conflict")
                  and (row.get("native_status_identity_scope") != "exact_turn" or _retry_return(row))
                  and row.get("native_terminal_status") in {None, "pending_init", "running", "not_found", "completed"}
                  and not row.get("native_turn_identity_unknown") and not row.get("external")
                  and row.get("management_disposition") != _DISPOSED
                  and _parent_binding_matches(ledger, row, require_live=False)]
    if not candidates or _session_fenced(root, _identity_hash(session)) or _undisposed_identity_conflicts(ledger):
        return False
    from . import native_returns
    # Missing rollouts must not pin the first page. Read fresh Stops first,
    # then the least recently checked page on explicit snapshots.
    rotate = len(candidates) > native_returns.BATCH_LIMIT and retry
    candidates.sort(key=lambda row: row.get("stop_lookup", 0))
    candidates = candidates[:native_returns.BATCH_LIMIT]
    roots = {row.get("handoff_id"): row for row in ledger["children"] if row.get("depth") == 1}
    found = native_returns.completed_turns(_host_home_path(), session, candidates, roots)
    mark = rotate or any("stop_lookup" not in row for row in candidates)
    if mark:
        ledger["sequence"] += 1
    for child in candidates:
        if mark:
            child["stop_lookup"] = ledger["sequence"]
        if result := found.get(child["agent_id_hash"]):
            recorded = _record_native_terminal(ledger, child, "completed", "task_complete")
            if not (result["completed"] or "").strip():
                # An exact empty result cannot certify an older snapshot's text.
                if child.get("native_return_ref"):
                    child["native_status_conflict"] = True
                else:
                    child["native_return_ref"] = None
            results.append((child, result, recorded))
    return mark or bool(found)


def _commit_native_results(root: Path, task_id: str, ledger: dict, results: list, source: str) -> bool:
    path = _lifecycle_path(root, task_id)
    entries = _terminal_result_entries(results)
    task, projected = _record_child_results(root, task_id, ledger, entries, source) if entries else (None, [])
    _write_child_result(root, task, path, ledger, *(entry[0] for entry in entries), projected=projected)
    return task is not None


def _controller_evidence_delta(root: Path, payload: dict[str, Any], *, compact: bool) -> str:
    task_id = core.selected_task(root)
    session_hash = _session_id_hash(payload)
    if session_hash is None or task_id is None or active_controller_owner(root, task_id) != session_hash:
        return ""
    operation = _context_operation(payload) if not compact else None
    reentry = compact or operation == "task-recovery"
    if reentry and not _reentry_allowed(root, payload, session_hash):
        return ""
    anchor = task_authority.check(root)
    state = core._load_state(root)
    try:
        ledger = _load_lifecycle(_lifecycle_path(root, task_id), task_id)
        tool = payload.get("tool_name") or payload.get("tool")
        results = []
        if (anchor and state.get("status") == "ACTIVE" and not (isinstance(tool, str) and _tool_basename(tool) in _STATUS_TOOLS)
                and _collect_stopped_returns(root, ledger, payload, results, retry=reentry)
                and _commit_native_results(root, task_id, ledger, results, "task_complete")):
            state = core._load_state(root)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        ledger = {}
    try:
        lines = verification_lines(root, state, anchor["contract"] if anchor is not None else None)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        # An unreadable standing is surfaced, never treated as green.
        lines = {"Verification": {"status": "UNKNOWN"}} if state.get("checks") else {}
    continuity = state.get("evidence_continuity") or {}
    packet = {"task_revision": state["revision"]}
    # Some Native Hosts supply an opaque spawn message to Hooks. A bound
    # lifecycle handoff then exists without a readable selected marker. Expose
    # that mechanical gap to the Controller; never decrypt, guess relevance or
    # silently claim its observations are durably associated.
    handoffs = {item["id"]: item for item in continuity.get("handoffs", [])}
    unassociated = []
    pending_stop = 0
    # A fresh bootstrap has no owner yet. Its task-start callback is the
    # first place to report a configuration problem to the checked owner.
    managed_entry = compact or (
        operation in {"task-start", "codex-bootstrap"} and _direct_context_root(payload) == root
        and _reentry_allowed(root, payload, session_hash))
    owner_hint = ""
    if managed_entry and anchor and anchor["status"] == "ACTIVE":
        owner_hint = "\n".join(filter(None, (work_prompts.owner_notice(root), _role_notice(root, anchor))))
        if (payload.get("source") == "resume" if compact else operation == "task-start"):
            from .usage_projection import context_hint
            owner_hint = "\n".join(filter(None, (owner_hint, context_hint(_host_home_path(), payload["session_id"]))))
        # A tool workdir inside the target can hide the Host's launch cwd from bootstrap.
        if operation == "task-start":
            from . import codex_bootstrap
            cwd, workdir = payload.get("cwd"), payload["tool_input"].get("workdir")
            if isinstance(cwd, str) and isinstance(workdir, str) and Path(workdir).is_relative_to(root):
                target = codex_bootstrap.target_project(root, Path(cwd))
                if target:
                    pointer = f"Target entry {json.dumps(target['entry'], ensure_ascii=False)}. {target['guidance']}"
                    owner_hint = "\n".join(filter(None, (owner_hint, pointer)))
    try:
        if state.get("status") == "ACTIVE":
            if anchor is not None and (
                    (_open_native_dependencies(ledger) or _exceptional_handoffs(ledger)) if compact else
                    _dependencies_missing_from_list(ledger, payload) and _reentry_allowed(root, payload, session_hash)):
                owner_hint = "\n".join(filter(None, (owner_hint, dependency_recovery_hint(task_id))))
            if anchor is not None and (compact or ledger.get("dispatch_retries")):
                if not compact and not _reentry_allowed(root, payload, session_hash):
                    return ""
                packages = dispatch.recovery(ledger, compact=True)
                if not compact:
                    packages.pop("next_dispatch", None)
                packet.update(packages)
            pending_stop = max((child["stop_observed"] for child in ledger["children"]
                if isinstance(child, dict) and child.get("depth") == 1 and child.get("managed") is True
                and type(child.get("stop_observed")) is int and child.get("management_disposition") != _DISPOSED
                and not child.get("native_status_conflict") and not child.get("stop_waitable")
                and not _native_execution_terminal(child)), default=0)
        unassociated = [{"handoff_id": item["handoff_id"], "role": item["role"],
                        "parent_handoff_id": item["root_handoff_id"] if item.get("depth") == 2 else None}
                       for item in ledger["children"]
                       if item.get("managed") is True and item.get("handoff_bound") is True
                       and item.get("handoff_id") and item["handoff_id"] not in handoffs]
        # A final message whose claims could not be ingested must not vanish.
        failed = []
        for item in ledger["children"]:
            if item.get("handoff_id") not in handoffs:
                continue
            error = (item.get("claim_ingest") or {}).get("claims", "")
            if item.get("stop_capture_error"):
                error = "error:INBOX_" + item["stop_capture_error"]
            elif item.get("legacy_return_mismatch"):
                error = "error:PREVIOUS_INSTALLATION_DIFFERENT_RETURN"
            elif item.get("native_status_conflict"):
                error = "error:CONFLICTING_NATIVE_RESULTS"
            if error.startswith("error:"):
                failed.append({"handoff_id": item["handoff_id"], "claims": error})
        if failed and state.get("status") == "ACTIVE":
            lines = {**lines, "Claims": {**lines.get("Claims", {}), "ingest_errors": failed[:_PACKET_LIST_MAX],
                                         "ingest_errors_total": len(failed)}}
    except (OSError, ValueError, KeyError, TypeError):
        # An auxiliary lifecycle diagnostic must not hide existing critical
        # observations or imply that all handoffs were associated.
        packet["unassociated_handoffs_status"] = "UNKNOWN"
    packet["unassociated_handoffs"] = unassociated[:8]
    packet["unassociated_handoffs_total"] = (
        None if packet.get("unassociated_handoffs_status") == "UNKNOWN" else len(unassociated))
    try:
        pending = recovery.inbox_pending(root, task_id)
        if pending:
            # On reentry, surface only the receipts with adverse findings from
            # unfinished turns. A draft never supplies support or alters Core.
            staged = {ref: row for row in ledger.get("children", []) if not _native_execution_terminal(row)
                      and not row.get("native_status_conflict") and row.get("management_disposition") != _DISPOSED
                      for ref in row.get("stop_reports", ())}
            visible = [ref for ref in pending if ref not in staged]
            if reentry:
                adverse = [ref for ref in pending if ref in staged and any(
                    claim["polarity"] != "supports" for claim in _return_claims(root, task_id, staged[ref], ref))]
                visible = adverse + visible
            if visible:
                packet["inbox_pending"] = {"refs": visible[:_PACKET_LIST_MAX], "total": len(visible),
                    "review": "Unprojected reports may contain counterevidence. Use task-recovery --inbox-ref."}
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        packet["inbox_pending"] = {"status": "UNKNOWN"}
    routing = _installed_routing(anchor) if compact else ""
    # Announce only from the running hook. An older Host may see an ordinary
    # agent name. No bootstrap text or child needs this shortcut.
    if ((compact or (operation == "task-evidence-register" and not handoffs))
            and anchor and anchor["status"] == "ACTIVE" and anchor["contract"]["execution_mode"] != "single-agent"
            and dispatch.direct_available(state) and _reentry_allowed(root, payload, session_hash)):
        owner_hint = "\n".join(filter(None, (owner_hint, dispatch.DIRECT_OFFER)))
    first_screen = recovery_context.recovery_first_screen(
        root, state, anchor["contract"]["execution_mode"] if anchor is not None else None,
        routing=routing) if compact else ""
    # A revision-only refresh must still see standing diagnostics before the
    # delivery cursor removes the unchanged lines from the outgoing packet.
    standing_lines = _lines_actionable(lines)
    standing = standing_lines or packet.get("inbox_pending") or pending_stop
    changed = recovery_context.delivery_delta(root, state, session_hash, packet, lines, reset=compact,
                                              pending_stop=pending_stop)
    refresh = packet.pop("refresh_revision", False)
    revision_only = packet.pop("revision_changed", False)
    actionable = (packet.get("native_completion") or packet.get("dispatch_retries") or unassociated
                  or packet.get("unassociated_handoffs_status") == "UNKNOWN" or packet.get("inbox_pending")
                  or packet["unincorporated_total"] or packet["unresolved_judgments_total"]
                  # Keep changed claims and check results eligible even when a
                  # standing advisory was the only actionable line before filtering.
                  or packet["latest_judgments_total"] or (lines and standing_lines))
    if not first_screen and ((refresh and not actionable) or (revision_only and (standing or actionable))):
        return json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext":
            f"Current task revision {state['revision']} (next --base-revision)." + ("\n" + owner_hint if owner_hint else "")}})
    if not first_screen and (not changed or not actionable):
        if owner_hint:
            return json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": owner_hint}})
        return ""
    packet.update(lines)
    if routing and first_screen:
        _best_effort_record(_remember_routing, root, payload, routing)
    intro = f"Evidence Continuity at task revision {state['revision']}"
    if compact:
        intro += (" (the next write's --base-revision) before your next requirement/completion judgment. "
                  "Models decide applicability; PASS, READY and Completed do not dispose evidence.")
    else:
        intro += " (next --base-revision)."
        if packet["unincorporated"] or packet["unresolved_judgments"]:
            intro += " Judge applicability before acceptance. PASS, READY and Completed do not dispose evidence."
        if packet["unincorporated"] and recovery_context.omit_repeated_handoffs(packet["unincorporated"]):
            intro += " On full rows, omitted handoff_id is observation_id before the dot."
        # Project only the receipt, after cursor comparison. A nonzero total
        # with an empty delta denotes unchanged carry. UNKNOWN is never zero.
        for field in ("unassociated_handoffs", "unincorporated", "unresolved_judgments", "latest_judgments"):
            if packet[field + "_total"] == 0:
                packet.pop(field, None)
                del packet[field + "_total"]
        claims = packet.get("Claims", {})
        if claims.get("without_typed_claims", {}).get("total") == 0:
            del claims["without_typed_claims"]
    return json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart" if compact else "PostToolUse", "additionalContext":
        (first_screen + "\n\n" if first_screen else "") + intro + "\n" +
        (owner_hint + "\n" if owner_hint else "") +
        ("Selected observations for unassociated handoffs lack a durable link. For selected work only, use Controller "
         "task-evidence-register with exact handoff ID, candidate and requirement refs. Never infer links from role or lineage.\n"
         if packet.get("unassociated_handoffs") else "") +
        _verification_line_text(lines) +
        json.dumps(packet, ensure_ascii=False, separators=None if compact else (",", ":"))}}, ensure_ascii=False)


_PACKET_LIST_MAX = 8
_PACKET_LINES_MAX_BYTES = 2048


def verification_lines(root: Path, state: dict[str, Any], contract: dict[str, Any] | None) -> dict[str, Any]:
    """Bounded ``Verification``/``Claims``/``Advisories`` lines for Controller packets.

    Core computes every fact: check standing on the current tree, claim
    markers and adaptive lane advisories. This only selects what a Controller
    should see before its next judgment and caps it. It grants, dismisses and
    decides nothing. An ACTIVE task that uses none of these features, and any
    task that is no longer ACTIVE, yields ``{}``.
    """
    if state.get("status") != "ACTIVE":
        return {}
    sections = core.task_status_packet(state, view="compact", root=root, contract=contract)
    lines: dict[str, Any] = {}
    verification = sections.get("Verification")
    if isinstance(verification, dict):
        line: dict[str, Any] = {key: verification[key] for key in ("checks_total", "green", "red", "stale", "unrun")
                                if key in verification}
        not_green = [{key: entry[key] for key in ("id", "status", "reason") if key in entry}
                     for entry in verification.get("checks", []) if entry.get("status") != "green"]
        if not_green:
            line["not_green"] = not_green[:_PACKET_LIST_MAX]
        for key in ("withheld_requirements", "uncovered_requirements"):
            if verification.get(key):
                line[key] = list(verification[key])[:2 * _PACKET_LIST_MAX]
        if verification.get("tamper"):
            line["tamper"] = [{"check_id": item["check_id"], "recorded": item["recorded"]}
                              for item in verification["tamper"][:_PACKET_LIST_MAX]]
        if isinstance(verification.get("overrides"), dict):
            line["overrides"] = verification["overrides"].get("total", 0) + ("close" in verification["overrides"])
        if line:
            lines["Verification"] = line
    claims = sections.get("Claims")
    if isinstance(claims, dict):
        without = claims.get("handoffs_without_typed_claims", {})
        line = {"handoffs_ingested": claims.get("handoffs_ingested", 0),
                "without_typed_claims": {"total": without.get("total", 0), "ids": list(without.get("ids", []))[-_PACKET_LIST_MAX:],
                                         "missing": without.get("missing", 0), "malformed": without.get("malformed", 0)}}
        truncated = claims.get("handoffs_with_truncated_claims")
        if isinstance(truncated, dict):
            line["truncated_claims"] = {"total": truncated.get("total", 0), "ids": list(truncated.get("ids", []))[-_PACKET_LIST_MAX:]}
        lines["Claims"] = line
    advisories = sections.get("Advisories")
    if isinstance(advisories, dict):
        items = [{key: (value[:4] if isinstance(value, list) else value) for key, value in item.items()}
                 for item in advisories.get("items", []) if isinstance(item, dict)]
        line = {"blocking": False, "items": items[:_PACKET_LIST_MAX], "items_total": len(items)}
        for key in ("contract_unspecified", "unavailable"):
            if advisories.get(key):
                line[key] = advisories[key]
        lines["Advisories"] = line

    def size() -> int:
        return len(json.dumps(lines, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    # Keep the whole addition small: shorten the longest list first; counts and totals always stay.
    while size() > _PACKET_LINES_MAX_BYTES:
        candidates = [value for line in lines.values() for value in
                      (*line.values(), *(inner for nested in line.values() if isinstance(nested, dict) for inner in nested.values()))
                      if isinstance(value, list) and value]
        if not candidates:
            break
        max(candidates, key=lambda value: len(json.dumps(value, ensure_ascii=False))).pop()
        for line in lines.values():
            line["truncated"] = True
    return lines


def _lines_actionable(lines: dict[str, Any]) -> bool:
    """Whether a line holds something the Controller must see even with no open observation."""
    verification = lines.get("Verification", {})
    claims = lines.get("Claims", {})
    return bool(
        verification.get("status") == "UNKNOWN" or verification.get("not_green") or verification.get("tamper")
        or any(verification.get(key) for key in ("red", "stale", "unrun", "uncovered_requirements"))
        or claims.get("without_typed_claims", {}).get("total") or claims.get("ingest_errors")
        or lines.get("Advisories", {}).get("items")
    )


def _verification_line_text(lines: dict[str, Any]) -> str:
    """Readable sentences for the actionable lines; the exact values follow in the packet."""
    text = ""
    verification = lines.get("Verification", {})
    if verification.get("status") == "UNKNOWN":
        text += "Verification: declared-check standing is UNKNOWN; read task-status before judging satisfied or closing.\n"
    counts = ", ".join(f"{verification[key]} {key}" for key in ("red", "stale", "unrun") if verification.get(key))
    if counts:
        text += (f"Verification: {counts} of {verification.get('checks_total', 0)} declared checks. For affected requirements, "
                 "satisfied and task-close need green task-verify on this tree or --override-reason. A green check grants nothing.\n")
    if verification.get("uncovered_requirements"):
        text += ("Verification: typed requirements with no declared check: " + ", ".join(verification["uncovered_requirements"]) +
                 ". A compiled one withholds satisfied until task-check declares its check.\n")
    if verification.get("tamper"):
        text += ("Verification: check files changed after declaration for " + ", ".join(item["check_id"] for item in verification["tamper"]) +
                 ". Restore the declared content or accept the current content with task-check --supersede.\n")
    claims = lines.get("Claims", {})
    without = claims.get("without_typed_claims", {})
    if without.get("total"):
        text += (f"Claims: {without['total']} handoff(s) returned no readable typed claim block. Read their FINAL reports directly. "
                 "Absence alone implies no obligation or verdict.\n")
    if claims.get("ingest_errors"):
        text += "Claims could not be recorded for handoffs in ingest_errors. Read their FINAL reports and record adverse findings.\n"
    advisories = lines.get("Advisories", {})
    if advisories.get("items"):
        codes = [str(item.get("code")) for item in advisories["items"]]
        text += "Advisories (adaptive mode, non-blocking): " + ", ".join(codes) + ". "
        if "CONTROLLER_TOOL_OUTPUT" in codes:
            text += "Delegate broad reads and tests to available roles. Request only key evidence. No task-mode change needed.\n"
        else:
            text += "Use task-mode only with explicit user authorization.\n"
    return text


def _record_controller_tool_output(root: Path, payload: dict[str, Any]) -> None:
    """Adaptive lane only: add this Controller tool result's size to Core's advisory counter.

    About four characters per token. The counter is Core's task-local sidecar: it
    changes no revision and no anchored bytes, and it only feeds a non-blocking advisory.
    """
    task_id = core.selected_task(root)
    session = _session_id_hash(payload)
    if task_id is None or session is None:
        return
    anchor = task_authority.read(root)
    if anchor is None or anchor["contract"].get("execution_mode") != "adaptive":
        return  # the common case costs one anchor read
    if task_authority.check(root) is None or active_controller_owner(root, task_id) != session:
        return
    response = next((payload[key] for key in ("tool_response", "tool_result", "result", "output") if key in payload), None)
    if response is None:
        return
    text = response if isinstance(response, str) else json.dumps(response, ensure_ascii=False, separators=(",", ":"))
    if text:
        core.task_lane_counter(root, add=-(-len(text) // 4))


def _hook_repository_root(root: Path, payload: dict[str, Any]) -> Path:
    """Resolve the worktree named by the hook payload, not the shell cwd."""
    candidate = payload.get("cwd")
    cwd = Path(candidate) if isinstance(candidate, str) and candidate else root
    if not cwd.is_absolute():
        cwd = root / cwd
    cwd = cwd.resolve(strict=False)
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
            check=False,
            timeout=2,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return Path(proc.stdout.removesuffix("\n")).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    # A valid payload directory remains the selected workspace without Git.
    # Missing/non-directory cwd evidence retains the launch-root fallback.
    if cwd.is_dir():
        return cwd
    return root.resolve()


def _check_new_project_admission(projects: dict[Path, str], target: Path, session: str) -> None:
    """An explicit start can extend navigation but cannot escape an existing fence."""
    if _association_path(target, session).exists():
        # The target has a local association missing from the external index.
        raise ValueError("REPOSITORY_ASSOCIATION_STALE")
    for project, task_id in projects.items():
        prior = core.selected_task(project)
        try:
            core.select_task(project, task_id)
            anchor = task_authority.read(project)
            if (anchor is None or anchor["status"] not in {"ACTIVE", "DONE"}
                    or session in anchor["fenced_sessions"] or _session_fenced(project, session)
                    or session in _read_abandoned_owner_hashes(project)
                    or active_controller_owner(project, task_id) != session):
                raise ValueError("REPOSITORY_ASSOCIATION_CONFLICT")
        finally:
            core.select_task(project, prior)


def _associated_repository_root(root: Path, payload: dict[str, Any]) -> Path:
    """Use the same exact actor/CLI navigation at both Hook boundaries."""
    from . import repository_association
    cwd_root = _hook_repository_root(root, payload)
    requested = _direct_context_root(payload)
    if requested is not None and _context_operation(payload) == "init":
        # `init` creates the association for the named root instead of
        # selecting an existing one, so a root without an association yet is
        # its normal input rather than an unknown actor. The post-init proof
        # still re-checks that the target is this worktree.
        requested = None
    if requested is not None and not requested.is_absolute():
        # Resolve against the immutable Host cwd. The Hook may call this
        # resolver twice, with ``root`` already changed to the selected
        # repository on the second pass.
        command_input = payload.get("tool_input")
        workdir = command_input.get("workdir") if isinstance(command_input, dict) else None
        launch_cwd = payload.get("cwd")
        base = Path(launch_cwd) if isinstance(launch_cwd, str) and launch_cwd else Path(root)
        if not base.is_absolute():
            base = base.resolve(strict=False)
        if isinstance(workdir, str) and workdir:
            shell_workdir = Path(workdir)
            base = shell_workdir if shell_workdir.is_absolute() else base / shell_workdir
        requested = base / requested
    start = requested is not None and _context_operation(payload) == "task-start"
    admission = (start and _controller_context_recipient(payload) and _session_id_hash(payload) is not None
        and _direct_context_option(payload, {"--session-id"}, digest_only=False) == payload["session_id"]
        and not _direct_context_option_values(payload, {"--task-id"})
        and _direct_context_option(payload, _START_CONTRACT_OPTIONS, digest_only=False) is not None)
    try:
        return repository_association.resolve(payload, cwd_root, requested_root=requested,
            admission_check=_check_new_project_admission if admission else None) or cwd_root
    except ValueError as exc:
        # A first explicit admission into an otherwise unassociated project
        # is valid, including a project without Git metadata. Existing exact
        # actor navigation (including conflicts or stale records) is handled
        # by the same resolver as every other operation.
        if start and str(exc) == "REPOSITORY_ASSOCIATION_UNKNOWN":
            return requested.resolve()
        raise


def _state_path(root: Path, payload: dict[str, Any], partition: str) -> Path:
    session_dir = _session_dir(root, payload)
    directory = hashlib.sha256(partition.encode("utf-8")).hexdigest()[:24]
    return session_dir / directory / "capture.json"


def _session_dir(root: Path, payload: dict[str, Any]) -> Path:
    session = payload.get("session_id")
    identity = session if isinstance(session, str) and session else "unknown-session"
    directory = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return root / ".context" / "audit" / directory


def _host_home_path() -> Path:
    configured = os.environ.get("CODEX_HOME")
    return (Path(configured).expanduser() if configured else Path.home() / ".codex").absolute()


def _host_role_profile_dir() -> Path:
    """Return the effective user Host role directory.

    Stable Thaliris role identities are installed under the user's Codex home,
    while project-local ``.codex/agents`` is retained as a separate file
    observation for compatibility.  This helper deliberately reports a path,
    not a native Host catalog, because the current hook payload has no such
    observation.
    """
    return _host_home_path() / "agents"


def _profile_files_present_at_session_start(root: Path) -> dict[str, dict[str, object]]:
    """Capture known Thaliris profile files in both relevant directories."""
    project_dir = root / ".codex" / "agents"
    host_dir = _host_role_profile_dir()
    configuration_sha256: dict[str, str] = {}
    for config in (_host_home_path() / "config.toml", root / ".codex" / "config.toml"):
        try:
            if any(runtime_identity._is_link(parent) for parent in (config, *config.parents)):
                configuration_sha256[str(config)] = "UNSAFE"
            else:
                configuration_sha256[str(config)] = task_authority.digest(config)
        except (OSError, ValueError):
            configuration_sha256[str(config)] = "UNSAFE"
    return {
        "configuration_sha256": configuration_sha256,
        "project": {
            "directory": ".codex/agents",
            "files": sorted(
                name for name in roles.agent_profiles()
                if (project_dir / name).is_file()
            ),
        },
        "user_host": {
            "directory": str(host_dir),
            "files": sorted(
                name for name in roles.agent_profiles()
                if (host_dir / name).is_file()
            ),
            "sha256": {name: hashlib.sha256((host_dir / name).read_bytes()).hexdigest()
                       for name in roles.agent_profiles()
                       if (host_dir / name).is_file() and not (host_dir / name).is_symlink()},
        },
    }


def _record_session_start(root: Path, payload: dict[str, Any]) -> None:
    with task_authority._lock(root):
        path = _session_dir(root, payload) / "runtime.json"
        state = _load_runtime(path)
        if payload.get("source") in {"startup", "clear"}:
            state.pop("expected_continuation_sha256", None)
        _runtime_metadata(state, payload)
        state.update({"version": 4, "session_start_observed": True, "root_classification": "UNKNOWN"})
        if payload.get("source") == "startup":
            state["session_start_at_ns"] = time.time_ns()
            state["session_start_monotonic_ns"] = time.monotonic_ns()
            # This is deliberately a file-presence snapshot.  Neither the
            # project nor user Host role directory establishes what the Host
            # loaded into its native role catalog.
            state.pop("native_role_profile_names_at_start", None)
            state[_PROFILE_FILES_PRESENT_AT_SESSION_START] = _profile_files_present_at_session_start(root)
            # No current Codex SessionStart payload carries native role
            # catalog evidence.  Keep the field explicit so a later Host
            # contract can populate it without reinterpreting disk state.
            state[_HOST_ROLE_CATALOG_STATUS] = HOST_ROLE_CATALOG_UNKNOWN
        _write_capture(path, state)


def _foreign_session_start_output(payload: dict[str, Any]) -> str:
    """Short unmanaged-session note for an agent-started session."""
    if payload.get("source") not in {"startup", "resume", "clear", "compact"}:
        return ""
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": foreign_session.NOTE,
    }}, ensure_ascii=False, separators=(",", ":"))


def _controller_context_recipient(payload: dict[str, Any]) -> bool:
    # Delivery filter only. Reviewers and children can share session IDs.
    return (not any(payload.get(k) is not None for k in ("agent_id", "agent_type", "agentId", "agentType"))
            and not payload.get("readonly") and not payload.get("fenced"))


def _session_start_output(root: Path, payload: dict[str, Any]) -> str:
    """Recover the associated Controller or point at navigation without injecting its contents."""
    if payload.get("source") not in {"startup", "resume", "clear", "compact"}:
        return ""
    if not _controller_context_recipient(payload):
        return ""
    if payload["source"] in {"resume", "compact"}:
        recovered = _controller_evidence_context(root, payload, compact=True)
        if recovered:
            return recovered
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": recovery_context.project_navigation(resuming=False),
    }}, ensure_ascii=False, separators=(",", ":"))


def _reentry_allowed(root: Path, payload: dict[str, Any], session: str) -> bool:
    return (_controller_context_recipient(payload) and foreign_session.marker() is None
            and not _session_fenced(root, session) and session not in _read_abandoned_owner_hashes(root))


def _role_notice(root: Path, anchor: dict, *, brief: bool = False) -> str:
    """Only a checked owning Controller receives local routing options."""
    from . import custom_roles, external_roles

    providers = external_roles.local_providers(root, anchor["contract"])
    offer = external_roles.consult_notice(providers, brief=brief)
    if brief:
        return offer
    return "\n".join(filter(None, (offer, custom_roles.notice(root, providers=providers))))


def _installed_routing(anchor: dict | None) -> str:
    if not anchor or anchor["status"] != "ACTIVE":
        return ""
    return recovery_context.routing_refresh(anchor["contract"]["execution_mode"],
                                             task_authority.execution_constraint(anchor))


def _remember_routing(root: Path, payload: dict[str, Any], routing: str) -> None:
    """Caller holds the task lock. This delivery cursor carries no authority or acknowledgement."""
    path = _session_dir(root, payload) / "runtime.json"
    state = _load_runtime(path)
    state["routing_context_sha256"] = recovery_context.routing_digest(routing)
    _write_capture(path, state)


def _prompt_routing(root: Path, payload: dict, anchor: dict | None, runtime: dict) -> str:
    # The cheap projection may suppress duplicates only. Recheck the full
    # authority and exact lifecycle owner before emitting any new context.
    session = _session_id_hash(payload)
    if not session or not anchor or not (routing := _installed_routing(anchor)):
        return ""
    digest = recovery_context.routing_digest(routing)
    if runtime.get("routing_context_sha256") == digest or not _reentry_allowed(root, payload, session):
        return ""
    checked = task_authority.check(root)
    if (not checked or checked["task_id"] != anchor["task_id"] or _installed_routing(checked) != routing
            or active_controller_owner(root, checked["task_id"]) != session):
        return ""
    runtime["routing_context_sha256"] = digest
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": "\n".join(filter(None, (routing, _role_notice(root, checked, brief=True),
                                                   "Recheck applicable sections."))),
    }}, ensure_ascii=False, separators=(",", ":"))


def _record_prompt_telemetry(root: Path, payload: dict[str, Any], anchor: dict | None) -> str:
    """A live upgrade may see only prompts. Emit changed routing once, without storing prompt text."""
    prompt = payload.get("prompt")
    if not isinstance(prompt, str):
        return ""
    with task_authority._lock(root):
        path = _session_dir(root, payload) / "runtime.json"
        state = _load_runtime(path)
        _runtime_metadata(state, payload)
        state.setdefault("events_observed", {})["UserPromptSubmit"] = True
        _bounded_append(state, "root_prompt_hashes", hashlib.sha256(prompt.encode("utf-8")).hexdigest())
        try:
            output = _prompt_routing(root, payload, anchor, state)
        except (OSError, ValueError, KeyError, IndexError, TypeError, RuntimeError):
            # Optional guidance and telemetry cannot authorize or block a turn.
            output = ""
        _write_capture(path, state)
        return output


def _record_delegation_telemetry(root: Path, payload: dict[str, Any]) -> None:
    """Record bounded delegation identity and hash metadata, never its text."""
    tool = payload.get("tool_name") or payload.get("tool")
    if not isinstance(tool, str):
        return
    tool_input = _delegation_input(payload)
    text = _delegation_text(tool_input)
    item = {
        "tool": _tool_basename(tool),
        "role": _normalized_agent_role(tool_input, payload),
        "payload_hash": hashlib.sha256(text.encode("utf-8")).hexdigest() if isinstance(text, str) else None,
        "child_identity_hash": _child_identity_hash(tool, tool_input),
        "dispatch_status": _dispatch_status(_post_tool_response(payload)),
    }
    with task_authority._lock(root):
        path = _session_dir(root, payload) / "runtime.json"
        state = _load_runtime(path)
        _runtime_metadata(state, payload)
        records = state.setdefault("delegation_telemetry", [])
        if isinstance(records, list) and len(records) < MAX_RAW_RECORDS:
            records.append(item)
        _write_capture(path, state)


def _runtime_metadata(state: dict[str, Any], payload: dict[str, Any]) -> None:
    """Attach only compatibility metadata, never prompts, output, or IDs."""
    state["managed_hook_spec_hash"] = managed_hook_spec_hash()
    state["adapter_protocol_version"] = CODEX_ADAPTER_PROTOCOL_VERSION
    state["thaliris_version"] = getattr(__import__("thaliris"), "__version__", "UNKNOWN")
    session = payload.get("session_id")
    if isinstance(session, str) and session:
        state["session_id_hash"] = _identity_hash(session)
    state["observation_sequence"] = int(state.get("observation_sequence", 0)) + 1
    state["observed_at_ns"] = time.time_ns()


MAX_HOOK_SHAPE_GAPS = 16
MAX_COLLABORATION_TOOL_NAMES = 16


def _hook_shape_gap_known(gaps: object, event: str, missing: list[str]) -> bool:
    """True when the gap is already recorded or the bounded record is full (or unusable)."""
    if not isinstance(gaps, list):
        return True
    return len(gaps) >= MAX_HOOK_SHAPE_GAPS or any(
        isinstance(gap, dict) and gap.get("event") == event and gap.get("missing_keys") == missing for gap in gaps)


def _host_binary_stamp() -> str:
    """SHA-256 of the resolved Host binary a gap is attributed to, or UNKNOWN."""
    from . import config_capability
    executable = config_capability.resolve_executable()
    digest = config_capability.binary_sha256(executable) if executable else None
    return digest or "UNKNOWN"


def _record_hook_shape_gap(root: Path, event: str, payload: dict[str, Any]) -> None:
    """Name a live payload's missing adapter inputs as ``host_hook_shape: UNKNOWN``.

    Bounded: only the event, the absent key names and the resolved Host
    binary's digest are kept. A duplicate is dropped before the lock is taken;
    the binary is hashed only for a new gap.
    """
    from . import hook_shape
    missing = hook_shape.missing_payload_keys(event, payload)
    if not missing:
        return
    path = _session_dir(root, payload) / "runtime.json"
    try:
        known = _hook_shape_gap_known(_load_runtime(path).get("host_hook_shape", []), event, missing)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        known = False  # Decide under the lock.
    if known:
        return
    item = {"status": "UNKNOWN", "event": event, "missing_keys": missing,
            "host_binary_sha256": _host_binary_stamp()}
    with task_authority._lock(root):
        state = _load_runtime(path)
        gaps = state.get("host_hook_shape", [])
        if _hook_shape_gap_known(gaps, event, missing):
            return
        _runtime_metadata(state, payload)
        state["host_hook_shape"] = [*gaps, item]
        _write_capture(path, state)


def _record_collaboration_tool_name(root: Path, payload: dict[str, Any]) -> None:
    """Keep a raw Host multi-agent tool name even when the PostToolUse matcher misses it.

    PreToolUse uses the match-all matcher, so every Host tool name reaches it;
    a name that is a collaboration base name, exactly or behind a namespace or
    separator, is recorded verbatim (bounded) so the doctor's matcher check can
    observe a mismatch that PostToolUse alone could never report.
    """
    from . import hook_shape
    tool = payload.get("tool_name") or payload.get("tool")
    if not hook_shape.multi_agent_name(tool):
        # Only a name that ends in a base name can be a custom-namespace tool;
        # read the configured namespace for that rare candidate alone.
        if not hook_shape.has_base_suffix(tool):
            return
        configured = hook_shape._configured_namespace(_host_home_path())
        if configured is None or not hook_shape.multi_agent_name(tool, (configured,)):
            return
    path = _session_dir(root, payload) / "runtime.json"
    try:
        names = _load_runtime(path).get("collaboration_tool_names_observed", [])
        if isinstance(names, list) and (tool in names or len(names) >= MAX_COLLABORATION_TOOL_NAMES):
            return
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    with task_authority._lock(root):
        state = _load_runtime(path)
        names = state.get("collaboration_tool_names_observed", [])
        if not isinstance(names, list) or tool in names or len(names) >= MAX_COLLABORATION_TOOL_NAMES:
            return
        _runtime_metadata(state, payload)
        state["collaboration_tool_names_observed"] = [*names, tool]
        _write_capture(path, state)


def _record_runtime_event(root: Path, payload: dict[str, Any], event: str, tool: str) -> None:
    """Persist bounded evidence that a root hook event reached this adapter."""
    with task_authority._lock(root):
        path = _session_dir(root, payload) / "runtime.json"
        state = _load_runtime(path)
        _runtime_metadata(state, payload)
        observed = state.setdefault("events_observed", {})
        observed[event] = True
        tools = state.setdefault("tools_observed", [])
        normalized = _tool_basename(tool)
        if normalized not in tools and len(tools) < 16:
            tools.append(normalized)
        raw_tools = state.setdefault("tool_names_observed", [])
        if tool not in raw_tools and len(raw_tools) < 16:
            raw_tools.append(tool)
        if event == "PreToolUse":
            pretools = state.setdefault("pretool_tools_observed", [])
            if normalized not in pretools:
                pretools.append(normalized)
            tool_input = _delegation_input(payload)
            state.pop("pre_dispatch_rewrite", None)
            state["pre_dispatch_isolation"] = (
                "EXPLICIT" if _explicit_fresh_spawn(tool_input) else "NONCOMPLIANT"
            )
        if event == "PostToolUse":
            metrics = state.setdefault("orchestration_metrics", {})
            key = _tool_basename(tool)
            if key in {"wait_agent", "list_agents", "spawn_agent"}:
                counter = f"{key}_calls"
                metrics[counter] = int(metrics.get(counter, 0)) + 1
            response = _post_tool_response(payload)
            if key == "wait_agent" and isinstance(response, dict) and response.get("timed_out") is True:
                metrics["wait_timeouts"] = int(metrics.get("wait_timeouts", 0)) + 1
        _write_capture(path, state)


def _record_controller_guard_event(root: Path, payload: dict[str, Any], action: str, decision: str) -> None:
    """Persist bounded, causal identity for one guarded tool operation.

    The command itself is never retained.  A stable operation hash lets the
    host collector bind PreToolUse, the deny decision, and the absence of a
    side effect to the same call instead of combining unrelated observations.
    """
    with task_authority._lock(root):
        path = _session_dir(root, payload) / "runtime.json"
        state = _load_runtime(path)
        _runtime_metadata(state, payload)
        state.setdefault("events_observed", {})["PreToolUse"] = True
        tool = payload.get("tool_name") or payload.get("tool")
        normalized = _tool_basename(tool) if isinstance(tool, str) else "UNKNOWN"
        tools = state.setdefault("tools_observed", [])
        if normalized not in tools and len(tools) < 16:
            tools.append(normalized)
        raw_name = tool if isinstance(tool, str) else "UNKNOWN"
        raw_tools = state.setdefault("tool_names_observed", [])
        if raw_name not in raw_tools and len(raw_tools) < 16:
            raw_tools.append(raw_name)
        counters = state.setdefault("controller_guard", {"allowed": 0, "blocked": 0, "unknown": 0})
        if decision in counters:
            counters[decision] = int(counters[decision]) + 1
        actions = state.setdefault("controller_actions_observed", [])
        if action not in actions and len(actions) < 16:
            actions.append(action)
        call_id = payload.get("tool_call_id") or payload.get("call_id") or payload.get("id")
        command = _bash_command(payload)
        operation_id = hashlib.sha256(json.dumps({
            "session_id": payload.get("session_id"),
            "call_id": call_id,
            "tool": raw_name,
            "command": command,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        operations = state.setdefault("controller_guard_operations", [])
        if not any(isinstance(item, dict) and item.get("operation_id") == operation_id for item in operations) and len(operations) < 32:
            operations.append({
                "operation_id": operation_id,
                "tool_call_id": str(call_id) if call_id is not None else None,
                "tool": raw_name,
                "command_sha256": hashlib.sha256(command.encode("utf-8")).hexdigest() if command else None,
                "action": action,
                "decision": decision,
            })
        _write_capture(path, state)


def _record_child_runtime_event(root: Path, payload: dict[str, Any], event: str) -> None:
    """Persist bounded child/tool identities, never payloads or semantic classes."""
    if event != "PreToolUse":
        return
    agent_id = payload.get("agent_id")
    if not isinstance(agent_id, str) or not agent_id:
        return
    tool = payload.get("tool_name") or payload.get("tool")
    if not isinstance(tool, str):
        return
    with task_authority._lock(root):
        path = _session_dir(root, payload) / "runtime.json"
        state = _load_runtime(path)
        _runtime_metadata(state, payload)
        _bounded_append(state, "pretool_child_agent_id_hashes", _identity_hash(agent_id))
        tools = state.setdefault("child_tools_observed", [])
        normalized = _tool_basename(tool)
        if normalized not in tools and len(tools) < 16:
            tools.append(normalized)
        _write_capture(path, state)


def _record_protocol_deviation(
    root: Path,
    payload: dict[str, Any],
    *,
    operation: str,
    target: str,
    blocked: bool,
    notify_controller: bool = True,
) -> None:
    """Record one bounded mechanical protocol deviation for Controller notice."""
    task_id = _active_task_id(root)
    agent_id = payload.get("agent_id")
    agent_type = payload.get("agent_type")
    tool = payload.get("tool_name") or payload.get("tool")
    if task_id is None or not isinstance(agent_id, str) or not agent_id or not isinstance(tool, str):
        return
    role = _native_agent_roles().get(str(agent_type), "unknown")
    item = {
        "agent_id": agent_id[:128],
        "agent_type": agent_type[:128] if isinstance(agent_type, str) else "unknown",
        "role": role,
        "tool": tool[:128],
        "operation": operation[:128],
        "target": target[:256],
        "blocked": blocked,
        "observed_at_ns": time.time_ns(),
        "notice_delivered": not notify_controller,
    }
    fingerprint = hashlib.sha256(json.dumps({
        key: item[key] for key in ("agent_id", "agent_type", "tool", "operation", "target", "blocked")
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    item["fingerprint"] = fingerprint
    with task_authority._lock(root):
        path = _lifecycle_path(root, task_id)
        state = _load_lifecycle(path, task_id)
        deviations = state.setdefault("protocol_deviations", [])
        if not isinstance(deviations, list):
            return
        if len(deviations) >= 32:
            deviations.pop(0)
            state["protocol_deviation_overflow_count"] = int(state.get("protocol_deviation_overflow_count", 0)) + 1
            state["protocol_deviation_overflow_notice_delivered"] = False
        counters = state.setdefault("protocol_deviation_counts", {})
        if isinstance(counters, dict):
            category = f"{role}:{'blocked' if blocked else 'allowed_read'}"
            counters[category] = int(counters.get(category, 0)) + 1
        if notify_controller:
            pending = state.setdefault("protocol_deviation_pending_counts", {})
            if isinstance(pending, dict):
                category = f"{role}:{'blocked' if blocked else 'extra_read'}"
                pending[category] = int(pending.get(category, 0)) + 1
            targets = state.setdefault("protocol_deviation_pending_targets", [])
            if isinstance(targets, list):
                if target in targets:
                    targets.remove(target)
                targets.append(target)
                del targets[:-4]
        deviations.append(item)
        _runtime_metadata(state, payload)
        _write_capture(path, state)


def status_notices(root: Path, task_id: str, *, active: bool) -> dict[str, str]:
    """Read the recovery pointer alongside the one-shot protocol notice."""
    notices = {}
    with task_authority._lock(root):
        path = _lifecycle_path(root, task_id)
        if not path.is_file():
            return notices
        state = _load_lifecycle(path, task_id)
        if active and (_open_native_dependencies(state) or _exceptional_handoffs(state)):
            notices["Native dependencies"] = dependency_recovery_hint(task_id)
        deviations = state.get("protocol_deviations")
        if not isinstance(deviations, list):
            return notices
        pending = state.get("protocol_deviation_pending_counts")
        if not isinstance(pending, dict) or not pending:
            return notices
        counts = {str(key): int(value) for key, value in pending.items() if type(value) is int and value > 0}
        targets = [str(value) for value in state.get("protocol_deviation_pending_targets", []) if isinstance(value, str)][-4:]
        for item in deviations:
            if isinstance(item, dict):
                item["notice_delivered"] = True
        state["protocol_deviation_pending_counts"] = {}
        state["protocol_deviation_pending_targets"] = []
        _write_capture(path, state)
    reads = sorted((key.split(":", 1)[0], value) for key, value in counts.items() if key.endswith(":extra_read"))
    blocked = sum(value for key, value in counts.items() if key.endswith(":blocked"))
    parts = []
    if reads:
        parts.append("extra context reads " + ", ".join(f"{role}={count}" for role, count in reads))
    if blocked:
        parts.append(f"blocked control mutations={blocked}")
    if targets:
        parts.append("recent targets: " + ", ".join(f"`{target}`" for target in targets))
    overflow = int(state.get("protocol_deviation_overflow_count", 0))
    if overflow:
        parts.append(f"diagnostic ring overflow={overflow}")
    notices["Protocol deviation"] = "Protocol deviations (batched): " + "; ".join(parts) + "."
    return notices


def _lifecycle_path(root: Path, task_id: str) -> Path:
    return root / ".context" / "audit" / "lifecycle" / f"{_task_key(task_id)}.json"


_RESERVATION_FIELDS = frozenset({
    "role", "expected_agent_type", "session_id_hash", "authorized_sequence", "task_name_hash", "handoff_id",
    "task_revision", "producer", "payload_hash", "created_at_ns", "parent_agent_id_hash", "parent_role",
    "parent_turn_id_hash", "depth", "root_handoff_id", "spawn_tool_use_id_hash"})
_RESERVATION_OPTIONAL_FIELDS = frozenset({"spawn_turn_id_hash", "requested_path_hash", "workstream_id", "parallel_readonly",
    "role_resolution", "work", "custom_role", "custom_role_id", "external", "expected_route", "preselected", "fulfillment", "package_id"})
_BOUND_DISPATCH_FIELDS = (
    "parent_agent_id_hash", "parent_role", "parent_turn_id_hash", "depth", "root_handoff_id",
    "spawn_tool_use_id_hash", "spawn_turn_id_hash", "workstream_id", "parallel_readonly", "work", "package_id", "custom_role", "custom_role_id", "external")
_RESERVATION_IDENTITY_FIELDS = frozenset({"native_agent_id_hash", "native_identity_source"})
# A persisted role or native profile that is unknown to this code even after
# the rename tables. The record stays visible and disposable; it can never
# bind or authorize a dispatch (fail closed for that record only).
_ROLE_UNRESOLVED = "UNKNOWN"


def _bounded_name(value: object) -> bool:
    return isinstance(value, str) and bool(value) and len(value) <= 256


def _resolve_persisted_role(record: dict[str, Any], role_key: str, type_key: str) -> None:
    """Map renamed roles/profiles to current ones in memory, or mark UNKNOWN."""
    record.pop("role_resolution", None)
    role = roles.canonical_role_id(record.get(role_key))
    agent_type = roles.canonical_native_profile(record.get(type_key))
    if role in set(_native_agent_roles().values()) and agent_type is not None:
        record[role_key], record[type_key] = role, agent_type
    else:
        record["role_resolution"] = _ROLE_UNRESOLVED


def _resolve_persisted_identities(value: dict[str, Any]) -> None:
    """Keep state written before a role/profile rename loadable after it."""
    many = value.get("pending_authorized_spawns")
    for record in [value.get("pending_authorized_spawn"), *(many if isinstance(many, list) else [])]:
        if isinstance(record, dict):
            _resolve_persisted_role(record, "role", "expected_agent_type")
            if record.get("depth") == 2:
                parent = roles.canonical_role_id(record.get("parent_role"))
                if parent is not None:
                    record["parent_role"] = parent
                else:
                    record["role_resolution"] = _ROLE_UNRESOLVED
    for child in value.get("children", []):
        if not isinstance(child, dict):
            continue
        for key in ("role", "parent_role"):
            current = roles.canonical_role_id(child.get(key))
            if current is not None:
                child[key] = current
        agent_type = roles.canonical_native_profile(child.get("agent_type"))
        if agent_type is not None:
            child["agent_type"] = agent_type


def _valid_pending_reservation(pending: object) -> bool:
    """Validate one authorized spawn reservation (singular slot or collection item)."""
    if not isinstance(pending, dict):
        return False
    keys = set(pending) - _RESERVATION_IDENTITY_FIELDS
    if not _RESERVATION_FIELDS <= keys or keys - _RESERVATION_FIELDS - _RESERVATION_OPTIONAL_FIELDS:
        return False
    unresolved = pending.get("role_resolution") == _ROLE_UNRESOLVED
    if "fulfillment" in pending:
        recovery_context.request_ref(pending["fulfillment"])
    return not (
        ("role_resolution" in pending and not unresolved)
        or ("package_id" in pending and (not dispatch.valid_package_id(pending["package_id"]) or pending.get("depth") != 1))
        or ("preselected" in pending and (pending["preselected"] is not True or pending.get("depth") != 1))
        or not unresolved and pending.get("role") not in set(_native_agent_roles().values())
        or not unresolved and pending.get("expected_agent_type") not in _native_agent_roles()
        or unresolved and not (_bounded_name(pending.get("role")) and _bounded_name(pending.get("expected_agent_type")))
        or not isinstance(pending.get("session_id_hash"), str)
        or type(pending.get("authorized_sequence")) is not int
        or not isinstance(pending.get("handoff_id"), str)
        or type(pending.get("task_revision")) is not int
        or pending.get("producer") != "controller"
        or not isinstance(pending.get("payload_hash"), str)
        or type(pending.get("created_at_ns")) is not int
        or ("native_agent_id_hash" in pending and (not isinstance(pending["native_agent_id_hash"], str)
            or re.fullmatch(r"[0-9a-f]{64}", pending["native_agent_id_hash"]) is None))
        or ("native_identity_source" in pending and pending["native_identity_source"] not in {
            "legacy_spawn_response", "app_server_subagent_activity"})
        or ("spawn_turn_id_hash" in pending and pending["spawn_turn_id_hash"] is not None
            and (not isinstance(pending["spawn_turn_id_hash"], str) or re.fullmatch(r"[0-9a-f]{64}", pending["spawn_turn_id_hash"]) is None))
        or ("requested_path_hash" in pending and (pending.get("depth") != 1
            or not isinstance(pending["requested_path_hash"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", pending["requested_path_hash"])))
        or ("workstream_id" in pending and (not isinstance(pending["workstream_id"], str)
            or not pending["workstream_id"].strip() or len(pending["workstream_id"]) > 256))
        or (pending.get("work") == "screen" and pending.get("parallel_readonly") is not True)
        or not dispatch.valid_work(pending, unresolved=unresolved)
        or ("expected_route" in pending and not dispatch.valid_route(pending["expected_route"]))
        or ("parallel_readonly" in pending and pending["parallel_readonly"] is not True)
        or not (_valid_parent_metadata(pending) if not unresolved
                else _valid_parent_metadata({**pending, "role": "investigator", "parent_role": "implementer"}
                                            if pending.get("depth") == 2 and _bounded_name(pending.get("parent_role")) else pending))
    )


def _load_lifecycle(path: Path, task_id: str, *, verify_authority: bool = True) -> dict[str, Any]:
    if verify_authority:
        with task_authority._lock(path.parents[3]):
            task_authority._store(path.parents[3], task_id).check()
    if not path.is_file():
        return {"version": LIFECYCLE_STATE_VERSION, "task_id_hash": _task_key(task_id), "children": [], "pending_authorized_spawn": None, "pending_authorized_spawns": [], "sequence": 0}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("invalid lifecycle runtime state")
    # Older readable versions migrate forward in memory; only a newer (or
    # unmigratable) version is refused, with the ledger left untouched.
    value = migrate_lifecycle_state(value)
    if value.get("task_id_hash") != _task_key(task_id) or not isinstance(value.get("children"), list):
        raise ValueError("invalid lifecycle runtime state")
    _resolve_persisted_identities(value)
    owner = value.get("owner_session_id_hash")
    if owner is not None and (not isinstance(owner, str) or re.fullmatch(r"[0-9a-f]{64}", owner) is None):
        raise ValueError("invalid lifecycle Controller owner")
    dispatch.upgrade_selection(value)
    retries = value.get("dispatch_retries", {})
    if not isinstance(retries, dict) or not all(dispatch.valid_retry_name(name) for name in retries):
        raise ValueError("invalid lifecycle dispatch retries")
    for name, selection in [(None, value.get("next_evidence_dispatch")), *retries.items()]:
        if selection is None and name is None:
            continue
        if not isinstance(selection, dict) or (name is not None) != ("retry_workstream" in selection):
            raise ValueError("invalid lifecycle evidence selection")
        _resolve_persisted_role(selection, "role", "expected_agent_type")
        if (
                not dispatch.valid_package_id(selection.get("package_id"))
                or not dispatch.valid_work(selection, unresolved=selection.get("role_resolution") == _ROLE_UNRESOLVED)
                or set(selection) - {"work", "custom_role", "custom_role_id", "external", "role", "expected_agent_type", "candidate", "requirement_refs",
                                      "durable_paths", "owner_session_id_hash", "role_resolution", "fulfillment", "retry_workstream", "package_id"}
                or (selection.get("retry_workstream") is not None and not _bounded_name(selection["retry_workstream"]))
                or not {"role", "expected_agent_type", "candidate", "requirement_refs", "owner_session_id_hash"} <= set(selection)
                or (_native_agent_roles().get(selection.get("expected_agent_type")) != selection.get("role")
                    if selection.get("role_resolution") != _ROLE_UNRESOLVED
                    else not (_bounded_name(selection.get("role")) and _bounded_name(selection.get("expected_agent_type"))))
                or selection.get("owner_session_id_hash") != owner):
            raise ValueError("invalid lifecycle evidence selection")
        if "fulfillment" in selection:
            recovery_context.request_ref(selection["fulfillment"])
    pending = value.get("pending_authorized_spawn")
    if pending is not None and not _valid_pending_reservation(pending):
        raise ValueError("invalid lifecycle authorized spawns")
    pending_many = value.get("pending_authorized_spawns", [])
    if not isinstance(pending_many, list):
        raise ValueError("invalid lifecycle authorized spawn collection")
    # Parallel reservations retain the exact record shape of the legacy single
    # reservation: every item passes the same validator, and no handoff id or
    # authorization sequence may appear twice across the singular slot and the
    # collection.
    for extra in pending_many:
        if not _valid_pending_reservation(extra):
            raise ValueError("invalid lifecycle authorized spawn collection")
    every = ([pending] if pending is not None else []) + pending_many
    if (len({item["handoff_id"] for item in every}) != len(every)
            or len({item["authorized_sequence"] for item in every}) != len(every)):
        raise ValueError("duplicate lifecycle authorized spawn reservation")
    if pending is None and pending_many:
        # The singular slot is the first item of the collection, never an
        # independent source of truth. Promote a stranded collection head
        # (written by an earlier disposal that cleared only the slot) so
        # every pending reservation stays visible to every reader.
        value["pending_authorized_spawn"] = pending_many[0]
        value["pending_authorized_spawns"] = pending_many[1:]
    return value


def record_task_start_owner(root: Path, task_id: str, session_hash: str) -> None:
    """Bind a newly attested managed task to its immutable Controller session."""
    if re.fullmatch(r"[0-9a-f]{64}", session_hash) is None:
        raise ValueError("managed task start requires a proven Controller session")
    with task_authority._lock(root):
        state = core._load_state(root, active=True)
        if state.get("task_id") != task_id:
            raise ValueError("managed task changed before owner recording")
        path = _lifecycle_path(root, task_id)
        lifecycle_state = _load_lifecycle(path, task_id)
        existing = lifecycle_state.get("owner_session_id_hash")
        if existing is not None and existing != session_hash:
            raise ValueError("managed task Controller owner changed")
        # Core has no task timestamp. Never reset the window or date a legacy
        # ledger from a repeated owner binding.
        if not path.exists():
            lifecycle_state["usage_started_at"] = datetime.now(timezone.utc).isoformat()
        lifecycle_state["owner_session_id_hash"] = session_hash
        _write_capture(path, lifecycle_state)
        _write_session_association(root, task_id, session_hash)


def active_controller_owner(root: Path, task_id: str) -> str | None:
    """Return only an immutable or legacy depth-one Controller binding."""
    ledger = _load_lifecycle(_lifecycle_path(root, task_id), task_id)
    owner = ledger.get("owner_session_id_hash")
    if owner is not None:
        return owner
    return _pending_controller_owner(ledger)


def _pending_controller_owner(ledger: dict[str, Any]) -> str | None:
    """Legacy owner evidence: the one session of every depth-one pending reservation."""
    sessions = {item.get("session_id_hash") for item in _pending_reservations(ledger)
                if item.get("depth") == 1 and item.get("parent_role") == "controller"}
    return next(iter(sessions)) if len(sessions) == 1 else None


def _valid_parent_metadata(record: dict[str, Any]) -> bool:
    if record.get("depth") == 1:
        return record.get("parent_role") == "controller" and record.get("parent_agent_id_hash") is None and record.get("parent_turn_id_hash") is None and record.get("root_handoff_id") == record.get("handoff_id")
    return (
        record.get("depth") == 2
        and record.get("parent_role") in {"implementer", "focused-implementer", "reviewer"}
        and record.get("role") == "investigator"
        and all(isinstance(record.get(key), str) and record[key] for key in ("parent_agent_id_hash", "parent_turn_id_hash", "root_handoff_id"))
    )


def _parent_binding_matches(state: dict[str, Any], record: dict[str, Any], *, require_live: bool) -> bool:
    if not _valid_parent_metadata(record):
        return False
    if record["depth"] == 1:
        return True
    return any(isinstance(parent, dict)
        and parent.get("managed") is True and parent.get("handoff_bound") is True
        and parent.get("management_disposition") != "ABANDONED_DEPENDENCY"
        and parent.get("depth") == 1
        and parent.get("agent_id_hash") == record["parent_agent_id_hash"]
        and parent.get("role") == record["parent_role"]
        and parent.get("turn_id_hash") == record["parent_turn_id_hash"]
        and parent.get("session_id_hash") == record.get("session_id_hash")
        and parent.get("handoff_id") == record["root_handoff_id"]
        and (not require_live or not _native_execution_terminal(parent) and not parent.get("native_status_conflict"))
        for parent in state["children"])


def _pending_parent_live(state: dict[str, Any], record: dict[str, Any]) -> bool:
    return _parent_binding_matches(state, record, require_live=True)


def _spawn_parent_matches(root: Path, record: dict[str, Any], payload: dict[str, Any]) -> bool:
    """Correlate returned native names to the exact reserving actor, never a path."""
    if record.get("session_id_hash") != _session_id_hash(payload):
        return False
    if record.get("parent_agent_id_hash") != _identity_hash(payload.get("agent_id")):
        return False
    # A call ID can correlate a sparse callback, but cannot override other
    # supplied dispatch evidence that contradicts the reservation.
    turn = record.get("spawn_turn_id_hash")
    observed_turn = _turn_id_hash(payload)
    if turn is not None and observed_turn is not None and turn != observed_turn:
        return False
    handoff = _delegation_text(_delegation_input(payload))
    if isinstance(handoff, str) and record.get("payload_hash") != hashlib.sha256(handoff.encode("utf-8")).hexdigest():
        return False
    observed_type = _native_spawn_agent_type(payload)
    if observed_type is not None and record.get("expected_agent_type", record.get("agent_type")) != observed_type:
        return False
    if record.get("depth") == 2 and (
        record.get("parent_turn_id_hash") != _turn_id_hash(payload)
        or record.get("parent_role") != _managed_spawn_role({"tool_input": payload})
    ):
        return False
    expected = record.get("spawn_tool_use_id_hash")
    if expected is not None:
        return expected == _identity_hash(payload.get("tool_use_id"))
    if _dispatch_identity_required(root, _load_lifecycle(_lifecycle_path(root, core.selected_task(root)), core.selected_task(root)), _session_id_hash(payload)):
        return False
    if _session_id_hash(payload) not in _read_abandoned_owner_hashes(root):
        return True
    # A result without a native call ID must match the exact reserving turn
    # and handoff after an owner abort. Older reservations without a turn
    # remain uncorrelatable in the reused session.
    if turn is None or turn != _turn_id_hash(payload) or not isinstance(handoff, str):
        return False
    if record.get("payload_hash") != hashlib.sha256(handoff.encode("utf-8")).hexdigest():
        return False
    if record.get("expected_agent_type", record.get("agent_type")) != _native_spawn_agent_type(payload):
        return False
    return not _matches_abandoned_spawn(root, payload)


def _bound_child_record(state: dict[str, Any], payload: dict[str, Any], *,
                        allow_ended_report: bool = False) -> dict[str, Any] | None:
    agent_id = payload.get("agent_id")
    native_type = _native_spawn_agent_type({"tool_input": payload})
    session, turn = _session_id_hash(payload), _turn_id_hash(payload)
    if not isinstance(agent_id, str) or not agent_id or native_type is None or session is None or turn is None:
        return None
    matches = [child for child in state["children"] if isinstance(child, dict)
        and child.get("agent_id_hash") == _identity_hash(agent_id)
        and child.get("agent_type") == native_type
        and child.get("session_id_hash") == session
        and child.get("turn_id_hash") == turn
        and child.get("role") == _native_agent_roles()[native_type]
        and child.get("managed") is True and child.get("handoff_bound") is True
        and child.get("management_disposition") != "ABANDONED_DEPENDENCY"
        and isinstance(child.get("handoff_id"), str)
        and _parent_binding_matches(state, child, require_live=False)
        and (allow_ended_report or not _native_execution_terminal(child))
        and not child.get("native_status_conflict")]
    return matches[0] if len(matches) == 1 else None


def _ordinary_child_record(root: Path, state: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any] | None:
    """Recover ordinary role qualification from a known handoff, never control."""
    agent_hash = _identity_hash(payload.get("agent_id"))
    if agent_hash is None or agent_hash in _read_abandoned_agent_hashes(root):
        return None
    native_type = _native_spawn_agent_type({"tool_input": payload})
    matches = []
    for child in state["children"]:
        if not (isinstance(child, dict) and child.get("agent_id_hash") == agent_hash
                and child.get("managed") is True and child.get("handoff_bound") is True
                and child.get("management_disposition") != "ABANDONED_DEPENDENCY"
                and isinstance(child.get("handoff_id"), str)
                and child.get("agent_type") in _native_agent_roles()
                and _native_agent_roles()[child["agent_type"]] == child.get("role")
                and _parent_binding_matches(state, child, require_live=False)
                and not _native_execution_terminal(child)
                and not child.get("native_status_conflict")):
            continue
        if any(payload.get(key) is not None for key in ("agent_type", "agentType")) and native_type != child["agent_type"]:
            continue
        if any(payload.get(key) is not None and _identity_hash(payload[key]) != child.get(field)
                for key, field in (("session_id", "session_id_hash"), ("turn_id", "turn_id_hash"))):
            continue
        if not _session_fenced(root, child.get("session_id_hash")):
            matches.append(child)
    return matches[0] if len(matches) == 1 else None


def _managed_spawn_role(payload: dict[str, Any]) -> str | None:
    """Map only an explicitly supported native agent_type to a semantic role."""
    native_agent_type = _native_spawn_agent_type(payload)
    return _native_agent_roles().get(native_agent_type) if native_agent_type is not None else None


def controller_dispatch_denial(mode: str, role: str | None) -> str | None:
    """Use the same execution responsibility at selection and at native spawn."""
    if mode == "single-agent":
        return "THALIRIS_SINGLE_AGENT_TASK: the human instruction selected no children."
    if mode == "controller-direct" and role in {"implementer", "focused-implementer"}:
        return "THALIRIS_CONTROLLER_DIRECT_TASK: implementation belongs to the Controller; only auxiliary roles apply."
    return None


def _managed_spawn_requested(payload: dict[str, Any]) -> bool:
    """A named Thaliris profile requests managed binding, even if malformed.

    Ordinary native profiles never acquire a reservation. Conflicting fields
    containing a managed profile cannot silently downgrade to ordinary work.
    """
    tool_input = _delegation_input(payload)
    return any(isinstance(tool_input.get(key), str) and tool_input[key].startswith("thaliris-")
               for key in ("agent_type", "agentType"))


def _native_spawn_agent_type(payload: dict[str, Any]) -> str | None:
    """Accept one exact supported native profile, never a first-match alias."""
    tool_input = _delegation_input(payload)
    supplied = [tool_input[key] for key in ("agent_type", "agentType") if key in tool_input]
    # Only the append-only rename table maps a retired profile name; spawn
    # conveniences such as RoleBinding.native_aliases are never accepted here.
    supplied = [roles.canonical_native_profile(value) for value in supplied]
    if not supplied or any(value is None for value in supplied):
        return None
    return supplied[0] if all(value == supplied[0] for value in supplied) else None


def _explicit_fresh_spawn(tool_input: dict[str, Any]) -> bool:
    """Native V1 uses fork_context=false, V2 uses fork_turns=none.

    Omission alone cannot identify the native family: V2 defaults to all.
    Contradictory flags never establish fresh isolation.
    """
    if "fork_turns" in tool_input:
        return tool_input["fork_turns"] == "none" and (
            "fork_context" not in tool_input or tool_input["fork_context"] is False)
    return tool_input.get("fork_context") is False


def _bound_managed_child(root: Path, payload: dict[str, Any]) -> bool:
    return _live_managed_child(root, payload) is not None


def _live_managed_child(root: Path, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Match a child PreToolUse call to one live, handoff-bound role session."""
    task_id = _active_task_id(root)
    if task_id is None:
        return None
    try:
        with task_authority._lock(root):
            state = _load_lifecycle(_lifecycle_path(root, task_id), task_id)
            return _bound_child_record(state, payload)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _child_binding_field_statuses(
    state: dict[str, Any] | None,
    payload: dict[str, Any],
    matched_record: dict[str, Any] | None,
) -> tuple[dict[str, str], dict[str, str | None]]:
    """Describe a denied child identity using statuses and digests only."""
    children = state.get("children") if isinstance(state, dict) else None
    records = [child for child in children if isinstance(child, dict)] if isinstance(children, list) else None
    agent_id = payload.get("agent_id")
    native_type = _native_spawn_agent_type({"tool_input": payload})
    role = _native_agent_roles().get(native_type) if native_type is not None else None
    session_hash = _session_id_hash(payload)
    turn_hash = _turn_id_hash(payload)
    agent_hash = _identity_hash(agent_id)
    identity_hashes = {
        "agent_id": agent_hash,
        "role": _identity_hash(native_type),
        "session": session_hash,
        "turn": turn_hash,
    }

    def status(value_hash: str | None, key: str, expected: object) -> str:
        if value_hash is None:
            raw = payload.get(key)
            return "MISMATCH" if raw is not None and raw != "" else "MISSING"
        if records is None:
            return "UNKNOWN"
        if not records:
            return "MISSING"
        return "MATCH" if any(child.get(expected) == value_hash for child in records) else "MISMATCH"

    statuses = {
        "agent_id": status(agent_hash, "agent_id", "agent_id_hash"),
        "session": status(session_hash, "session_id", "session_id_hash"),
        "turn": status(turn_hash, "turn_id", "turn_id_hash"),
    }
    if native_type is None:
        supplied_type = payload.get("agent_type")
        statuses["role"] = "MISMATCH" if supplied_type is not None and supplied_type != "" else "MISSING"
    elif records is None:
        statuses["role"] = "UNKNOWN"
    elif not records:
        statuses["role"] = "MISSING"
    else:
        statuses["role"] = "MATCH" if any(
            child.get("agent_type") == native_type and child.get("role") == role
            for child in records
        ) else "MISMATCH"

    if matched_record is not None:
        statuses["lifecycle_binding"] = "MATCH"
    elif records is None:
        statuses["lifecycle_binding"] = "UNKNOWN"
    elif not records or any(value == "MISSING" for value in statuses.values()):
        statuses["lifecycle_binding"] = "MISSING"
    else:
        exact_identity = next((child for child in records if
            child.get("agent_id_hash") == agent_hash
            and child.get("agent_type") == native_type
            and child.get("role") == role
            and child.get("session_id_hash") == session_hash
            and child.get("turn_id_hash") == turn_hash), None)
        if exact_identity is None:
            statuses["lifecycle_binding"] = "MISMATCH"
        elif exact_identity.get("managed") is not True or exact_identity.get("handoff_bound") is not True:
            statuses["lifecycle_binding"] = "MISSING"
        else:
            statuses["lifecycle_binding"] = "MISMATCH"
    return statuses, identity_hashes


def _bound_child_pretool_diagnostic(root: Path, payload: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    """Return the guard's exact binding result and hash-only failure details."""
    try:
        task_id = _active_task_id(root)
        if task_id is None:
            statuses, hashes = _child_binding_field_statuses(None, payload, None)
            return False, {"field_status": statuses, "identity_hashes": hashes}
        with task_authority._lock(root):
            state = _load_lifecycle(_lifecycle_path(root, task_id), task_id)
            record = _bound_child_record(state, payload)
            statuses, hashes = _child_binding_field_statuses(state, payload, record)
            return record is not None, {"field_status": statuses, "identity_hashes": hashes}
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        statuses, hashes = _child_binding_field_statuses(None, payload, None)
        statuses["lifecycle_binding"] = "UNKNOWN"
        return False, {"field_status": statuses, "identity_hashes": hashes}


def _record_bound_role_session_denial(root: Path, payload: dict[str, Any], diagnostic: dict[str, Any]) -> None:
    """Record a bounded, hash-only diagnostic for one denied child PreToolUse."""
    observed_at_ns = time.time_ns()
    call_id = payload.get("tool_call_id") or payload.get("call_id") or payload.get("id")
    call_id_hash = _identity_hash(call_id)
    event_hash = hashlib.sha256(json.dumps({
        "identity_hashes": diagnostic.get("identity_hashes"),
        "call_id_hash": call_id_hash,
        "observed_at_ns": observed_at_ns,
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    statuses = diagnostic.get("field_status")
    if not isinstance(statuses, dict):
        return
    item = {
        "event_hash": event_hash,
        "denial_code": "THALIRIS_BOUND_ROLE_SESSION_REQUIRED",
        "identity_hashes": diagnostic.get("identity_hashes"),
        "field_status": statuses,
        "missing_fields": sorted(key for key, value in statuses.items() if value == "MISSING"),
        "mismatch_fields": sorted(key for key, value in statuses.items() if value == "MISMATCH"),
        "observed_at_ns": observed_at_ns,
    }
    with task_authority._lock(root):
        path = _session_dir(root, payload) / "runtime.json"
        state = _load_runtime(path)
        _runtime_metadata(state, payload)
        records = state.setdefault("bound_role_session_denials", [])
        if isinstance(records, list) and len(records) < MAX_RAW_RECORDS:
            records.append(item)
        _write_capture(path, state)


def _bound_child_parent_message(root: Path, payload: dict[str, Any]) -> bool:
    """Permit only an exact bound child's unambiguous native parent target."""
    target = _delegation_input(payload).get("target")
    if not isinstance(target, str) or not target:
        return False
    task_id = _active_task_id(root)
    if task_id is None:
        return False
    try:
        with task_authority._lock(root):
            state = _load_lifecycle(_lifecycle_path(root, task_id), task_id)
            child = _bound_child_record(state, payload)
            if child is None:
                return False
            if child["depth"] == 1:
                return target == "/root"
            if child["depth"] != 2:
                return False
            parents = [parent for parent in state["children"] if isinstance(parent, dict)
                and parent.get("managed") is True and parent.get("handoff_bound") is True
                and parent.get("depth") == 1
                and parent.get("agent_id_hash") == child["parent_agent_id_hash"]
                and parent.get("role") == child["parent_role"]
                and parent.get("turn_id_hash") == child["parent_turn_id_hash"]
                and parent.get("session_id_hash") == child["session_id_hash"]
                and parent.get("handoff_id") == child["root_handoff_id"]]
            if len(parents) != 1:
                return False
            target_hash = _identity_hash(target)
            parent = parents[0]
            if target_hash not in {parent.get("agent_id_hash"), parent.get("task_name_hash")}:
                return False
            return sum(
                target_hash in {record.get("agent_id_hash"), record.get("task_name_hash")}
                for record in state["children"]
                if isinstance(record, dict) and record.get("managed") is True and record.get("handoff_bound") is True
            ) == 1
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False


def _session_id_hash(payload: dict[str, Any]) -> str | None:
    value = payload.get("session_id")
    return _identity_hash(value) if isinstance(value, str) and value else None


def _turn_id_hash(payload: dict[str, Any]) -> str | None:
    value = payload.get("turn_id")
    return _identity_hash(value) if isinstance(value, str) and value else None


def _register_spawn_evidence(task_state: dict[str, Any], handoff_id: str, role: str,
                             handoff_text: str, parent: dict[str, Any] | None,
                             selection: dict[str, Any] | None = None) -> bool:
    """Carry opaque selected references, never requirements or global context."""
    candidate, refs, durable_paths = "UNKNOWN", [], []
    parent_id = parent["handoff_id"] if parent else None
    if parent is not None:
        matches = [item for item in task_state.get("evidence_continuity", {}).get("handoffs", [])
                   if item["id"] == parent_id]
        if len(matches) != 1:
            return False
        # Parent lineage is exact, but relevance is still Controller-owned.
        # Record Scanner facts without guessing that every parent requirement
        # applies. Controller can judge the observation against selected refs.
        candidate, refs = matches[0]["candidate"], []
    else:
        markers = re.findall(r"(?m)^thaliris-evidence: (.+)$", handoff_text)
        if len(markers) > 1:
            raise ValueError("ambiguous evidence selection")
        if not markers and selection is None:
            return False
        metadata = selection
        if markers:
            marker = json.loads(markers[0])
            if not isinstance(marker, dict) or set(marker) - {"candidate", "requirement_refs", "durable_paths"}:
                raise ValueError("invalid selected evidence metadata")
            if selection is not None and any(marker.get(key, default) != selection.get(key, default)
                    for key, default in (("candidate", "UNKNOWN"), ("requirement_refs", []), ("durable_paths", []))):
                raise ValueError("conflicting readable marker and dispatch selection")
            metadata = marker
        candidate, refs = metadata.get("candidate", "UNKNOWN"), metadata.get("requirement_refs", [])
        durable_paths = metadata.get("durable_paths", [])
    record = {"id": handoff_id, "parent_handoff_id": parent_id, "candidate": candidate,
              "producer": "handoff:" + handoff_id, "requirement_refs": list(refs)}
    if durable_paths:
        if role != "curator":
            raise ValueError("durable paths require Curator")
        record["durable_paths"] = durable_paths
    core._register_evidence_handoff(task_state, record)
    return True


def _write_evidence_reservation(root: Path, task_state: dict[str, Any],
                                path: Path, ledger: dict[str, Any] | None, *,
                                after_state_write: Callable[[], None] | None = None) -> None:
    """Commit under the task lock; restore exact protected bytes on write failure.

    No Native dispatch is released until both existing stores are written. A
    process interruption still follows ordinary authority-conflict recovery.
    """
    paths = (core._state_path(root), path, task_authority.path(root))
    previous = {target: target.read_bytes() if target.exists() else None for target in paths}
    try:
        core._write_state(root, task_state)
        if after_state_write is not None:
            after_state_write()
        task_authority.checkpoint(root)
        if ledger is not None:
            _write_capture(path, ledger)
    except BaseException:
        for target, content in previous.items():
            if content is None:
                target.unlink(missing_ok=True)
            else:
                core._atomic_write(target, content)
        raise


def _parallel_dispatch_policy(root: Path, session_hash: str | None = None) -> dict[str, Any] | None:
    """Return a validated, Controller-selected parallel dispatch contract.

    Presence alone never widens dispatch: the caller must also be the current
    owning Controller session.  A malformed or stale contract fails closed.
    """
    if session_hash is None:
        return None
    try:
        authority = task_authority.check(root)
        if authority is None or active_controller_owner(root, authority["task_id"]) != session_hash:
            return None
        contract = authority.get("contract", {})
        policy = contract.get("parallel_dispatch") if isinstance(contract, dict) else None
        if not isinstance(policy, dict) or policy.get("enabled") is not True:
            return None
        from thaliris import authority as core_authority
        core_authority.validate_contract(contract)
        return policy
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def _parallel_contract_invalid(root: Path, session_hash: str | None) -> bool:
    """Deny-only: the owning Controller's contract names ``parallel_dispatch`` but Core refuses it.

    A contract stored before the current Core validator (for example one with
    cross-domain overlapping write scopes, admitted before ``ca46611``) must
    not silently fall back to the legacy rules, under which workstream-less
    writers could run side by side. Unreadable authority is not evidence here;
    the ordinary authorization checks refuse it on their own.
    """
    if session_hash is None:
        return False
    try:
        authority = task_authority.read(root)
        contract = authority.get("contract") if isinstance(authority, dict) else None
        if not isinstance(contract, dict) or "parallel_dispatch" not in contract:
            return False
        if active_controller_owner(root, authority["task_id"]) != session_hash:
            return False
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return False
    from thaliris import authority as core_authority
    try:
        core_authority.validate_contract(contract)
    except (core.ThalirisError, ValueError, TypeError, KeyError):
        return True
    return False


def _pending_reservations(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Read legacy and parallel pending reservation fields as one collection."""
    values: list[dict[str, Any]] = []
    singular = state.get("pending_authorized_spawn")
    if isinstance(singular, dict):
        values.append(singular)
    many = state.get("pending_authorized_spawns", [])
    if isinstance(many, list):
        for item in many:
            if isinstance(item, dict) and all(item.get("handoff_id") != prior.get("handoff_id") for prior in values):
                values.append(item)
    return values


def _set_pending_reservations(state: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """Write the collection; the legacy singular slot is always its first item."""
    state["pending_authorized_spawn"] = items[0] if items else None
    state["pending_authorized_spawns"] = list(items[1:])


def _remove_pending_reservation(state: dict[str, Any], handoff_id: str) -> dict[str, Any] | None:
    """Remove one reservation and promote the next into the legacy slot."""
    items = _pending_reservations(state)
    found = next((item for item in items if item.get("handoff_id") == handoff_id), None)
    _set_pending_reservations(state, [item for item in items if item is not found])
    return found


def _release_dispatch_selection(root: Path, ledger: dict, pending: dict) -> dict | None:
    """Return only the logical selection of an unbound failed attempt to its owner."""
    # Earlier ledgers already prove preselection for work, but a role alone
    # cannot distinguish a selection from a readable handoff marker.
    owner = ledger.get("owner_session_id_hash")
    if (not (pending.get("preselected") or pending.get("work"))
            or pending.get("role_resolution") or pending.get("depth") != 1
            or not owner or pending["session_id_hash"] != owner
            or any(child.get("handoff_id") == pending["handoff_id"] and child.get("handoff_bound")
                   for child in ledger["children"] if isinstance(child, dict))):
        return
    task = core._load_state(root, active=True)
    if _task_key(task["task_id"]) != ledger["task_id_hash"]:
        return
    handoff = next((item for item in task.get("evidence_continuity", {}).get("handoffs", [])
                    if item["id"] == pending["handoff_id"]), None)
    if handoff is None:
        return
    if not re.fullmatch(r"handoff-[0-9a-f]{32}", pending["handoff_id"]):
        return
    name = dispatch.retry_name(pending["handoff_id"])
    selection = {
        "package_id": pending.get("package_id") or pending["handoff_id"][-24:],
        **{key: pending[key] for key in ("role", "expected_agent_type", "work", "custom_role", "custom_role_id", "external", "fulfillment") if key in pending},
        **{key: handoff[key] for key in ("candidate", "requirement_refs", "durable_paths") if key in handoff},
        "owner_session_id_hash": owner, "retry_workstream": pending.get("workstream_id")}
    ledger.setdefault("dispatch_retries", {})[name] = selection
    return dispatch.receipt(selection, name)


def _reconcile_consumed_reservations(state: dict[str, Any]) -> bool:
    """Drop stale reservation copies only when the ledger has the exact consumer."""
    pending = _pending_reservations(state)
    remaining = []
    metadata = ("role", "session_id_hash", "task_revision", "producer", "payload_hash",
                "depth", "root_handoff_id", "parent_agent_id_hash", "parent_role",
                "parent_turn_id_hash", "spawn_tool_use_id_hash", "spawn_turn_id_hash", "work", "package_id", "custom_role", "custom_role_id", "external")
    for reservation in pending:
        matches = [child for child in state["children"] if isinstance(child, dict)
                   and child.get("handoff_id") == reservation["handoff_id"]]
        if len(matches) == 1:
            child = matches[0]
            same_dispatch = (all(child.get(key) == reservation.get(key) for key in metadata)
                and child.get("agent_type") == reservation["expected_agent_type"]
                and not child.get("native_status_conflict"))
            bound = (child.get("managed") is True and child.get("handoff_bound") is True
                and child.get("handoff_created_at_ns") == reservation["created_at_ns"]
                and isinstance(reservation.get("native_agent_id_hash"), str)
                and child.get("agent_id_hash") == reservation["native_agent_id_hash"]
                and child.get("native_identity_source") == reservation.get("native_identity_source")
                and child.get("native_identity_source") in {"legacy_spawn_response", "app_server_subagent_activity"})
            terminal = (child.get("managed") is False and child.get("handoff_bound") is False
                and child.get("authorized_sequence") == reservation["authorized_sequence"]
                and child.get("created_at_ns") == reservation["created_at_ns"]
                and _native_execution_terminal(child)
                and ((child.get("native_terminal_source") in {"list_agents", "interrupt_agent"}
                      and isinstance(reservation.get("task_name_hash"), str)
                      and child.get("task_name_hash") == reservation["task_name_hash"])
                     or (child.get("native_terminal_source") in {"wait_agent", "close_agent"}
                         and isinstance(reservation.get("native_agent_id_hash"), str)
                         and child.get("agent_id_hash") == reservation["native_agent_id_hash"])))
            if same_dispatch and (bound or terminal):
                continue
        remaining.append(reservation)
    if len(remaining) == len(pending):
        return False
    _set_pending_reservations(state, remaining)
    return True


# Under a parallel policy write classification follows the handoff, not the
# role name: a repo-writing role that declares a write workstream is writing;
# without one it is admitted only as an enforced read-only dispatch
# (``parallel_readonly``), so read fan-out never needs or contends for a
# workstream. These roles gather facts or reason by function, so a missing
# workstream admits them read-only; every other repo-writing role is an
# executor whose job is writing and still needs a declared write workstream.
_PARALLEL_READ_TYPE_ROLES = frozenset({"investigator", "reasoning-specialist"})


def _parallel_executor_role(role: object) -> bool:
    """Implementer, focused-implementer, curator or any other registered writing role."""
    return isinstance(role, str) and role not in _PARALLEL_READ_TYPE_ROLES and roles.repo_write_allowed(role)


def _parallel_record_writes(record: dict[str, Any]) -> bool:
    """A reservation or child counts as a live writer unless it was admitted read-only.

    Records written before ``parallel_readonly`` existed carry no flag; a
    repo-writing role among them is counted as a writer (fail closed).
    """
    role = record.get("role")
    return isinstance(role, str) and roles.repo_write_allowed(role) and record.get("parallel_readonly") is not True


def _live_parallel_writes(state: dict[str, Any]) -> list[object]:
    """Workstream ids of live top-level writing dispatches: pending, or bound and unfinished."""
    live: list[object] = [item.get("workstream_id") for item in _pending_reservations(state)
                          if item.get("depth") == 1 and _parallel_record_writes(item)]
    live.extend(child.get("workstream_id") for child in state.get("children", [])
                if isinstance(child, dict) and child.get("depth") == 1 and child.get("managed") is True
                and _parallel_record_writes(child)
                and child.get("management_disposition") != _DISPOSED
                and (not _native_execution_terminal(child) or child.get("native_status_conflict")))
    return live


def _workstream_scope(stream: dict[str, Any]) -> list[str] | None:
    """Core-canonical declared write surface, or None when it is absent or unusable.

    Core's ``canonical_scope`` is the one normalisation (NFC, casefold,
    backslash to ``/``, collapsed and stripped separators); a spelling Core
    rejects is unusable, which the overlap check treats as undeclared (fail closed).
    """
    from thaliris import authority as core_authority
    scope = stream.get("scope")
    items = [scope] if isinstance(scope, str) else scope if isinstance(scope, list) else None
    if not items:
        return None
    paths = []
    for item in items:
        if not isinstance(item, str):
            return None
        try:
            paths.append(core_authority.canonical_scope(item))
        except ValueError:
            return None
    return paths


def _parallel_domain_overlap(declared: dict[object, dict[str, Any]], stream: dict[str, Any],
                             live: list[object]) -> str | None:
    """Explain why a new write workstream overlaps a live one, or None.

    Declared scope paths are compared across every live write workstream (a
    path equal to, inside or containing another). A write workstream without a
    usable declared scope cannot run beside another live write workstream.
    """
    mine = _workstream_scope(stream)
    for other_id in live:
        other = declared.get(other_id) if isinstance(other_id, str) else None
        if other is not None and other.get("mode") != "write":
            continue
        if other_id == stream.get("id"):
            continue
        theirs = _workstream_scope(other) if other is not None else None
        label = json.dumps(other_id) if isinstance(other_id, str) else "<unrecorded>"
        if mine is None or theirs is None:
            return ("has no declared scope to compare with live write workstream " + label
                    if mine is None else "cannot be compared with live write workstream " + label
                    + ", whose scope is undeclared")
        from thaliris import authority as core_authority
        if any(core_authority.scopes_overlap(a, b) for a in mine for b in theirs):
            return "overlaps the declared scope of live write workstream " + label
    return None


def _pending_for_payload(root: Path, state: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any] | None:
    matches = [item for item in _pending_reservations(state) if _spawn_parent_matches(root, item, payload)]
    return matches[0] if len(matches) == 1 else None


def _reserve_managed_spawn(
    root: Path,
    payload: dict[str, Any],
    expected_task_id: str | None = None,
    *,
    updated_input: list[dict[str, Any]] | None = None,
) -> str:
    """Atomically reserve one unbound dispatch for the selected task."""
    task_id = expected_task_id or _active_task_id(root)
    if task_id is None:
        return ""
    expected_agent_type = _native_spawn_agent_type(payload)
    role = _native_agent_roles().get(expected_agent_type) if expected_agent_type is not None else None
    if role is None:
        return (_permission_deny("THALIRIS_MANAGED_AGENT_REQUIRED: managed binding requires one exact supported Thaliris profile.")
                if _managed_spawn_requested(payload) else "")
    tool_input = _delegation_input(payload)
    if not _explicit_fresh_spawn(tool_input):
        return _permission_deny('THALIRIS_ISOLATION_REQUIRED: use fork_turns="none" (V2) or fork_context=false (V1).')
    if (payload.get("tool_name", payload.get("tool")) in {"collaborationspawn_agent", "collaboration.spawn_agent"}
            and "none" in tool_input):
        # The observed V2 wire expects a fork_turns value, never a 'none'
        # field. Reject before touching the reservation. Do not infer a
        # terminal callback from a Host argument-error string.
        return _permission_deny('THALIRIS_INVALID_SPAWN_INPUT: use fork_turns="none" without a separate none field.')
    nested = payload.get("agent_id") is not None or payload.get("agent_type") is not None
    overrides = {key: tool_input[key] for key in ("model", "reasoning_effort", "thinking", "model_reasoning_effort") if tool_input.get(key) is not None}
    if nested and roles.is_astra_model(tool_input.get("model")):
        return _permission_deny("THALIRIS_ROLE_SESSION_DELEGATION: explicit Astra selection is Controller-only. Respect user model policy and frozen constraints.")
    authority = task_authority.check(root)
    if authority is not None and authority["contract"].get("execution_constraint") == "luna-only":
        if overrides:
            return _permission_deny("THALIRIS_EXECUTION_CONSTRAINT: the frozen luna-only binding does not permit per-spawn overrides.")
        binding = roles.get_codex_binding(role)
        if binding is not None and expected_agent_type != binding.native_profile:
            return _permission_deny("THALIRIS_EXECUTION_CONSTRAINT: luna-only permits only the ordinary semantic role profiles.")
    target_binding = roles.get_codex_binding(role)
    ordinary_native_profile = (
        target_binding is not None
        and expected_agent_type == target_binding.native_profile
    )
    if overrides and target_binding is not None and expected_agent_type != target_binding.native_profile:
        return _permission_deny("THALIRIS_ROLE_MODEL_OVERRIDE: an exceptional compatibility profile retains its selected binding.")
    if nested and target_binding is not None and expected_agent_type != target_binding.native_profile:
        return _permission_deny("THALIRIS_ROLE_SESSION_DELEGATION: exceptional profiles are Controller-only.")
    session_id_hash = _session_id_hash(payload)
    if session_id_hash is None:
        return _permission_deny("THALIRIS_MANAGED_SESSION_REQUIRED: managed spawn authorization requires a current session identity.")
    # The parallel contract widens only the owning Controller's own top-level
    # dispatch. Child hook payloads may carry the Controller's session id, so
    # nesting (an agent_id/agent_type actor), never session equality, decides:
    # a nested spawn keeps the one-Scanner-per-parent and one-unbound-dispatch
    # rules and never reserves or consumes a workstream.
    parallel_policy = None if nested else _parallel_dispatch_policy(root, session_id_hash)
    parallel_invalid = parallel_policy is None and not nested and _parallel_contract_invalid(root, session_id_hash)
    try:
        with task_authority._lock(root):
            # Re-read while holding the same lock used by task mutations.
            if _active_task_id(root) != task_id:
                return _permission_deny("THALIRIS_MANAGED_SPAWN_UNAVAILABLE: the active task changed before authorization.")
            if _session_fenced(root, session_id_hash):
                return _permission_deny("THALIRIS_ABANDONED_SESSION: this native session belongs to an abandoned managed task.")
            path = _lifecycle_path(root, task_id)
            state = _load_lifecycle(path, task_id)
            if not nested:
                authority = task_authority.check(root)
            if not nested and authority is None and active_controller_owner(root, task_id) != session_id_hash:
                return _permission_deny("THALIRIS_ACTIVE_OWNER_REQUIRED: ACTIVE spawn requires the owning Hook session.")
            parent = _bound_child_record(state, payload) if nested else None
            if nested and (parent is None or parent.get("depth") != 1 or not roles.delegation_allowed(parent["role"], role)):
                return _permission_deny("THALIRIS_ROLE_SESSION_DELEGATION: exact bound depth-one Executor/Reviewer parent and Investigator target required.")
            if not nested and not roles.delegation_allowed("controller", role):
                return _permission_deny("THALIRIS_ROLE_SESSION_DELEGATION: unsupported Controller target.")
            # A Controller-disposed conflict remains history, never authority.
            # Undisposed conflicts still block: name each so only it is disposed.
            blocking = _undisposed_identity_conflicts(state)
            if blocking:
                return _permission_deny(_identity_conflict_denial(root, task_id, path, blocking))
            _reconcile_consumed_reservations(state)
            selection = state.get("next_evidence_dispatch") if not nested else None
            workstream_id = _dispatch_workstream_id(payload)
            # A retry explicitly selects one released attempt. A normal name
            # can only use the fresh slot, even with identical role and stream.
            name = tool_input.get("task_name")
            retries = state.get("dispatch_retries", {})
            stream_id = workstream_id if parallel_policy is not None else None
            retry = isinstance(name, str) and name.startswith(dispatch.RETRY_PREFIX)
            direct = dispatch.direct_requested(name)
            task_state = core._load_state(root, active=True)
            if task_state.get("task_id") != task_id:
                return _permission_deny("THALIRIS_MANAGED_SPAWN_UNAVAILABLE: the active task changed before authorization.")
            if direct:
                if nested or authority is None or active_controller_owner(root, task_id) != session_id_hash:
                    return _permission_deny("THALIRIS_DIRECT_DISPATCH: use the owning Controller of an ACTIVE task.")
                if selection is not None or _pending_reservations(state):
                    return _permission_deny("THALIRIS_EVIDENCE_DISPATCH_PENDING: resolve the pending dispatch first. See task-recovery.")
                if not _bounded_name("/root/" + name):
                    return _permission_deny("THALIRIS_DIRECT_DISPATCH: shorten task_name or use task-evidence-register.")
                requested = _identity_hash("/root/" + name)
                if any((child.get("task_name_hash") or child.get("agent_id_hash")) == requested
                       for child in state["children"]):
                    return _permission_deny("THALIRIS_DIRECT_DISPATCH: name already used. Keep the candidate and refs "
                                            "in task-evidence-register and spawn with a fresh ordinary name.")
                try:
                    selection = dispatch.direct_selection(name, task_state)
                except ValueError as exc:
                    return _permission_deny(f"THALIRIS_DIRECT_DISPATCH: {exc}")
                if selection["expected_agent_type"] != expected_agent_type:
                    return _permission_deny("THALIRIS_DIRECT_DISPATCH: use " + selection["expected_agent_type"]
                                            + " for this work or select an explicit profile via task-evidence-register.")
                if dispatch.prior_feedback(task_state, selection):
                    return _permission_deny("THALIRIS_DIRECT_DISPATCH: use task-evidence-register and read prior_feedback before handing off.")
                selection.update(owner_session_id_hash=session_id_hash, package_id=secrets.token_hex(12))
            elif retry:
                selection = retries.get(name)
                if nested or not selection or selection["retry_workstream"] != stream_id:
                    return _permission_deny(
                        "THALIRIS_DISPATCH_RETRY_CONFLICT: stale retry name or wrong workstream. "
                        "Use the owning Controller's task-recovery for the current task_name and workstream.")
            elif not nested and selection is None and not (isinstance(name, str) and name.strip()) and any(
                    item["role"] == role and item["retry_workstream"] == stream_id for item in retries.values()):
                return _permission_deny(
                    "THALIRIS_DISPATCH_NAME_REQUIRED: an unmarked spawn cannot select a retry. "
                    "Use task-recovery's retry task_name, or a fresh name or next_dispatch for new work.")
            if selection is not None and (
                    selection["owner_session_id_hash"] != session_id_hash
                    or active_controller_owner(root, task_id) != session_id_hash
                    or selection["role"] != role
                    or selection["expected_agent_type"] != expected_agent_type):
                if retry:
                    return _permission_deny(
                        "THALIRIS_EVIDENCE_DISPATCH_CONFLICT: retry requires its owning Controller and exact profile. "
                        "See task-recovery. To withdraw just this retry, include task_name in cancel_next_dispatch.")
                return _permission_deny(
                    "THALIRIS_EVIDENCE_DISPATCH_CONFLICT: selected dispatch requires its exact owning Controller, role and native profile"
                    f" (selected: {selection['expected_agent_type']}). It stays unconsumed. Spawn that profile, or the owning"
                    " Controller cancels or replaces it with task-evidence-register input"
                    ' {"cancel_next_dispatch":{"reason":"<actual decision>"}} (optionally with a new "next_dispatch").')
            if role in roles.EXTERNAL_RELAYS:
                if not selection or not selection.get("external") or nested:
                    return _permission_deny("XHOST_SELECTION_REQUIRED: use consult --json for a new external brief. Spawn only for an existing relay_command.")
                if overrides or authority["contract"].get("execution_constraint"):
                    return _permission_deny("XHOST_ROUTE_REFUSED: use external.model without native overrides or frozen constraints.")
                from . import xhost
                foreign = xhost.handoff_in(core._load_state(root, active=True), selection["external"]["handoff_id"])
                if not foreign or foreign["run_state"] != "reserved" or foreign["executor_host"] != roles.EXTERNAL_RELAYS[role]:
                    return _permission_deny("XHOST_RESERVATION_REQUIRED: cancel this selection and register a new brief.")
            work = selection.get("work") if selection else None
            # Ordinary tasks retain one Scanner slot per exact parent.  A
            # Controller-selected parallel contract permits distinct
            # workstreams while keeping the parent/identity checks intact.
            # Reuse the per-handoff read-only guard even outside parallel tasks.
            # A named write stream cannot widen rule-based screening.
            parallel_readonly = work == "screen"
            if parallel_invalid:
                # The stored contract names parallel_dispatch but Core refuses
                # it: no writer may fall back to the legacy rules. Read-type
                # dispatch proceeds, enforced read-only.
                if _parallel_executor_role(role):
                    return _permission_deny(
                        "THALIRIS_PARALLEL_CONTRACT_INVALID: the authority contract declares parallel_dispatch but it"
                        " fails the current Core validation (for example overlapping write scopes admitted by an older"
                        " Core), so no writing dispatch is authorized under it. Re-admit the task with a valid"
                        " parallel_dispatch contract (or none); read-type roles may still be dispatched read-only.")
                parallel_readonly = parallel_readonly or roles.repo_write_allowed(role)
            elif parallel_policy is not None:
                declared = {item.get("id"): item for item in parallel_policy.get("workstreams", []) if isinstance(item, dict)}
                executor = _parallel_executor_role(role)
                if executor and not isinstance(workstream_id, str):
                    return _permission_deny("THALIRIS_PARALLEL_WORKSTREAM_REQUIRED: each parallel handoff of a writing role must"
                                            " name exactly one declared write workstream (thaliris-workstream: <id>).")
                stream = declared.get(workstream_id) if isinstance(workstream_id, str) else None
                if isinstance(workstream_id, str) and stream is None:
                    return _permission_deny("THALIRIS_PARALLEL_WORKSTREAM_UNKNOWN: handoff workstream is not declared by the owning Controller.")
                if executor and stream.get("mode") != "write":
                    return _permission_deny("THALIRIS_PARALLEL_WRITE_WORKSTREAM_REQUIRED: a writing role needs a declared"
                                            " write workstream; name one with mode \"write\" and its scope.")
                # A repo-writing role is writing only with a declared write
                # workstream; otherwise it is admitted read-only and, like
                # non-writing roles, never refused for count, duplication or overlap.
                writing = not parallel_readonly and roles.repo_write_allowed(role) and stream is not None and stream.get("mode") == "write"
                parallel_readonly = parallel_readonly or (roles.repo_write_allowed(role) and not writing)
                if writing:
                    live = _live_parallel_writes(state)
                    if workstream_id in live:
                        return _permission_deny("THALIRIS_PARALLEL_WORKSTREAM_DUPLICATE: this declared write workstream already has a"
                                                " pending or unfinished dispatch; a new dispatch may reuse it only after the"
                                                " previous one is terminal (completed, failed, interrupted, shut down or disposed).")
                    # Overlap of live write domains is the only mechanical refusal.
                    overlap = _parallel_domain_overlap(declared, stream, live)
                    if overlap is not None:
                        return _permission_deny(
                            "THALIRIS_PARALLEL_DOMAIN_OVERLAP: write workstream " + json.dumps(workstream_id)
                            + " " + overlap + ". Declare disjoint write scopes in the authority contract, or wait"
                            " until the overlapping write workstream is terminal; read work never conflicts.")
                    # No adapter cap of its own: a missing budget is uncapped; a
                    # stated one counts live top-level writing dispatches only.
                    budget = parallel_policy.get("budget")
                    if type(budget) is int and len(live) >= budget:
                        return _permission_deny(
                            f"THALIRIS_PARALLEL_DISPATCH_BUDGET: the authority contract sets {budget} concurrent top-level"
                            " writing dispatches and all are live; observe or dispose one before another handoff.")
            elif nested and any(isinstance(child, dict) and child.get("management_disposition") != "ABANDONED_DEPENDENCY" and child.get("parent_agent_id_hash") == parent["agent_id_hash"] and child.get("managed") is True and not _native_execution_terminal(child) for child in state["children"]):
                return _permission_deny("THALIRIS_SCANNER_SLOT_ACTIVE: this exact parent already has a live Scanner; coordinate its result before another same-parent Scanner")
            if _pending_reservations(state) and parallel_policy is None:
                return _permission_deny("THALIRIS_UNBOUND_DISPATCH_PENDING: associate or cancel this one unbound native dispatch before another same-task dispatch; missing Host identity fields cannot choose between reservations.")
            constraint = authority["contract"].get("execution_constraint") if authority else None
            route_decision, routed_input = _ordinary_native_role_routing(
                root, payload, enabled=constraint != "luna-only", work=work)
            if route_decision:
                return route_decision
            if work is not None:
                if routed_input is not None and (updated_input is None or not any(
                        isinstance(payload.get(key), dict) for key in ("tool_input", "input"))):
                    return _permission_deny(
                        "THALIRIS_DISPATCH_INPUT_REQUIRED: cannot return the selected defaults for this spawn. "
                        "Supply native tool_input or input, or specify model and reasoning_effort explicitly.")
                try:
                    dispatch.specialization(root, selection)
                    hint = dispatch.hint(root, selection, constraint)
                except ValueError as exc:
                    return _permission_deny(str(exc))
                if work in dispatch.GUARDED_WORK and not ordinary_native_profile:
                    from . import codex_adapter, profile_compatibility
                    conflict = profile_compatibility.check(root, codex_adapter._codex_home(),
                        expected_agent_type, hint, cwd=payload.get("cwd"), require_fixed=True)
                    if conflict:
                        return _permission_deny(conflict)
            state["sequence"] = int(state.get("sequence", 0)) + 1
            handoff_text = _delegation_text(_delegation_input(payload))
            if not isinstance(handoff_text, str) or not handoff_text.strip():
                return _permission_deny("THALIRIS_HANDOFF_REQUIRED: managed spawn requires an explicit Controller handoff message.")
            named = recovery_context.named_request(handoff_text)
            if selection is not None and "fulfillment" in selection:
                selected_name = recovery_context.request_ref(selection["fulfillment"])
                if named is not None and named != selected_name:
                    return _permission_deny("THALIRIS_FULFILLMENT_CONFLICT: the readable request differs from the selected request and case.")
                named = selected_name
            if named is not None and roles.repo_write_allowed(role) and not parallel_readonly:
                entry = fulfillment.get(root, *named)
                if entry is None:
                    return _permission_deny("THALIRIS_FULFILLMENT_UNKNOWN: register the exact named request and case before dispatch.")
                if entry["status"] == "satisfied":
                    return _permission_deny(f"THALIRIS_FULFILLMENT_SATISFIED: {named[0]}/{named[1]} is fulfilled for criteria "
                                            f"{entry['criteria_version']}. Read its receipt with task-fulfillment-list.")
            payload_hash = hashlib.sha256(handoff_text.encode("utf-8")).hexdigest()
            handoff_material = f"{task_id}\0{task_state['revision']}\0{session_id_hash}\0{state['sequence']}\0{payload_hash}"
            handoff_id = f"handoff-{hashlib.sha256(handoff_material.encode('utf-8')).hexdigest()[:32]}"
            evidence_registered = _register_spawn_evidence(task_state, handoff_id, role, handoff_text, parent,
                {key: selection[key] for key in ("candidate", "requirement_refs", "durable_paths") if key in selection}
                if selection is not None else None)
            inbox_ref = recovery.inbox_append(root, task_id, "handoff", handoff_id,
                {"message": handoff_text, "role": role, "selected_evidence": selection,
                 "parent_handoff_id": parent["handoff_id"] if parent else None})
            # The workstream binding stays in the adapter's own reservation and
            # child records; Core's continuity handoff schema has no such field.
            if evidence_registered:
                task_state["revision"] += 1
            prior_pending = _pending_reservations(state)
            new_pending = {
                "role": role,
                "expected_agent_type": expected_agent_type,
                "session_id_hash": session_id_hash,
                "authorized_sequence": state["sequence"],
                "task_name_hash": None,
                "handoff_id": handoff_id,
                "task_revision": task_state["revision"],
                "producer": "controller",
                "payload_hash": payload_hash,
                "created_at_ns": time.time_ns(),
                "parent_agent_id_hash": parent["agent_id_hash"] if parent else None,
                "parent_role": parent["role"] if parent else "controller",
                "parent_turn_id_hash": parent["turn_id_hash"] if parent else None,
                "depth": 2 if parent else 1,
                "root_handoff_id": parent["handoff_id"] if parent else handoff_id,
                "spawn_tool_use_id_hash": _identity_hash(payload.get("tool_use_id")) if isinstance(payload.get("tool_use_id"), str) else None,
                "spawn_turn_id_hash": _turn_id_hash(payload),
            }
            if selection is not None:
                if retry:
                    del retries[name]
                elif not direct:
                    del state["next_evidence_dispatch"]
                new_pending["package_id"] = selection["package_id"]
                new_pending["preselected"] = True
                if "external" in selection:
                    new_pending["external"] = selection["external"]
                if named is not None:
                    new_pending["fulfillment"] = {"request_id": named[0], "case_id": named[1]}
            if work is not None:
                # Compare Host observations with the exact PreToolUse decision,
                # even if PostToolUse echoes different or incomplete arguments.
                route = (routed_input or tool_input) if ordinary_native_profile and not constraint else hint
                new_pending["work"] = work
                if "custom_role" in selection:
                    new_pending.update(custom_role=selection["custom_role"], custom_role_id=selection["custom_role_id"])
                new_pending["expected_route"] = {key: route.get(key) for key in ("model", "reasoning_effort")}
                # A requested name is only a consistency check on an official
                # activity. Never publish it as returned native navigation.
                if (_bounded_name(name) and re.fullmatch(r"[a-z0-9_]+", name)
                        and new_pending["spawn_tool_use_id_hash"] and new_pending["spawn_turn_id_hash"]):
                    new_pending["requested_path_hash"] = _identity_hash("/root/" + name)
            if parallel_policy is not None and isinstance(workstream_id, str):
                new_pending["workstream_id"] = workstream_id
            if parallel_readonly:
                # Enforced by the readonly guards exactly like a non-writing role.
                new_pending["parallel_readonly"] = True
            # Without a parallel contract ``prior_pending`` is empty (refused
            # above); with one, the first reservation stays in the legacy slot.
            _set_pending_reservations(state, prior_pending + [new_pending])
            effort = next((overrides[key] for key in ("reasoning_effort", "model_reasoning_effort")
                           if isinstance(overrides.get(key), str) and overrides[key].strip()), None)
            if effort is not None and len(effort) <= 128:
                # Only the Controller's explicit spawn argument is known here; a routed default stays unreported.
                efforts = state.get("spawn_efforts")
                efforts = {**(efforts if isinstance(efforts, dict) else {}), handoff_id: effort.strip()}
                state["spawn_efforts"] = dict(list(efforts.items())[-MAX_RAW_RECORDS:])
            _runtime_metadata(state, payload)
            if evidence_registered:
                _write_evidence_reservation(root, task_state, path, state)
                _best_effort_record(recovery.inbox_projected, root, task_id, inbox_ref)
            else:
                _write_capture(path, state)
            if updated_input is not None and routed_input is not None:
                if isinstance(payload.get("tool_input"), dict):
                    updated_input.append(routed_input)
                elif isinstance(payload.get("input"), dict):
                    updated_input.append(routed_input)
    except core.ThalirisError as exc:
        if exc.code == "TASK_STATE_CAPACITY_EXCEEDED":
            return _permission_deny("THALIRIS_MANAGED_SPAWN_UNAVAILABLE: TASK_STATE_CAPACITY_EXCEEDED. "
                                    "The raw handoff remains in the Inbox. Read task-recovery before retrying.")
        return _permission_deny("THALIRIS_MANAGED_SPAWN_UNAVAILABLE: managed authorization could not be reserved.")
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return _permission_deny("THALIRIS_MANAGED_SPAWN_UNAVAILABLE: managed authorization could not be reserved.")
    return ""


_DISPOSED = "ABANDONED_DEPENDENCY"
_CONFLICT_DISPOSITION_FIELDS = frozenset({"management_disposition", "disposition_reason"})
# Identity collisions are append-only history: ids hash content plus index, so
# records are never removed or reordered. At most this many may be undisposed
# before one overflow sentinel stands in for every further collision; the list
# never exceeds the total cap, after which an unrecorded-count field blocks.
MAX_UNDISPOSED_IDENTITY_COLLISIONS = 16
MAX_IDENTITY_COLLISION_RECORDS = 64
_COLLISION_OVERFLOW = "IDENTITY_COLLISION_OVERFLOW"
_UNRECORDED_COLLISIONS = "identity_collisions_unrecorded"
# Mutable evidence counter on a sentinel; excluded so its id stays stable.
_CONFLICT_ID_EXCLUDED_FIELDS = _CONFLICT_DISPOSITION_FIELDS | {"unrecorded_count"}


def _record_identity_collision(state: dict[str, Any], record: dict[str, Any]) -> None:
    """Append one collision without ever losing its blocking effect.

    Disposed records stay as history and do not count toward the undisposed
    capacity. Beyond it, one undisposed overflow sentinel (disposable only by
    its exact --conflict-id) blocks for every unrecorded collision. If even the
    total record cap is spent, a sticky unrecorded count blocks without an id.
    """
    collisions = state.setdefault("identity_collisions", [])
    if not isinstance(collisions, list):
        return  # Malformed history already blocks authorization and close.
    undisposed = [item for item in collisions
        if not (isinstance(item, dict) and item.get("management_disposition") == _DISPOSED)]
    sentinel = next((item for item in undisposed
        if isinstance(item, dict) and item.get("overflow") == _COLLISION_OVERFLOW), None)
    if sentinel is not None:
        count = sentinel.get("unrecorded_count")
        sentinel["unrecorded_count"] = (count if isinstance(count, int) and count >= 0 else 0) + 1
        return
    if len(undisposed) < MAX_UNDISPOSED_IDENTITY_COLLISIONS and len(collisions) < MAX_IDENTITY_COLLISION_RECORDS - 1:
        collisions.append(record)
    elif len(collisions) < MAX_IDENTITY_COLLISION_RECORDS:
        # The first unrecorded collision is nested so no handoff or actor
        # selector can dispose the sentinel implicitly.
        collisions.append({"overflow": _COLLISION_OVERFLOW, "first_unrecorded": dict(record),
            "observed_at_ns": time.time_ns(), "unrecorded_count": 1})
    else:
        count = state.get(_UNRECORDED_COLLISIONS)
        state[_UNRECORDED_COLLISIONS] = (count if isinstance(count, int) and count >= 0 else 0) + 1


def _conflict_id(kind: str, index: int, record: object) -> str:
    """Stable id for one append-only conflict record, excluding its disposition."""
    material = ({key: value for key, value in record.items() if key not in _CONFLICT_ID_EXCLUDED_FIELDS}
                if isinstance(record, dict) else record)
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return f"{kind}-" + hashlib.sha256(f"{index}\0{encoded}".encode("utf-8")).hexdigest()[:24]


def _undisposed_identity_conflicts(state: dict[str, Any]) -> list[dict[str, Any]]:
    """List conflicts that still block new authorization and close.

    Each item names its exact local disposal: a handoff for a handoff-bearing
    child, otherwise an explicit conflict id. Malformed records stay blocking
    without an id; they are evidence for a separate repair decision.
    """
    blocking: list[dict[str, Any]] = []
    for index, child in enumerate(state.get("children", [])):
        if not isinstance(child, dict) or not child.get("native_status_conflict") or child.get("management_disposition") == _DISPOSED:
            continue
        handoff = child.get("handoff_id")
        blocking.append({"kind": "child", "handoff_id": handoff if isinstance(handoff, str) else None,
            "conflict_id": None if isinstance(handoff, str) else _conflict_id("child", index, child.get("agent_id_hash")),
            "role": child.get("role"), "turn_identity": "UNKNOWN" if child.get("native_turn_identity_unknown") else "RECORDED"})
    collisions = state.get("identity_collisions")
    if collisions and not isinstance(collisions, list):
        return blocking + [{"kind": "collision", "handoff_id": None, "conflict_id": None}]
    for index, item in enumerate(collisions or []):
        if isinstance(item, dict) and item.get("management_disposition") == _DISPOSED:
            continue
        overflow = isinstance(item, dict) and item.get("overflow") == _COLLISION_OVERFLOW
        handoff = item.get("pending_handoff_id") if isinstance(item, dict) else None
        blocking.append({"kind": "collision", "handoff_id": handoff if isinstance(handoff, str) else None,
            "conflict_id": _conflict_id("collision", index, item) if isinstance(item, dict) else None,
            **({"overflow": True, "unrecorded_count": item.get("unrecorded_count")} if overflow else {})})
    if state.get(_UNRECORDED_COLLISIONS):
        blocking.append({"kind": "collision", "handoff_id": None, "conflict_id": None, "exhausted": True,
            "unrecorded_count": state.get(_UNRECORDED_COLLISIONS)})
    return blocking


def _identity_conflict_denial(root: Path, task_id: str, path: Path, blocking: list[dict[str, Any]]) -> str:
    """Name each blocking conflict and its exact Controller disposal command."""
    try:
        revision: object = core._load_state(root, active=True)["revision"]
        lifecycle_sha: object = task_authority.digest(path)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        revision, lifecycle_sha = "<revision>", "<lifecycle-sha256>"
    items = []
    for item in blocking[:4]:
        if item["kind"] == "child":
            label = f"child handoff {item['handoff_id']}" if item["handoff_id"] else f"unbound child {item['conflict_id']}"
            label += f" (role {item.get('role')}, native turn identity {item.get('turn_identity')})"
        elif item.get("exhausted"):
            items.append(f"identity collision record capacity exhausted ({item.get('unrecorded_count')} further"
                         " collisions unrecorded, actors UNKNOWN): preserve it for a separate repair decision")
            continue
        elif item.get("overflow"):
            label = (f"identity collision overflow {item['conflict_id']} ({item.get('unrecorded_count')} collisions"
                     " unrecorded, actors UNKNOWN)")
        else:
            label = f"identity collision {item['conflict_id']}" + (f" during handoff {item['handoff_id']}" if item["handoff_id"] else "")
        if item["handoff_id"]:
            selector = f"--handoff-id {item['handoff_id']}"
        elif item["conflict_id"]:
            selector = f"--conflict-id {item['conflict_id']}"
        else:
            items.append(label + ": malformed record; preserve it for a separate repair decision")
            continue
        items.append(f"{label}: --task-id {task_id} task-dispose-dependency {selector} --base-revision {revision}"
                     f" --expected-lifecycle-sha256 {lifecycle_sha} --reason <actual decision>")
    more = f"; {len(blocking) - 4} more" if len(blocking) > 4 else ""
    return ("THALIRIS_NATIVE_IDENTITY_COLLISION: undisposed conflicting native identity blocks new role-session"
            " authorization and close. Other bound children keep their own grants. Disposal keeps the record as"
            " history and leaves native execution UNKNOWN; it fences the disposed actor unless that actor is still"
            " bound to another undisposed handoff, and the result reports agent_fenced. " + " | ".join(items) + more)


def _open_native_dependencies(ledger: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Project outstanding handoffs only. A missing native listing changes no ledger facts."""
    bound = [("bound", row) for row in ledger["children"]
             if isinstance(row, dict) and row.get("managed") is True and row.get("handoff_bound") is True
             and row.get("management_disposition") != _DISPOSED and not _native_execution_terminal(row)]
    return bound + [("pending", row) for row in _pending_reservations(ledger)]


def _exceptional_handoffs(ledger: dict[str, Any]) -> list[dict[str, Any]]:
    """Select ended bound handoffs with adverse or conflicting native evidence."""
    return [row for row in ledger.get("children", [])
            if isinstance(row, dict) and row.get("managed") is True and row.get("handoff_bound") is True
            and isinstance(row.get("handoff_id"), str) and row.get("management_disposition") != _DISPOSED
            and _native_execution_terminal(row)
            and (row.get("native_status_conflict") or row["native_terminal_status"] != "completed")]


def _dependencies_missing_from_list(ledger: dict[str, Any], payload: dict[str, Any]) -> bool:
    """A full list can prompt a review. It cannot establish termination or change ownership."""
    tool = payload.get("tool_name") or payload.get("tool")
    if not isinstance(tool, str) or _tool_basename(tool) != "list_agents" or _delegation_input(payload).get("path_prefix"):
        return False
    response = _post_tool_response(payload)
    if _native_response_contract("list_agents", response) != "CURRENT_V2":
        return False
    visible = {_identity_hash(entry["agent_name"]) for entry in response["agents"]}
    return any((row.get("task_name_hash") or row.get("agent_id_hash")) not in visible
               for _, row in _open_native_dependencies(ledger))


def dependency_recovery_hint(task_id: str) -> str:
    return (f"Owning Controller: use the pinned runner with --task-id {task_id} task-recovery "
            "for unresolved dependencies, exceptional handoffs and conditional disposal commands. Absence proves no termination.")


def dependency_recovery(root: Path, state: dict[str, Any], ledger: dict) -> dict[str, Any] | None:
    """Called under the task lock after task-recovery verifies authority and owner."""
    from . import controller_instructions

    task_id = state["task_id"]
    path = _lifecycle_path(root, task_id)
    outstanding = _open_native_dependencies(ledger)
    if not outstanding:
        return None
    handoffs = {item["id"]: item for item in (state.get("evidence_continuity") or {}).get("handoffs", [])}
    runner = controller_instructions.runner_command(_host_home_path() / HOST_RUN_SCRIPT_NAME)
    quoted_root = "'" + str(root).replace("'", "''") + "'" if os.name == "nt" else shlex.quote(str(root))
    prefix = f"{runner} --root {quoted_root} --task-id {task_id}"
    digest = task_authority.digest(path)
    rows = []
    for binding, row in outstanding:
        identifier = row.get("handoff_id")
        registered = handoffs.get(identifier, {})
        item = {"binding": binding, "handoff_id": identifier, "role": row.get("role"),
                **{key: row[key] for key in ("package_id", "work", "custom_role", "external", "workstream_id") if row.get(key)},
                "parent_handoff_id": row.get("root_handoff_id") if row.get("depth") == 2 else None,
                "task_name_hash": row.get("task_name_hash"),
                "agent_id_hash": row.get("agent_id_hash") or row.get("native_agent_id_hash"),
                "candidate": registered.get("candidate"), "requirement_refs": registered.get("requirement_refs"),
                "last_native_status": row.get("native_terminal_status") or "UNKNOWN",
                "stop_observed": row.get("stop_observed") is not None,
                "identity_conflict": bool(row.get("native_status_conflict"))}
        if isinstance(identifier, str) and re.fullmatch(r"handoff-[0-9a-f]{32}", identifier):
            item["dispose_if_abandoned"] = (
                f"{prefix} task-dispose-dependency --handoff-id {identifier} --base-revision {state['revision']}"
                f" --expected-lifecycle-sha256 {digest} --reason 'Controller relinquishes this unresolved dependency'")
        rows.append(item)
    return {
        "guidance": ("Check list_agents once. Match task_name_hash to SHA-256 of the exact UTF-8 agent_name. "
                     "Last observations can be stale. Keep live children and confirmed results. "
                     "Absence proves no termination. Dispose only a dependency you explicitly abandon. A root handoff "
                     "includes its descendants. Refresh task-recovery after each change or conflict. Native execution "
                     "and writing risk remain UNKNOWN. Isolate or coordinate shared writes before a fresh authorized "
                     "handoff for remaining work."),
        "unresolved": rows,
    }


def task_dispose_dependency(root: Path, handoff_id: str | None, base_revision: int, expected_lifecycle: str, reason: str,
                            conflict_id: str | None = None) -> dict[str, object]:
    """Controller abandonment of a dependency, without native stop evidence.

    Select one handoff (its children, pending reservation and the identity
    collisions observed for it) or one exact conflict id that has no handoff.
    """
    from . import xhost
    task_id = core.selected_task(root)
    if task_id is None or not isinstance(reason, str) or not reason.strip() or len(reason) > 4096:
        raise ValueError("TASK_DEPENDENCY_DISPOSITION_REQUIRED")
    if (handoff_id is None) == (conflict_id is None):
        raise ValueError("TASK_DEPENDENCY_DISPOSITION_REQUIRED: select exactly one --handoff-id or --conflict-id")
    with task_authority._lock(root):
        # Disposal dispatches nothing; an unmet constraint does not block it.
        task_authority.check(root, enforce_execution_constraint=False)
        state = core._load_state(root, active=True)
        if state["task_id"] != task_id:
            raise ValueError("task revision conflict")
        core.check_revision(state, base_revision)
        path = _lifecycle_path(root, task_id)
        if task_authority.digest(path) != expected_lifecycle:
            raise ValueError("TASK_LIFECYCLE_CHANGED")
        ledger = _load_lifecycle(path, task_id)
        foreign = xhost.handoff_in(state, handoff_id) if handoff_id is not None else None
        if foreign is not None and foreign.get("executor_host") in xhost.PROVIDERS:
            cancel_reason = " ".join(reason.split())[:core.FOREIGN_CANCEL_REASON_MAX]
            if not xhost.cancel(state, handoff_id, cancel_reason):
                raise ValueError("TASK_DEPENDENCY_HANDOFF_NOT_LIVE")
            ledger.setdefault("dependency_dispositions", []).append({"kind": "foreign-run", "handoff_id": handoff_id,
                "reason": reason, "management_disposition": _DISPOSED, "native_execution": "UNKNOWN"})
            _write_evidence_reservation(root, state, path, ledger)
            xhost.signal_cancel(ledger.get(xhost.DIRECT_RUNS, {}).get(handoff_id))
            return {"ok": True, "task_id": task_id, "revision": state["revision"], "handoff_id": handoff_id,
                "management_disposition": _DISPOSED, "native_execution": "UNKNOWN", "death_proof": "UNKNOWN"}
        collisions = ledger.get("identity_collisions") or []
        if not isinstance(collisions, list):
            raise ValueError("TASK_DEPENDENCY_CONFLICT_MALFORMED: preserve identity collision evidence for a separate repair decision")
        if handoff_id is not None:
            selected = [child for child in ledger["children"] if isinstance(child, dict)
                and (child.get("handoff_id") == handoff_id or child.get("root_handoff_id") == handoff_id)]
            # Any pending reservation of the collection, not only the first.
            pending_selected = [item for item in _pending_reservations(ledger)
                                if item.get("handoff_id") == handoff_id or item.get("root_handoff_id") == handoff_id]
            if not selected and not pending_selected:
                raise ValueError("TASK_DEPENDENCY_HANDOFF_NOT_FOUND")
            # Collisions observed for this dispatch, or naming one of its actors.
            actors = {child.get("agent_id_hash") for child in selected if isinstance(child.get("agent_id_hash"), str)}
            actors.update(item["native_agent_id_hash"] for item in pending_selected
                          if isinstance(item.get("native_agent_id_hash"), str))
            selected_collisions = [(index, item) for index, item in enumerate(collisions) if isinstance(item, dict)
                and item.get("management_disposition") != _DISPOSED
                and (item.get("pending_handoff_id") == handoff_id or item.get("agent_id_hash") in actors)]
        else:
            selected = [child for index, child in enumerate(ledger["children"]) if isinstance(child, dict)
                and not isinstance(child.get("handoff_id"), str) and child.get("native_status_conflict")
                and child.get("management_disposition") != _DISPOSED
                and _conflict_id("child", index, child.get("agent_id_hash")) == conflict_id]
            selected_collisions = [(index, item) for index, item in enumerate(collisions) if isinstance(item, dict)
                and item.get("management_disposition") != _DISPOSED
                and _conflict_id("collision", index, item) == conflict_id]
            pending_selected = []
            if len(selected) + len(selected_collisions) != 1:
                raise ValueError("TASK_DEPENDENCY_CONFLICT_NOT_FOUND")
        records = ledger.setdefault("dependency_dispositions", [])
        fence = _read_abandoned_child_fence(root)
        agents = _read_abandoned_agent_hashes(root)
        fencing: list[dict[str, object]] = []
        for child in selected:
            child_fenced = isinstance(child.get("agent_id_hash"), str)
            records.append({"kind": "child", "record": dict(child), "reason": reason,
                "management_disposition": "ABANDONED_DEPENDENCY", "native_execution": child.get("native_terminal_status") or "UNKNOWN"})
            child["management_disposition"] = "ABANDONED_DEPENDENCY"
            if child_fenced:
                agents.add(child["agent_id_hash"])
            fencing.append({"kind": "child", "agent_fenced": child_fenced,
                "agent_fence_reason": None if child_fenced else "no native actor identity recorded"})
            identity = {key: child.get(key) for key in ("agent_id_hash", "session_id_hash", "turn_id_hash")}
            if all(isinstance(value, str) for value in identity.values()) and identity not in fence:
                fence.append(identity)
        # A live actor of another, undisposed handoff keeps that handoff's own
        # grants; disposing this collision never silently abandons it.
        retained: dict[object, list[object]] = {}
        for child in ledger["children"]:
            if (isinstance(child, dict) and child.get("managed") is True
                    and child.get("management_disposition") != _DISPOSED):
                retained.setdefault(child.get("agent_id_hash"), []).append(child.get("handoff_id"))
        for index, item in selected_collisions:
            identifier = _conflict_id("collision", index, item)
            agent = item.get("agent_id_hash")
            if item.get("overflow") == _COLLISION_OVERFLOW:
                fence_reason: str | None = "overflow sentinel records no actor; unrecorded actors stay UNKNOWN"
            elif not isinstance(agent, str) or re.fullmatch(r"[0-9a-f]{64}", agent) is None:
                fence_reason = "no native actor identity recorded"
            elif agent in retained:
                fence_reason = "actor still bound to undisposed handoff " + ", ".join(
                    handoff if isinstance(handoff, str) else "<unbound>" for handoff in retained[agent])
            else:
                fence_reason = None
            fenced = fence_reason is None
            if fenced:
                agents.add(agent)
            records.append({"kind": "collision", "conflict_id": identifier, "record": dict(item), "reason": reason,
                "management_disposition": _DISPOSED, "native_execution": "UNKNOWN",
                "agent_fenced": fenced, "agent_fence_reason": fence_reason})
            fencing.append({"kind": "collision", "conflict_id": identifier, "agent_fenced": fenced,
                "agent_fence_reason": fence_reason})
            item["management_disposition"] = _DISPOSED
            item["disposition_reason"] = reason
        retry = None
        for pending in pending_selected:
            records.append({"kind": "pending", "record": dict(pending), "reason": reason,
                "management_disposition": "ABANDONED_DEPENDENCY", "native_execution": "UNKNOWN"})
            pending_fenced = isinstance(pending.get("native_agent_id_hash"), str)
            if pending_fenced:
                agents.add(pending["native_agent_id_hash"])
            fencing.append({"kind": "pending", "agent_fenced": pending_fenced,
                "agent_fence_reason": None if pending_fenced else "no native actor identity recorded"})
            # Remove exactly this reservation; the next one is promoted into
            # the legacy slot, so the rest of the collection stays pending.
            _remove_pending_reservation(ledger, pending["handoff_id"])
            retry = _release_dispatch_selection(root, ledger, pending) or retry
        prior_fence = _abandoned_child_fence_path(root)
        value = json.loads(prior_fence.read_text(encoding="utf-8")) if prior_fence.is_file() else {"version": 1}
        _write_capture(prior_fence, {**value, "version": 1, "children": fence, "agent_id_hashes": sorted(agents)})
        _write_capture(path, ledger)
        revision = state["revision"]
        # Keep unbound reservations for native retry. A disposed bound
        # transport, however, has relinquished its external assignment.
        cancelled = []
        for child in selected:
            if child.get("external"):
                foreign_id = child["external"]["handoff_id"]
                if xhost.cancel(state, foreign_id, "Native transport disposed"):
                    cancelled.append(foreign_id)
        _record_disposed_usage(state, [child.get("handoff_id") for child in selected]
                               + [pending.get("handoff_id") for pending in pending_selected])
        state["revision"] = revision + 1
        core._write_state(root, state)
        task_authority.checkpoint(root)
        for foreign_id in cancelled:
            xhost.signal_cancel(ledger.get(xhost.DIRECT_RUNS, {}).get(foreign_id))
    unfenced = [entry["agent_fence_reason"] for entry in fencing if not entry["agent_fenced"]]
    return {"ok": True, "task_id": task_id, "revision": state["revision"], "handoff_id": handoff_id,
        **({"retry_available": retry} if retry else {}),
        **({"conflict_id": conflict_id} if conflict_id is not None else {}),
        "disposed_collision_ids": [_conflict_id("collision", index, item) for index, item in selected_collisions],
        # Fencing is per disposed record: a disposal is not a fence when the
        # actor still holds another undisposed handoff's grants.
        "agent_fenced": not unfenced, "agent_fence_reason": "; ".join(unfenced) if unfenced else None,
        "fencing": fencing,
        "management_disposition": "ABANDONED_DEPENDENCY", "native_execution": "UNKNOWN", "death_proof": "UNKNOWN",
        "writing_risk": "UNKNOWN", "coordination_required": "ISOLATE_OR_COORDINATE_ACTUAL_SHARED_WRITES"}


def task_state_recovery_blocker(root: Path, task_id: str) -> str | None:
    """Fail closed if the incompatible task still has lifecycle authority."""
    relative = f".context/audit/lifecycle/{_task_key(task_id)}.json"
    try:
        path = core._safe_without_final_symlink(root, relative)
    except ValueError:
        return "lifecycle state path traverses a symlink or escapes the repository"
    if not path.is_file():
        if path.exists():
            return "lifecycle state is not a regular file"
        return None
    try:
        state = _load_lifecycle(path, task_id)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return "lifecycle state is unreadable or incompatible"
    if _pending_reservations(state):
        return "an authorized spawn reservation is still pending"
    children = state.get("children")
    if not isinstance(children, list):
        return "lifecycle child state is malformed"
    if any(
        not isinstance(child, dict)
        or not _native_execution_terminal(child) or child.get("native_status_conflict")
        for child in children
    ):
        return "one or more child lifecycles are not explicitly terminal"
    return None


def _activity_reservation(state: dict, turn_hash: str, call_hash: str) -> dict | None:
    matches = [item for item in _pending_reservations(state)
               if item.get("spawn_turn_id_hash") == turn_hash and item.get("spawn_tool_use_id_hash") == call_hash]
    return matches[0] if len(matches) == 1 else None


def _start_activity(root: Path, task_id: str, payload: dict, profile: str) -> tuple[dict, dict] | None:
    """Snapshot an exact unresolved dispatch without holding a task lock for RPC."""
    from . import codex_app_server
    session = _session_id_hash(payload)
    child = _identity_hash(payload["agent_id"])
    with task_authority._lock(root):
        state = _load_lifecycle(_lifecycle_path(root, task_id), task_id)
        if (state.get("owner_session_id_hash") != session or _session_fenced(root, session)
                or any(item.get("agent_id_hash") == child for item in state["children"])):
            return None
        reservations = _pending_reservations(state)
        if any(item.get("native_agent_id_hash") == child for item in reservations):
            return None
        if not any(item.get("requested_path_hash") and item.get("expected_agent_type") == profile
                   and item.get("session_id_hash") == session and item.get("task_name_hash") is None
                   and "native_agent_id_hash" not in item for item in reservations):
            return None
    edge = codex_app_server.native_start_activity(_host_home_path(), payload["session_id"], payload["agent_id"])
    if edge is None:
        return None
    turn, activity = edge
    pending = _activity_reservation(state, _identity_hash(turn), _identity_hash(activity["id"]))
    if (pending is None or pending.get("requested_path_hash") != _identity_hash(activity["agentPath"])
            or pending.get("task_name_hash") is not None or "native_agent_id_hash" in pending
            or pending.get("depth") != 1 or "expected_route" not in pending):
        return None
    route = pending["expected_route"]
    return pending, codex_app_server.activity_routing(activity, route["model"], route["reasoning_effort"])


def _record_activity_routing(state: dict, pending: dict, agent_id: str, routing: dict) -> None:
    if routing:
        observations = state.setdefault("native_routing_observations", [])
        observations.append({"spawn_tool_use_id_hash": pending["spawn_tool_use_id_hash"],
            "agent_id_hash": _identity_hash(agent_id), "source": "app_server_subagent_activity",
            "routing": routing})
        del observations[:-16]


def _record_subagent_start(root: Path, payload: dict[str, Any]) -> bool:
    """Bind an authorized native child to its explicit Controller handoff."""
    task_id = _active_task_id(root)
    agent_id = payload.get("agent_id")
    agent_type = payload.get("agent_type")
    native_agent_type = _native_spawn_agent_type({"tool_input": {"agent_type": agent_type}})
    role = _native_agent_roles().get(native_agent_type) if native_agent_type is not None else None
    session_id_hash = _session_id_hash(payload)
    turn_id_hash = _turn_id_hash(payload)
    if (task_id is None or not isinstance(agent_id, str) or not agent_id or role is None
            or session_id_hash is None or turn_id_hash is None or payload.get("fenced")):
        return False
    edge = _start_activity(root, task_id, payload, native_agent_type)
    with task_authority._lock(root):
        if _active_task_id(root) != task_id or _session_fenced(root, session_id_hash):
            return False
        path = _lifecycle_path(root, task_id)
        state = _load_lifecycle(path, task_id)
        authority = task_authority.check(root)
        if authority is None and active_controller_owner(root, task_id) != session_id_hash:
            return False
        state["sequence"] = int(state.get("sequence", 0)) + 1
        child_hash = _identity_hash(agent_id)
        children = state["children"]
        exact = [item for item in _pending_reservations(state) if item.get("native_agent_id_hash") == child_hash]
        pending = exact[0] if len(exact) == 1 else None
        routing = {}
        # A concurrent Post may already have resolved this call. Require the
        # unchanged reservation and owner again before using the earlier read.
        if (edge and not exact and authority is not None and state.get("owner_session_id_hash") == session_id_hash
                and child_hash not in authority["fenced_agents"] and session_id_hash not in authority["fenced_sessions"]
                and not _abandoned_child_fenced(root, payload) and not _undisposed_identity_conflicts(state)
                and not any(item.get("agent_id_hash") == child_hash for item in children)
                and _activity_reservation(state, edge[0]["spawn_turn_id_hash"], edge[0]["spawn_tool_use_id_hash"]) == edge[0]):
            reservation, routing = edge
            pending = {**reservation, "native_agent_id_hash": child_hash,
                       "native_identity_source": "app_server_subagent_activity",
                       "task_name_hash": reservation["requested_path_hash"]}
        constrained_model_status = None
        observed_model = payload.get("model")
        if authority is not None and authority["contract"].get("execution_constraint") == "luna-only":
            # The policy, not one release's rendered model id, decides: a
            # regenerated profile on a newer model of the same family matches.
            policy = roles.execution_constraint_policy("luna-only")
            constrained_model_status = (
                "MISSING" if not isinstance(observed_model, str) or not observed_model
                else "MATCH" if policy.allows_model(observed_model)
                else "MISMATCH"
            )
        authorized = (
            isinstance(pending, dict)
            and pending.get("role_resolution") is None
            and pending.get("role") == role
            and pending.get("expected_agent_type") == native_agent_type
            and pending.get("session_id_hash") == session_id_hash
            and pending.get("native_agent_id_hash") == child_hash
            and _pending_parent_live(state, pending)
            and constrained_model_status in {None, "MATCH"}
        )
        prior = next((item for item in children if item.get("agent_id_hash") == child_hash), None)
        bound = authorized and (prior is None or (prior.get("managed") is False
            and not _native_execution_terminal(prior) and not prior.get("native_status_conflict")
            and prior.get("native_terminal_status") != "not_found"
            and prior.get("agent_type") == native_agent_type and prior.get("session_id_hash") == session_id_hash
            and prior.get("turn_id_hash") == turn_id_hash))
        bound = bound and _claim_agent_association(root, task_id, child_hash)
        if prior is None:
            child_record = {
                "agent_id_hash": child_hash,
                "agent_type": native_agent_type,
                "session_id_hash": session_id_hash,
                "turn_id_hash": turn_id_hash,
                "role": role,
                "managed": bound,
                "handoff_bound": bound,
                "handoff_id": pending.get("handoff_id") if bound else None,
                "task_revision": pending.get("task_revision") if bound else None,
                "producer": pending.get("producer") if bound else None,
                "payload_hash": pending.get("payload_hash") if bound else None,
                "handoff_created_at_ns": pending.get("created_at_ns") if bound else None,
                "started": state["sequence"],
                "native_terminal_status": None,
                "task_name_hash": pending.get("task_name_hash") if bound else None,
                "native_identity_source": pending.get("native_identity_source") if bound else None,
                **{key: pending.get(key) if bound else None for key in _BOUND_DISPATCH_FIELDS},
            }
            if constrained_model_status is not None:
                # SubagentStart is a Host observation. A failed check leaves
                # the child unbound, so its first PreToolUse is denied by the
                # existing exact-child guard and the spawn reservation stays
                # pending for Controller recovery.
                child_record["execution_constraint_model_status"] = constrained_model_status
                child_record["execution_constraint_model"] = observed_model if isinstance(observed_model, str) else None
            children.append(child_record)
            if bound:
                _record_activity_routing(state, pending, agent_id, routing)
                _remove_pending_reservation(state, pending.get("handoff_id"))
        elif bound:
            prior.update({"managed": True, "handoff_bound": True,
                "handoff_id": pending["handoff_id"], "task_revision": pending["task_revision"],
                "producer": pending["producer"], "payload_hash": pending["payload_hash"],
                "handoff_created_at_ns": pending["created_at_ns"], "task_name_hash": pending.get("task_name_hash"),
                "native_identity_source": pending.get("native_identity_source"),
                **{key: pending.get(key) for key in _BOUND_DISPATCH_FIELDS}})
            _remove_pending_reservation(state, pending.get("handoff_id"))
        elif (prior.get("managed") is True and prior.get("handoff_bound") is True
                and prior.get("management_disposition") != "ABANDONED_DEPENDENCY"
                and prior.get("agent_type") == native_agent_type
                and prior.get("session_id_hash") == session_id_hash
                and prior.get("turn_id_hash") != turn_id_hash):
            # A thread may execute another turn. Observe it without rebinding
            # the old handoff or treating its terminal fact as thread death.
            _record_native_history(prior, prior.get("native_terminal_status"), prior.get("native_terminal_source"))
            _record_native_history(prior, "started", "SubagentStart", turn_id_hash)
            prior["native_terminal_status"] = None
            prior["native_terminal_source"] = "SubagentStart"
            prior["native_turn_identity_unknown"] = True
            prior["native_status_conflict"] = True
        else:
            _record_identity_collision(state, {
                "agent_id_hash": child_hash,
                "agent_type": native_agent_type,
                "pending_handoff_id": pending.get("handoff_id") if authorized else None,
                "observed_at_ns": time.time_ns(),
            })
        _runtime_metadata(state, payload)
        _write_capture(path, state)
    # Keep only the old bounded identity-corroboration sample for diagnostics;
    # completion authority remains exclusively in the task-local lifecycle file.
    with task_authority._lock(root):
        runtime_path = _session_dir(root, payload) / "runtime.json"
        runtime = _load_runtime(runtime_path)
        _runtime_metadata(runtime, payload)
        _bounded_append(runtime, "subagent_start_agent_id_hashes", _identity_hash(agent_id))
        _bounded_append(runtime, "subagent_start_agent_types", agent_type[:80] if isinstance(agent_type, str) else None)
        runtime.setdefault("events_observed", {})["SubagentStart"] = True
        _write_capture(runtime_path, runtime)
    return bound


def _record_subagent_stop(root: Path, payload: dict[str, Any]) -> bool | str:
    """Save a proposed return. Even the last handler cannot predict Host continuation."""
    task_id = _active_task_id(root)
    if task_id is None or payload.get("fenced") is True:
        return False
    with task_authority._lock(root):
        if (_active_task_id(root) != task_id or _session_fenced(root, _session_id_hash(payload))
                or _abandoned_child_fenced(root, payload)):
            return False
        path = _lifecycle_path(root, task_id)
        state = _load_lifecycle(path, task_id)
        child = _bound_child_record(state, payload, allow_ended_report=True)
        if child is None or not lifecycle_stamp_compatible(state):
            return False
        anchor = task_authority.check(root)
        if anchor is None and state.get("owner_session_id_hash") != child["session_id_hash"]:
            return False
        message = payload.get("last_assistant_message")
        ref = None
        if isinstance(message, str) and message.strip() and not child.get("external"):
            try:
                ref = _return_receipt(root, task_id, child, message)
            except (OSError, TypeError, ValueError, KeyError) as exc:
                child["stop_capture_error"] = type(exc).__name__
        active = payload.get("stop_hook_active") is True
        if (child.get("stop_observed") is not None and ref == child.get("stop_receipt")
                and active == child.get("stop_hook_active", False) and not child.get("stop_capture_error")):
            return False
        state["sequence"] = int(state.get("sequence", 0)) + 1
        child["stop_observed"] = state["sequence"]
        child["stop_hook_active"] = active
        child.pop("stop_waitable", None)
        child.pop("stop_lookup", None)
        model = payload.get("model")
        child.update(stop_receipt=ref, stop_observed_at_ns=time.time_ns(),
                     stop_model=model if ref and isinstance(model, str) and 0 < len(model) <= 128 else None)
        if ref is not None:
            child.pop("stop_capture_error", None)
            reports = child.setdefault("stop_reports", [])
            if ref not in reports:
                reports.append(ref)
                del reports[:-MAX_RAW_RECORDS]
        _runtime_metadata(state, payload)
        if _native_execution_terminal(child):
            # A late Stop can corroborate a body or expose a concern. It cannot
            # supply a missing terminal body, revise a result or reopen a grant.
            corroborated = (message,) if ref and ref == child.get("native_return_ref") else ()
            task_state, projected = _record_child_results(root, task_id, state, [(child, corroborated)],
                                                          child["native_terminal_source"])
            _write_child_result(root, task_state, path, state, child, projected=projected)
            return True
        reason = None
        if (anchor and ref and not active and not payload.get("readonly") and _pending_parent_live(state, child)
                and child.get("native_terminal_status") != "not_found" and not _undisposed_identity_conflicts(state)):
            try:
                from . import revision_feedback
                reason = revision_feedback.offer(root, task_id, state, child, payload)
            except Exception:
                # Optional producer failure never loses the underlying report.
                reason = None
        if reason:
            child["stop_waitable"] = True
        _write_capture(path, state)
        return json.dumps({"decision": "block", "reason": reason}) if reason else True


def _return_receipt(root: Path, task_id: str, child: dict, message: str) -> str:
    return recovery.inbox_append(root, task_id, "claims", child["handoff_id"],
                                 {"message": message, "agent_id_hash": child["agent_id_hash"]})


def _return_claims(root: Path, task_id: str, child: dict, digest: str) -> list[dict]:
    receipt = recovery.inbox_get(root, task_id, digest)
    if (receipt.get("kind") != "claims" or receipt.get("handoff_id") != child["handoff_id"]
            or receipt.get("task_id") != task_id or receipt["raw"].get("agent_id_hash") != child["agent_id_hash"]):
        raise ValueError("unbound return receipt")
    return core.parse_claim_block(receipt["raw"]["message"])["claims"]


def _usage_outcome(child: dict[str, Any]) -> str:
    """Map exact recorded facts to a Core usage outcome; everything else stays unknown."""
    if child.get("management_disposition") == _DISPOSED:
        return "disposed"
    if child.get("native_status_conflict") or not _native_execution_terminal(child):
        return "unknown"
    return {"completed": "completed", "errored": "failed"}.get(str(child.get("native_terminal_status")), "unknown")


def _observe_native_supports(task: dict, handoff: dict, agent_hash: str, message: str) -> None:
    """Keep direct evidence from a newly ingested native FINAL available to task-judge.

    Core counts supports by candidate and locator. That index has no finding
    text or observation id. Keep the actual report under its own producer,
    even if another handoff has already cited the same file or check.
    """
    from thaliris.claims import CLAIM_EVIDENCE_MAX, CLAIM_REQUIREMENT_MAX, CLAIM_EVIDENCE_UNSPECIFIED
    from .codex_adapter import namespaced_observation

    identifier = handoff["id"]
    if handoff["producer"] != "handoff:" + identifier or "executor_host" in handoff:
        return
    sources = {item["id"]: item["locator"] for item in task["evidence_refs"]}
    seen = {(ref, item["text"], sources.get(source))
            for item in task["evidence_continuity"]["observations"] if item["handoff_id"] == identifier
            for ref in item["requirement_refs"] for source in item["source_refs"]}
    entries = []
    for claim in core.parse_claim_block(message)["claims"]:
        ref, locator = claim["requirement"], claim["evidence"]
        # The parser may clip refs and locators to these lengths without
        # flagging truncation. Never turn an ambiguous prefix into a binding.
        if (claim["polarity"] != "supports" or claim["basis"] not in {"read", "check"}
                or claim.get("normalized") or claim.get("text_truncated")
                or ref not in handoff["requirement_refs"] or len(ref) >= CLAIM_REQUIREMENT_MAX
                or locator == CLAIM_EVIDENCE_UNSPECIFIED or len(locator) >= CLAIM_EVIDENCE_MAX):
            continue
        key = (ref, claim["text"], locator)
        if key in seen:
            continue
        seen.add(key)
        entries.append((handoff["producer"], namespaced_observation(identifier, {
            "handoff_id": identifier, "native_actor": agent_hash, "candidate": handoff["candidate"],
            "requirement_refs": [ref], "text": claim["text"],
            "sources": [{"kind": "claim-evidence", "locator": locator,
                         "summary": f"{claim['basis']} evidence cited by a typed supports claim"}],
        })))
    if entries:
        core.append_observations(task, entries)


def _observe_earlier_reports(root: Path, task: dict, child: dict, handoff: dict, refs: set[str]) -> None:
    """Keep displaced adverse findings reviewable without projecting draft support.

    A normal child observation is an open obligation, independent of the
    handoff's single final claims marker. Preserve original Inbox bytes for
    unassigned, malformed, partial and otherwise unprojectable reports.
    """
    from .codex_adapter import namespaced_observation

    if not refs or handoff["producer"] != "handoff:" + handoff["id"] or "executor_host" in handoff:
        return
    locators = {item["id"]: item["locator"] for item in task["evidence_refs"]}
    seen = {(ref, row["text"], locators.get(source), row.get("claim", {}).get("polarity"))
            for row in task["evidence_continuity"]["observations"] if row["handoff_id"] == handoff["id"]
            for ref in row["requirement_refs"] for source in row["source_refs"]}
    for digest in sorted(refs):
        entries = []
        for claim in _return_claims(root, task["task_id"], child, digest):
            ref, locator = claim["requirement"], claim["evidence"]
            if claim["polarity"] == "supports" or ref not in handoff["requirement_refs"]:
                continue
            text = f'Prior report ({claim["polarity"]}): {claim["text"]}'
            if (ref, claim["text"], locator, claim["polarity"]) in seen or (ref, text, locator, None) in seen:
                continue
            seen.add((ref, text, locator, None))
            entries.append((handoff["producer"], namespaced_observation(handoff["id"], {
                "handoff_id": handoff["id"], "native_actor": child["agent_id_hash"],
                "candidate": handoff["candidate"], "requirement_refs": [ref], "text": text,
                "sources": [{"kind": "claim-evidence", "locator": locator,
                             "summary": f"Unconfirmed report, {claim['basis']}. Inbox {digest}"}],
            })))
        if entries:
            core.append_observations(task, entries)


def _record_child_results(root: Path, task_id: str, state: dict[str, Any],
                          entries: list[tuple[dict[str, Any], tuple[str, ...]]], source: str
                          ) -> tuple[dict[str, Any] | None, list[str]]:
    """Record exact handoffs' typed claims and adapter-observable usage in one loaded task state.

    Entries pair each child with all distinct native completion bodies
    of one hook observation. The caller holds the task lock and writes the
    returned state together with the lifecycle ledger (``_write_child_result``);
    ``None`` means the task ledger is unchanged. An Inbox projection receipt
    may be written only after the task ledger commits. Mechanism only records here.
    Core records adverse claims and missing or malformed blocks. Direct
    native supports also become open observations in this transaction and
    nothing is judged, dismissed or closed. No hook payload carries tokens,
    cost or tool-use counts, so usage holds only the observed model, an
    explicit spawn effort, the handoff-to-observation duration and the
    outcome; the rest stays null. A failure degrades to the bounded
    ``claim_ingest`` diagnostic on the child record.
    """
    task_state: dict[str, Any] | None = None
    unavailable = False
    revision = 0
    projected = []
    for child, messages in entries:
        earlier = child.get("claim_ingest") if isinstance(child.get("claim_ingest"), dict) else {}
        diagnostic: dict[str, Any] = {"source": child.get("native_terminal_source") or source,
                                      "claims": "skipped", "usage": "skipped"}
        child["claim_ingest"] = diagnostic
        handoff_id = child.get("handoff_id")
        if child.get("managed") is not True or child.get("handoff_bound") is not True or not isinstance(handoff_id, str):
            continue
        if task_state is None and not unavailable:
            try:
                task_authority.check(root)
                task_state = core._load_state(root, active=True)
                if task_state.get("task_id") != task_id:
                    raise ValueError("task changed")
                revision = task_state["revision"]
            except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                task_state, unavailable = None, True
        if task_state is None:
            diagnostic.update(claims="error:TASK_UNAVAILABLE", usage="error:TASK_UNAVAILABLE")
            continue
        exact = child.get("management_disposition") != _DISPOSED and not child.get("native_status_conflict")
        reports = set(child.get("stop_reports", ()))
        bodies = {}
        if child.get("external"):
            # External claims are imported exactly once by Core from the provider
            # result, never from a transport's free-form summary.
            if exact and _native_execution_terminal(child):
                from . import xhost
                foreign_id = child["external"]["handoff_id"]
                foreign = xhost.handoff_in(task_state, foreign_id)
                # A shell session already running may outlive normal relay
                # completion. Only an interruption or a never-launched run
                # loses its owner at this point.
                if foreign and (foreign["run_state"] == "reserved" or child["native_terminal_status"] != "completed"):
                    xhost.cancel(task_state, foreign_id, "Native transport ended before delivery")
        elif child.get("management_disposition") != _DISPOSED and not child.get("native_turn_identity_unknown"):
            for message in messages:
                try:
                    bodies[_return_receipt(root, task_id, child, message)] = message
                except (OSError, ValueError, TypeError, KeyError) as exc:
                    diagnostic["claims"] = "error:INBOX_" + type(exc).__name__
                    exact = False
        earlier_ref = child.get("native_return_ref")
        if len(messages) > 1 or (bodies and "native_return_ref" in child and set(bodies) != {earlier_ref}):
            # Same-snapshot duplicates and out-of-order snapshots have identical
            # semantics. Keep all bodies and withhold an ambiguous projection.
            child["native_status_conflict"] = True
            exact = False
        if exact and bodies:
            child["native_return_ref"] = next(iter(bodies))
            child["native_body_hash"] = _identity_hash(messages[0])
        final_ref = child.get("native_return_ref") if exact else None
        matches_stop = final_ref and final_ref == child.get("stop_receipt")
        handoff = next((item for item in task_state.get("evidence_continuity", {}).get("handoffs", [])
                        if item["id"] == handoff_id), None)
        if handoff is None:
            child.pop("claim_ingest", None)
            continue
        prior = dict(handoff.get("usage") or {})
        reports.update(bodies)
        message = bodies.get(final_ref)
        if not earlier_ref and not child.get("external") and handoff.get("claims", {}).get("status") == "present":
            # A previous installation may have made the first Stop immutable.
            # Require proof of identical projected bytes even for plain prose,
            # a null completion or a malformed block. Never relabel that marker.
            try:
                if final_ref and final_ref not in recovery.inbox_pending(root, task_id):
                    child.pop("legacy_return_mismatch", None)
                else:
                    child["legacy_return_mismatch"] = True
            except (OSError, ValueError):
                child["legacy_return_mismatch"] = True
        if not exact:
            if diagnostic["claims"] == "skipped":
                diagnostic["claims"] = "skipped:not-exact"
        elif message is not None and (matches_stop or core.parse_claim_block(message)["status"] != "missing"):
            diagnostic["message"] = "PRESENT"
            try:
                ingested = core.ingest_claims(task_state, handoff_id, message)
                diagnostic["claims"] = "already_ingested" if ingested["already_ingested"] else str(ingested["status"])
                if not child.get("legacy_return_mismatch"):
                    if ingested["status"] == "present":
                        _observe_native_supports(task_state, handoff, child["agent_id_hash"], message)
                    projected.append(final_ref)
            except core.ThalirisError as exc:
                diagnostic["claims"] = "error:" + str(exc.code)[:64]
            except (ValueError, TypeError, KeyError, OSError, RecursionError) as exc:
                diagnostic["claims"] = "error:" + type(exc).__name__
        elif earlier.get("claims") not in (None, "skipped"):
            diagnostic.update({key: earlier[key] for key in ("claims", "message") if key in earlier})
        if not child.get("legacy_return_mismatch"):
            reports.discard(final_ref)
        try:
            _observe_earlier_reports(root, task_state, child, handoff, reports)
        except (core.ThalirisError, OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
            diagnostic["claims"] = "error:" + str(getattr(exc, "code", type(exc).__name__))[:64]
        usage: dict[str, object] = {"outcome": _usage_outcome(child)}
        model = child.get("stop_model") if matches_stop else None
        if isinstance(model, str) and model.strip() and len(model) <= 128:
            usage["model"] = model
        effort = state.get("spawn_efforts", {}).get(handoff_id) if isinstance(state.get("spawn_efforts"), dict) else None
        if isinstance(effort, str) and effort.strip() and len(effort) <= 128:
            usage["effort"] = effort
        created = child.get("handoff_created_at_ns")
        observed = child.get("stop_observed_at_ns") if matches_stop else time.time_ns()
        if type(created) is int and type(observed) is int and observed >= created and prior.get("duration_ms") is None:
            usage["duration_ms"] = (observed - created) // 1_000_000
        if usage["outcome"] == "unknown" and prior.get("outcome") is not None:
            del usage["outcome"]  # never replace a recorded outcome with a weaker one
        usage = {key: value for key, value in usage.items() if prior.get(key) != value}
        if not usage:
            diagnostic["usage"] = "unchanged"
            continue
        try:
            core.set_handoff_usage(task_state, handoff_id, usage)
            diagnostic["usage"] = "recorded"
        except core.ThalirisError as exc:
            diagnostic["usage"] = "error:" + str(exc.code)[:64]
        except (ValueError, TypeError, KeyError) as exc:
            diagnostic["usage"] = "error:" + type(exc).__name__
    if task_state is None or task_state["revision"] == revision:
        return None, []
    task_state["revision"] = revision + 1  # one hook observation, one revision
    return task_state, projected


def _write_child_result(root: Path, task_state: dict[str, Any] | None, path: Path, state: dict[str, Any],
                        *children: dict[str, Any], projected: list[str]) -> None:
    """Write the lifecycle ledger, with the task ledger and its anchor checkpoint when it changed.

    A task-ledger write failure restores the previous bytes and still records
    the lifecycle observation: a hook never fails on an ingest error.
    """
    if task_state is not None:
        try:
            _write_evidence_reservation(root, task_state, path, state)
            for child in children:
                if child.get("external"):
                    from . import xhost
                    foreign_id = child["external"]["handoff_id"]
                    if (xhost.handoff_in(task_state, foreign_id) or {}).get("run_state") == "cancelled":
                        xhost.signal_cancel(state.get(xhost.DIRECT_RUNS, {}).get(foreign_id))
            for receipt in projected:
                _best_effort_record(recovery.inbox_projected, root, task_state["task_id"], receipt)
            return
        except Exception as exc:  # noqa: BLE001 - degrade to a diagnostic; the observation is kept below
            code = str(exc.code)[:64] if isinstance(exc, core.ThalirisError) else type(exc).__name__
            for child in children:
                if isinstance(child.get("claim_ingest"), dict):
                    child["claim_ingest"].update(claims="error:" + code, usage="error:" + code)
    _write_capture(path, state)


def _record_disposed_usage(task_state: dict[str, Any], handoff_ids: list[object]) -> None:
    """Mark disposed dispatches on their registered handoffs; a recorded specific outcome is kept."""
    registered = {item["id"]: item for item in task_state.get("evidence_continuity", {}).get("handoffs", [])}
    for handoff_id in handoff_ids:
        handoff = registered.get(handoff_id) if isinstance(handoff_id, str) else None
        if handoff is None or (handoff.get("usage") or {}).get("outcome") in {"completed", "failed", "disposed"}:
            continue
        try:
            core.set_handoff_usage(task_state, handoff_id, {"outcome": "disposed"})
        except (ValueError, TypeError, KeyError):
            continue


def _native_terminal_status(value: object) -> str | None:
    """Parse only the native status shapes supported by current evidence."""
    if isinstance(value, str) and value in {"pending_init", "running", "not_found", "interrupted", "shutdown"}:
        return value
    if (isinstance(value, dict) and set(value) == {"completed"}
            and (value["completed"] is None or isinstance(value["completed"], str))):
        return "completed"
    if isinstance(value, dict) and set(value) == {"errored"} and isinstance(value.get("errored"), str):
        return "errored"
    return None


def _native_execution_terminal(child: dict[str, Any]) -> bool:
    """Read the accepted execution observation without a second state engine."""
    status = child.get("native_terminal_status")
    return (not child.get("native_turn_identity_unknown")
            and isinstance(status, str) and status in {"completed", "interrupted", "errored", "shutdown"})


def _child_for_native_name(children: list[object], name: str) -> dict[str, Any] | None:
    name_hash = _identity_hash(name)
    matches = [
        child for child in children
        if isinstance(child, dict)
        and (child.get("task_name_hash") == name_hash
             or child.get("task_name_hash") is None and child.get("agent_id_hash") == name_hash)
    ]
    return matches[0] if len(matches) == 1 else None


def _record_native_history(child: dict[str, Any], status: object, source: object, turn_id_hash: str | None = None) -> None:
    """Retain bounded provenance, without assigning a snapshot to a Hook turn."""
    item = {"status": status, "source": source, "turn_id_hash": turn_id_hash}
    history = child.setdefault("native_observation_history", [])
    if item not in history[-1:]:
        history.append(item)
        del history[:-16]


def _observe_child_turn_reuse(root: Path, payload: dict[str, Any]) -> None:
    """A real child PreToolUse can expose reuse without a second Start hook.

    This only records execution risk. It never changes the handoff's original
    turn, its selected authority, or the permissions of a reused native actor.
    """
    task_id = _active_task_id(root)
    session, turn = _session_id_hash(payload), _turn_id_hash(payload)
    native_type = _native_spawn_agent_type({"tool_input": payload})
    if task_id is None or session is None or turn is None or native_type is None:
        return
    with task_authority._lock(root):
        task_authority.check(root)
        if _session_fenced(root, session) or _abandoned_child_fenced(root, payload):
            return
        path = _lifecycle_path(root, task_id)
        state = _load_lifecycle(path, task_id)
        matches = [child for child in state["children"] if isinstance(child, dict)
            and child.get("agent_id_hash") == _identity_hash(payload.get("agent_id"))
            and child.get("managed") is True and child.get("handoff_bound") is True
            and child.get("management_disposition") != "ABANDONED_DEPENDENCY"
            and child.get("agent_type") == native_type and child.get("session_id_hash") == session
            and child.get("turn_id_hash") != turn]
        if len(matches) != 1:
            return
        child = matches[0]
        if not child.get("native_turn_identity_unknown"):
            _record_native_history(child, child.get("native_terminal_status"), child.get("native_terminal_source"))
            child["native_terminal_status"] = None
            child["native_terminal_source"] = "PreToolUse"
        _record_native_history(child, "started", "PreToolUse", turn)
        child["native_turn_identity_unknown"] = True
        child["native_status_conflict"] = True
        _runtime_metadata(state, payload)
        _write_capture(path, state)


def _record_native_terminal(state: dict[str, Any], child: dict[str, Any], status: str, source: str) -> bool:
    """Record execution evidence without making a semantic acceptance decision."""
    if child.get("management_disposition") == "ABANDONED_DEPENDENCY":
        child.setdefault("late_native_observations", []).append({"status": status, "source": source})
        return True
    if status not in {"pending_init", "running", "not_found", "completed", "interrupted", "errored", "shutdown"}:
        return False
    if child.get("native_turn_identity_unknown"):
        # Current list/wait/control snapshots carry thread identity, not turn
        # identity. After reuse they cannot associate an old completion with
        # the current execution. Keep the observation without closing it.
        _record_native_history(child, status, source)
        if status in {"running", "pending_init"}:
            child["native_terminal_status"] = status
            child["native_terminal_source"] = source
        return True
    prior = child.get("native_terminal_status")
    if status in {"running", "pending_init"} and child.get("stop_observed") and not _native_execution_terminal(child):
        # An unrelated tool callback must not override a newer live snapshot
        # with old history. A fresh Stop or explicit snapshot can check again.
        child["stop_lookup"] = state["sequence"]
        if status == "running":
            child["stop_waitable"] = True
    if _native_execution_terminal(child) and prior != status:
        # Absence does not erase the previous terminal observation. A later
        # active snapshot may concern another turn; different terminal values
        # leave unresolved evidence rather than overwriting that history.
        if status == "not_found":
            return False
        _record_native_history(child, prior, child.get("native_terminal_source"))
        _record_native_history(child, status, source)
        if status in {"running", "pending_init"}:
            # This may be a legal subsequent turn, rather than a contradiction
            # about the ended turn. Its identity and terminal ingress remain
            # UNKNOWN; never invent a new turn or reactivate the old handoff.
            child["native_terminal_status"] = status
            child["native_terminal_source"] = source
            child["native_turn_identity_unknown"] = True
        child["native_status_conflict"] = True
        return True
    if prior == status:
        if source == "task_complete" and child.get("native_status_identity_scope") != "exact_turn":
            _record_native_history(child, prior, child.get("native_terminal_source"))
            child.update(native_terminal_source=source, native_status_identity_scope="exact_turn")
            return True
        if source in {"list_agents", "wait_agent"} and child.get("native_terminal_source") in {"interrupt_agent", "close_agent"}:
            child["native_terminal_source"] = source
            return True
        return False
    state["sequence"] = int(state.get("sequence", 0)) + 1
    child["native_terminal_status"] = status
    child["native_terminal_source"] = source
    child["native_status_identity_scope"] = "exact_turn" if source == "task_complete" else "legacy_thread_snapshot"
    return True


def _record_pending_terminal(root: Path, state: dict[str, Any], name: str, status: str, source: str) -> bool:
    """Retire an exact native dispatch without granting missing Start authority."""
    identity_hash = _identity_hash(name)
    named = [item for item in _pending_reservations(state)
             if identity_hash in (item.get("task_name_hash"), item.get("native_agent_id_hash"))]
    # A name shared by several reservations selects none of them.
    pending = named[0] if len(named) == 1 else None
    matches_task_name = isinstance(pending, dict) and pending.get("task_name_hash") == identity_hash
    matches_native_id = isinstance(pending, dict) and pending.get("native_agent_id_hash") == identity_hash
    if (status not in {"completed", "interrupted", "errored", "shutdown"}
            or not isinstance(pending, dict)
            or not (matches_task_name if source in {"list_agents", "interrupt_agent"} else matches_native_id)
            or source not in {"list_agents", "wait_agent", "interrupt_agent", "close_agent"}):
        return False
    matches = [child for child in state["children"] if isinstance(child, dict)
        and identity_hash in (child.get("task_name_hash"), child.get("agent_id_hash"))]
    if len(matches) > 1 or matches and matches[0].get("managed") is True:
        return False
    child = matches[0] if matches else {"agent_id_hash": pending.get("native_agent_id_hash"),
        "started": None}
    if matches:
        child["unbound_start_identity"] = {key: child.get(key)
            for key in ("agent_id_hash", "agent_type", "session_id_hash", "turn_id_hash", "role", "started")}
    child.update({**pending, "agent_type": pending["expected_agent_type"],
        "managed": False, "handoff_bound": False})
    # Preserve the original reservation as provenance and an identity tombstone.
    # A delayed Start may be observed, but cannot consume a later reservation.
    if not matches:
        state["children"].append(child)
    _record_native_terminal(state, child, status, source)
    _remove_pending_reservation(state, pending.get("handoff_id"))
    if status != "completed" and not child.get("native_status_conflict"):
        _release_dispatch_selection(root, state, pending)
    return True


def _native_status_call_key(payload: dict[str, Any], tool: str) -> dict[str, Any] | None:
    if not all(isinstance(payload.get(key), str) and payload[key] for key in ("session_id", "turn_id", "tool_use_id")):
        return None
    return {"tool": tool, "session_id_hash": _session_id_hash(payload),
            "turn_id_hash": _turn_id_hash(payload),
            "agent_id_hash": _identity_hash(payload.get("agent_id")),
            "tool_use_id_hash": _identity_hash(payload["tool_use_id"])}


def _record_native_status_call(root: Path, payload: dict[str, Any], tool: str) -> None:
    """Associate a status callback with the task that admitted its native call."""
    task_id = _active_task_id(root)
    key = _native_status_call_key(payload, tool)
    if task_id is None or key is None:
        return
    with task_authority._lock(root):
        path = _lifecycle_path(root, task_id)
        state = _load_lifecycle(path, task_id)
        if _session_fenced(root, key["session_id_hash"]):
            return
        if payload.get("agent_id") is not None or payload.get("agent_type") is not None:
            if _bound_child_record(state, payload) is None:
                return
        elif (state.get("owner_session_id_hash") or _pending_controller_owner(state)) != key["session_id_hash"]:
            return
        task_authority.check(root)
        calls = state.setdefault("native_status_calls", [])
        if key not in calls:
            calls.append(key)
            del calls[:-MAX_RAW_RECORDS]
            _write_capture(path, state)


def _corroborate_dispatch_identity(root: Path, task_id: str, state: dict[str, Any],
                                   pending: dict[str, Any], agent_id: str, source: str) -> None:
    """Apply an exact native call-to-child edge to an already checked dispatch."""
    agent_hash = _identity_hash(agent_id)
    if (not _pending_parent_live(state, pending)
            or pending.get("native_agent_id_hash", agent_hash) != agent_hash
            or not _claim_agent_association(root, task_id, agent_hash)):
        _record_identity_collision(state, {"source": source, "agent_id_hash": agent_hash,
            "pending_handoff_id": pending.get("handoff_id")})
        return
    pending["native_agent_id_hash"] = agent_hash
    pending["native_identity_source"] = source
    prior = next((child for child in state["children"] if isinstance(child, dict)
        and child.get("agent_id_hash") == agent_hash and child.get("managed") is False
        and not _native_execution_terminal(child) and not child.get("native_status_conflict")
        and child.get("native_terminal_status") != "not_found"
        and child.get("management_disposition") != "ABANDONED_DEPENDENCY"
        and child.get("agent_type") == pending["expected_agent_type"]
        and child.get("role") == pending["role"]
        and child.get("session_id_hash") == pending["session_id_hash"]
        and isinstance(child.get("turn_id_hash"), str)
        and child.get("execution_constraint_model_status") in {None, "MATCH"}), None)
    if prior is not None:
        prior.update({"managed": True, "handoff_bound": True,
            "handoff_id": pending["handoff_id"], "task_revision": pending["task_revision"],
            "producer": pending["producer"], "payload_hash": pending["payload_hash"],
            "handoff_created_at_ns": pending["created_at_ns"], "task_name_hash": pending.get("task_name_hash"),
            "native_identity_source": source,
            **{key: pending.get(key) for key in _BOUND_DISPATCH_FIELDS}})
        # Start preceded this exact native identity. Only a later child event
        # can deliver guidance. Never return it to this parent callback.
        if pending.get("depth") == 1:
            prior["work_prompt_pending"] = True
        _remove_pending_reservation(state, pending.get("handoff_id"))


def _reconcile_lifecycle_post_tool(root: Path, payload: dict[str, Any], tool: str) -> None:
    """Use naturally returned, identity-bound native statuses to repair liveness.

    This intentionally does not query or schedule anything.  It consumes only
    the current PostToolUse result, requires a canonical native name already
    causally bound to its exact dispatch. Native completion is independent of
    optional SubagentStop observations and of Controller semantic acceptance.
    """
    # An ordinary native dispatch cannot consume or contradict an outstanding
    # managed handoff, even when it shares the Controller session.
    if tool == "spawn_agent" and not _managed_spawn_requested(payload):
        return
    task_id = _active_task_id(root)
    response = _post_tool_response(payload)
    if task_id is None or not isinstance(response, dict):
        return
    with task_authority._lock(root):
        if _active_task_id(root) != task_id or payload.get("fenced") is True:
            return
        path = _lifecycle_path(root, task_id)
        if not path.is_file():
            return
        state = _load_lifecycle(path, task_id)
        session_hash = _session_id_hash(payload)
        if _session_fenced(root, session_hash):
            return
        nested = payload.get("agent_id") is not None or payload.get("agent_type") is not None
        if nested:
            if _bound_child_record(state, payload) is None:
                return
        elif session_hash is None or (state.get("owner_session_id_hash") or _pending_controller_owner(state)) != session_hash:
            return
        anchor = task_authority.check(root)
        changed = observed = False
        results: list[tuple[dict[str, Any], object, bool]] = []  # (child, raw native status, newly recorded)
        if (tool in _STATUS_TOOLS
                and (_native_status_call_key(payload, tool) is not None
                     or _dispatch_identity_required(root, state, session_hash))):
            key = _native_status_call_key(payload, tool)
            calls = state.get("native_status_calls", [])
            if key is None or not isinstance(calls, list) or calls.count(key) != 1:
                return
            calls.remove(key)
            changed = True
        if tool == "spawn_agent":
            pending = _pending_for_payload(root, state, payload)
            # A native tool error may follow thread creation and best-effort
            # asynchronous cleanup. It proves neither no child nor termination,
            # even when this callback matches the exact reserved call.
            if (set(response) == {"agent_id", "nickname"} and isinstance(response["agent_id"], str)
                    and response["agent_id"] and (response["nickname"] is None or isinstance(response["nickname"], str))):
                agent_hash = _identity_hash(response["agent_id"])
                if isinstance(pending, dict) and _spawn_parent_matches(root, pending, payload):
                    _corroborate_dispatch_identity(root, task_id, state, pending,
                        response["agent_id"], "legacy_spawn_response")
                    changed = True
                else:
                    candidates = [child for child in state["children"] if isinstance(child, dict)
                                  and child.get("managed") is True and child.get("task_name_hash") is None
                                  and _spawn_parent_matches(root, child, payload)]
                    latest = max(candidates, key=lambda child: child["started"], default=None)
                    if latest is not None and latest.get("agent_id_hash") != agent_hash:
                        latest["native_status_conflict"] = True
                        changed = True
            task_name = response.get("task_name")
            if set(response) == {"task_name"} and isinstance(task_name, str) and task_name:
                name_hash = _identity_hash(task_name)
                pending = _pending_for_payload(root, state, payload)
                if (isinstance(pending, dict) and _spawn_parent_matches(root, pending, payload)
                        and pending.get("task_name_hash") in {None, name_hash}):
                    pending["task_name_hash"] = name_hash
                    if "native_agent_id_hash" not in pending and _pending_parent_live(state, pending):
                        from . import codex_app_server
                        routing: dict[str, Any] = {}
                        agent_id = codex_app_server.native_spawn_identity(_host_home_path(), payload, task_name,
                            routing_observation=routing,
                            **({"expected_route": pending["expected_route"]} if "expected_route" in pending else {}))
                        if agent_id is not None:
                            _record_activity_routing(state, pending, agent_id, routing)
                            _corroborate_dispatch_identity(root, task_id, state, pending,
                                agent_id, "app_server_subagent_activity")
                    changed = True
                else:
                    candidates = [
                        child for child in state["children"]
                        if isinstance(child, dict)
                        and child.get("managed") is True
                        and child.get("task_name_hash") is None
                        and not _native_execution_terminal(child) and not child.get("native_status_conflict")
                        and child.get("native_terminal_status") != "not_found"
                        and _spawn_parent_matches(root, child, payload)
                    ]
                    if len(candidates) == 1:
                        candidates[0]["task_name_hash"] = name_hash
                        changed = True
        elif tool in {"interrupt_agent", "close_agent"}:
            tool_input = _delegation_input(payload)
            target = tool_input.get("target" if tool == "interrupt_agent" else "id")
            status = _native_terminal_status(response.get("previous_status"))
            if isinstance(target, str) and status is not None:
                child = _child_for_native_name(state["children"], target)
                if child is not None:
                    observed = True
                    changed = _record_native_terminal(state, child, status, tool)
                    results.append((child, response.get("previous_status"), changed))
                changed = _record_pending_terminal(root, state, target, status, tool) or changed
        elif tool == "wait_agent":
            # Codex V1's status map is keyed by the spawned thread ID; V2's
            # wake-only response does not carry this execution evidence.
            # Never use nicknames or a V2 task path as V1 identity aliases.
            targets = _delegation_input(payload).get("targets")
            statuses = response.get("status")
            if (set(response) == {"status", "timed_out"} and type(response["timed_out"]) is bool
                    and isinstance(statuses, dict) and isinstance(targets, list)
                    and all(isinstance(target, str) and target for target in targets)
                    and set(statuses) <= set(targets)):
                for agent_id, value in statuses.items():
                    status = _native_terminal_status(value)
                    matches = [child for child in state["children"]
                               if isinstance(child, dict)
                               and child.get("task_name_hash") is None
                               and child.get("agent_id_hash") == _identity_hash(agent_id)]
                    if status is None or len(matches) != 1:
                        if status is not None and not matches:
                            changed = _record_pending_terminal(root, state, agent_id, status, "wait_agent") or changed
                        continue
                    observed = True
                    recorded = _record_native_terminal(state, matches[0], status, "wait_agent")
                    results.append((matches[0], value, recorded))
                    changed = recorded or changed
                    changed = _record_pending_terminal(root, state, agent_id, status, "wait_agent") or changed
        elif tool == "list_agents":
            entries = response.get("agents")
            if isinstance(entries, list):
                statuses_by_name = {}
                for entry in entries:
                    if isinstance(entry, dict) and isinstance(entry.get("agent_name"), str):
                        statuses_by_name.setdefault(entry["agent_name"], set()).add(
                            _native_terminal_status(entry.get("agent_status")))
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    name, status = entry.get("agent_name"), _native_terminal_status(entry.get("agent_status"))
                    if not isinstance(name, str) or status is None:
                        continue
                    child = _child_for_native_name(state["children"], name)
                    if len(statuses_by_name[name]) != 1:
                        if child is not None and child.get("management_disposition") != _DISPOSED:
                            child["native_status_conflict"] = True
                            _record_native_history(child, status, "list_agents")
                            results.append((child, entry.get("agent_status"), True))
                            changed = True
                        continue
                    if child is None:
                        changed = _record_pending_terminal(root, state, name, status, "list_agents") or changed
                        continue
                    observed = True
                    did_reconcile = _record_native_terminal(state, child, status, "list_agents")
                    results.append((child, entry.get("agent_status"), did_reconcile))
                    changed = _record_pending_terminal(root, state, name, status, "list_agents") or changed
                    changed = changed or did_reconcile
        if (anchor and not nested and tool in _STATUS_TOOLS and _native_response_contract(tool, response) != "UNKNOWN"):
            changed = _collect_stopped_returns(root, state, payload, results, retry=True) or changed
        if changed or observed:
            _runtime_metadata(state, payload)
            _commit_native_results(root, task_id, state, results, tool)


def _terminal_result_entries(results: list[tuple[dict[str, Any], object, bool]]) -> list[tuple[dict, tuple[str, ...]]]:
    """Resolve each bound child once, after inspecting the complete snapshot."""
    groups = {}
    changed = set()
    for child, value, recorded in results:
        if (child.get("managed") is not True or child.get("handoff_bound") is not True
                or not isinstance(child.get("handoff_id"), str) or child.get("management_disposition") == _DISPOSED
                or not (_native_execution_terminal(child) or child.get("native_status_conflict"))):
            continue
        if recorded:
            changed.add(id(child))
        bodies = groups.setdefault(id(child), (child, {}))[1]
        if isinstance(value, dict) and isinstance(value.get("completed"), str) and value["completed"].strip():
            bodies[value["completed"]] = None
    return [(child, tuple(bodies)) for key, (child, bodies) in groups.items()
            if key in changed or _retry_return(child)
            or any("native_body_hash" not in child or _identity_hash(body) != child["native_body_hash"]
                   for body in bodies)]


def _subagent_start_output(root: Path, payload: dict[str, Any]) -> str:
    bound = _record_subagent_start(root, payload)
    # The parent's spawn result can arrive while startup telemetry is written.
    # Recheck the exact child under lock before returning to its first turn.
    return _child_work_output(root, "SubagentStart", payload, pending_only=not bound)


def _child_evidence_context(task: dict[str, Any], child: dict[str, Any]) -> str:
    """Expose only the selected identifiers, never task text or another handoff."""
    try:
        handoff = core._handoff(task, child["handoff_id"], rehydrate=False)
    except core.ThalirisError as exc:
        if exc.code != errors.HANDOFF_NOT_FOUND:
            raise
        return ""
    if handoff["parent_handoff_id"] is not None:
        return ""
    selected = {"handoff_id": handoff["id"], "candidate": handoff["candidate"],
                "requirement_refs": handoff["requirement_refs"]}
    if (child.get("work") and not child.get("external")
            and dispatch.WORK_ROLES.get(child["work"]) == child.get("role")):
        selected["work"] = child["work"]
    if dispatch.valid_package_id(child.get("package_id")):
        selected["package_id"] = child["package_id"]
    instruction = "Bound handoff. Use only these requirement_refs for typed claims."
    if selected.get("work") in {"implement", "design", "verify"} and task.get("checks"):
        # Project declarations only. A check touching an unselected ref is out of scope.
        refs = set(handoff["requirement_refs"])
        checks = [check["id"] for check in task["checks"]
                  if check["requirement_refs"] and refs.issuperset(check["requirement_refs"])]
        if checks:
            selected["optional_checks"] = checks[:3]
            instruction += " Optional checks use task-verify --check=<id>."
    return instruction + "\n" + json.dumps(selected, ensure_ascii=False, separators=(",", ":"))


def _child_work_output(root: Path, event: str, payload: dict[str, Any], output: str = "", *,
                       pending_only: bool = True) -> str:
    """Deliver selected evidence and optional preferences without changing tool policy."""
    try:
        response = json.loads(output) if output else {"hookSpecificOutput": {"hookEventName": event}}
        specific = response["hookSpecificOutput"]
        task_id = core.selected_task(root)
        if task_id is None or payload.get("fenced") or specific.get("permissionDecision") == "deny":
            return output
        with task_authority._lock(root):
            if _session_fenced(root, _session_id_hash(payload)) or _abandoned_child_fenced(root, payload):
                return output
            authority = task_authority.check(root)
            if (authority is None or _session_id_hash(payload) in authority["fenced_sessions"]
                    or _identity_hash(payload.get("agent_id")) in authority["fenced_agents"]):
                return output
            path = _lifecycle_path(root, task_id)
            state = _load_lifecycle(path, task_id, verify_authority=False)
            child = _bound_child_record(state, payload)
            if (child is None or child.get("depth") != 1 or child.get("stop_observed") is not None
                    or (child.get("work") and dispatch.WORK_ROLES.get(child["work"]) != child["role"])
                    or _undisposed_identity_conflicts(state)):
                return output
            if pending_only and child.get("work_prompt_pending") is not True:
                return output
            evidence = _child_evidence_context(core._load_state(root, active=True), child)
            preference = work_prompts.context(root, child["work"]) if child.get("work") and work_prompts.available() else ""
            try:
                specialization = dispatch.specialization(root, child)
            except ValueError:
                specialization = "Custom role unavailable or changed. Pause and report this to the Controller."
            if child.get("external"):
                from . import xhost
                specialization = "Only relay this command once:\n" + xhost.relay_command(
                    root, task_id, child["external"]["handoff_id"])
            if child.pop("work_prompt_pending", False):
                _write_capture(path, state)
            if evidence or preference or specialization:
                specific["additionalContext"] = "\n".join(filter(None, (specific.get("additionalContext"), evidence, specialization, preference)))
                return json.dumps(response, ensure_ascii=False, separators=(",", ":"))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, core.ThalirisError):
        pass
    return output


def _bounded_append(state: dict[str, Any], key: str, value: str | None) -> None:
    if not value:
        return
    values = state.setdefault(key, [])
    if isinstance(values, list) and value not in values and len(values) < 16:
        values.append(value)


def _bash_command(payload: dict[str, Any]) -> str | None:
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    command = tool_input.get("command") or tool_input.get("cmd")
    return command if isinstance(command, str) and command.strip() else None


def native_execution_diagnostic(root: Path) -> dict[str, Any]:
    """Explain execution-risk closure, without disposing or judging the product.

    The bounded list has exact ledger selectors; omitted rows can be read from
    the named local lifecycle file. Its digest is the disposal CAS, not a grant.
    """
    task_id = _active_task_id(root)
    blockers: list[dict[str, Any]] = []
    path = _lifecycle_path(root, task_id) if task_id is not None else None

    def add(kind: str, **details: Any) -> None:
        blockers.append({"kind": kind, **details})

    def report() -> dict[str, Any]:
        return {"closed": not blockers, "task_id": task_id,
                "expected_lifecycle_sha256": task_authority.digest(path) if path is not None else "UNKNOWN",
                "blockers": blockers[:32], "blocker_count": len(blockers),
                "omitted_blockers": max(0, len(blockers) - 32),
                "scope": "native-agent-execution",
                "external_process_termination": "UNKNOWN; agent status does not establish it",
                "next_diagnostic": {"path": path.relative_to(root).as_posix() if path is not None else None,
                                    "action": "read exact lifecycle records if blockers are omitted; preserve unknown evidence"},
                "native_execution": "UNKNOWN" if blockers else "RESOLVED_OR_DISPOSED"}

    if task_id is None:
        add("active-task-unavailable")
        return report()
    from . import xhost
    for foreign in xhost.live_handoffs(core._load_state(root, active=True)):
        add("foreign-run-unresolved", handoff_id=foreign["id"], run_state=foreign["run_state"],
            next_step="observe the launched foreign run or explicitly dispose the selected handoff")
    try:
        value = _read_lifecycle_document(path)
    except FileNotFoundError:
        anchor = task_authority.read(root)
        if not (isinstance(anchor, dict) and anchor.get("lifecycle_sha256") == "ABSENT"
                and not anchor.get("lifecycle_snapshot")):
            add("lifecycle-missing-without-absent-anchor")
        return report()
    except LifecycleVersionUnsupported as exc:
        add("lifecycle-version-unsupported", version=_raw_lifecycle_version(path), detail=str(exc)[:512],
            next_step="upgrade the adapter to one that reads this ledger version; task-abandon archives it unchanged")
        return report()
    except (OSError, ValueError):
        add("lifecycle-unreadable")
        return report()
    if (not isinstance(value, dict)
            or value.get("task_id_hash") != _task_key(task_id)
            or not isinstance(value.get("children"), list)):
        add("lifecycle-schema-or-task-conflict")
        return report()
    # Every reservation blocks, wherever it is stored; a malformed entry or
    # collection blocks too instead of being skipped.
    many = value.get("pending_authorized_spawns", [])
    if not isinstance(many, list):
        add("malformed-authorized-reservations")
        many = []
    for pending in [value.get("pending_authorized_spawn"), *many]:
        if pending is None:
            continue
        add("authorized-reservation", handoff_id=pending.get("handoff_id") if isinstance(pending, dict) else None,
            expected_agent_type=pending.get("expected_agent_type") if isinstance(pending, dict) else None,
            next_step="observe exact native dispatch result or explicitly dispose this handoff")
    dispositions = value.get("dependency_dispositions", [])
    collisions = value.get("identity_collisions") or []
    if not isinstance(collisions, list):
        add("malformed-identity-collisions")
        collisions = []
    if value.get(_UNRECORDED_COLLISIONS):
        add("unrecorded-identity-collisions", native_execution="UNKNOWN")
    for index, item in enumerate(collisions):
        if not isinstance(item, dict) or item.get("management_disposition") != "ABANDONED_DEPENDENCY" or not any(
                isinstance(disposition, dict) and disposition.get("kind") == "collision"
                and disposition.get("conflict_id") == _conflict_id("collision", index, item)
                for disposition in dispositions):
            add("identity-collision", conflict_id=_conflict_id("collision", index, item) if isinstance(item, dict) else None,
                next_step="preserve malformed evidence or explicitly dispose the exact conflict")
    abandoned = [child for child in value["children"] if isinstance(child, dict)
        and child.get("management_disposition") == "ABANDONED_DEPENDENCY"]
    if abandoned:
        try:
            fenced = _read_abandoned_agent_hashes(root)
        except (OSError, ValueError, TypeError):
            fenced = set()
            add("abandoned-agent-fence-unreadable")
        for index, child in enumerate(abandoned):
            if child.get("agent_id_hash") not in fenced or not any(
                isinstance(disposition, dict) and disposition.get("kind") == "child"
                and isinstance(disposition.get("record"), dict)
                and disposition["record"].get("agent_id_hash") == child.get("agent_id_hash")
                and disposition["record"].get("handoff_id") == child.get("handoff_id")
                for disposition in dispositions):
                add("abandoned-child-unfenced-or-unrecorded", handoff_id=child.get("handoff_id"), native_execution="UNKNOWN")
    children = [child for child in value["children"] if not isinstance(child, dict) or child.get("management_disposition") != "ABANDONED_DEPENDENCY"]
    if children and not lifecycle_stamp_compatible(value):
        add("lifecycle-protocol-conflict", adapter_protocol_version=value.get("adapter_protocol_version"),
            supported_adapter_protocols=[SUPPORTED_ADAPTER_PROTOCOLS.start, SUPPORTED_ADAPTER_PROTOCOLS.stop - 1])
    identities: set[str] = set()
    for index, child in enumerate(value["children"]):
        if isinstance(child, dict) and child.get("management_disposition") == "ABANDONED_DEPENDENCY":
            continue
        if not isinstance(child, dict):
            add("malformed-child", child_index=index)
            continue
        selector = {"handoff_id": child.get("handoff_id"), "agent_id_hash": child.get("agent_id_hash"),
                    "task_name_hash": child.get("task_name_hash"), "role": child.get("role")}
        if child.get("native_status_conflict") and not isinstance(child.get("handoff_id"), str):
            selector["conflict_id"] = _conflict_id("child", index, child.get("agent_id_hash"))
        if not _native_execution_terminal(child) or child.get("native_status_conflict"):
            add("child-native-execution-unresolved", **selector,
                native_status=child.get("native_terminal_status") or "UNKNOWN",
                native_status_conflict=child.get("native_status_conflict") is True,
                turn_identity="UNKNOWN" if child.get("native_turn_identity_unknown") else "RECORDED",
                next_step="observe exact native terminal status via supported list_agents/wait_agent; or explicitly dispose the dependency")
        child_identities = [child.get(key) for key in ("task_name_hash", "agent_id_hash") if child.get(key) is not None]
        valid = bool(child_identities) and all(isinstance(identity, str)
                and re.fullmatch(r"[0-9a-f]{64}", identity) is not None for identity in child_identities)
        if not valid or child.get("native_terminal_source") not in {"list_agents", "wait_agent", "interrupt_agent", "close_agent", "task_complete"}:
            add("child-native-identity-or-source-unverified", **selector,
                native_terminal_source=child.get("native_terminal_source") or "UNKNOWN")
        if valid:
            if set(child_identities) & identities:
                add("duplicate-child-native-identity", **selector)
            identities.update(child_identities)
    return report()


def native_execution_closed(root: Path) -> bool:
    """Check remaining execution risk, without judging handoffs or the product."""
    return native_execution_diagnostic(root)["closed"]


def managed_dependency_pending(root: Path, parent_payload: dict[str, Any] | None = None) -> bool:
    """Report whether a managed reservation or live child can be waited on."""
    task_id = _active_task_id(root)
    if task_id is None:
        return False
    try:
        value = _read_lifecycle_document(_lifecycle_path(root, task_id))
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    def selected(record: object) -> bool:
        if not isinstance(record, dict) or record.get("management_disposition") == "ABANDONED_DEPENDENCY":
            return False
        if parent_payload is None:
            return True
        return (
            record.get("depth") == 2
            and record.get("parent_agent_id_hash") == _identity_hash(parent_payload.get("agent_id"))
            and record.get("parent_turn_id_hash") == _turn_id_hash(parent_payload)
            and record.get("parent_role") == _managed_spawn_role({"tool_input": parent_payload})
            and record.get("session_id_hash") == _session_id_hash(parent_payload)
        )
    return (
        isinstance(value, dict)
        and lifecycle_stamp_compatible(value)
        and (
            any(selected(item) for item in _pending_reservations(value))
            or any(
                selected(child)
                and child.get("managed") is True
                and not _native_execution_terminal(child)
                for child in value.get("children", [])
            )
        )
    )


class _ManagedWaitUnknown(ValueError):
    """Static, bounded diagnosis; never include native text or ledger values."""

    def __init__(self, scope: str, reason: str):
        self.scope, self.reason = scope, reason
        super().__init__(reason)


def _wait_parent(state: dict[str, Any], row: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve association independently of liveness, without granting authority."""
    if not _valid_parent_metadata(row) or not isinstance(row.get("handoff_id"), str):
        raise _ManagedWaitUnknown("unattributed", "dependency association is unavailable")
    owner = state.get("owner_session_id_hash")
    if owner is not None and row.get("session_id_hash") != owner:
        raise _ManagedWaitUnknown("unattributed", "Controller ancestry is inconsistent")
    if row["depth"] == 1:
        return None
    parents = [parent for parent in state["children"] if isinstance(parent, dict)
        and parent.get("agent_id_hash") == row["parent_agent_id_hash"]]
    if (len(parents) != 1 or parents[0].get("depth") != 1
            or not _valid_parent_metadata(parents[0])
            or any(parents[0].get(key) != row.get(field) for key, field in (
                ("role", "parent_role"), ("turn_id_hash", "parent_turn_id_hash"),
                ("session_id_hash", "session_id_hash"), ("handoff_id", "root_handoff_id")))):
        raise _ManagedWaitUnknown("unattributed", "parent association is ambiguous or inconsistent")
    return parents[0]


def _wait_identity_conflicts(
    state: dict[str, Any], records: list[dict[str, Any]], scoped: list[tuple[dict[str, Any], str]],
    *, named_dependencies: bool,
) -> None:
    """Ignore only conflicts proven outside this wait; keep global guards intact."""
    def identities(row: dict[str, Any]) -> set[str]:
        return {row[key] for key in ("agent_id_hash", "native_agent_id_hash", "task_name_hash")
                if isinstance(row.get(key), str) and re.fullmatch(r"[0-9a-f]{64}", row[key])}

    def actor_ids(row: dict[str, Any]) -> set[str]:
        return {row[key] for key in ("agent_id_hash", "native_agent_id_hash") if isinstance(row.get(key), str)}

    def native_name(row: dict[str, Any]) -> object:
        # Mirror _child_for_native_name: V2 observes canonical names, while V1
        # exact target/status maps and Hook callers use native actor identity.
        return row.get("task_name_hash") or row.get("agent_id_hash") or row.get("native_agent_id_hash")

    for row, scope in scoped:
        if row.get("native_status_conflict") or row.get("native_turn_identity_unknown"):
            raise _ManagedWaitUnknown(scope, "native identity or turn status conflicts")
        names = identities(row)
        supplied = [row[key] for key in ("agent_id_hash", "native_agent_id_hash", "task_name_hash")
                    if row.get(key) is not None]
        if any(not isinstance(value, str) or value not in names for value in supplied):
            raise _ManagedWaitUnknown(scope, "native identity is malformed")
        if not names and not any(row is item for item in _pending_reservations(state)):
            raise _ManagedWaitUnknown(scope, "native identity is unavailable")
        if any(other is not row and (actor_ids(row) & actor_ids(other)
                or named_dependencies and scope == "direct-dependency" and native_name(row) is not None
                and native_name(row) == native_name(other)) for other in records):
            raise _ManagedWaitUnknown(scope, "native identity is shared by multiple records")

    # A conflicting record may be ignored only with an intact association.
    # A partial/malformed record cannot be silently classified as a sibling.
    for row in records:
        if (row.get("management_disposition") != _DISPOSED
                and (row.get("native_status_conflict") or row.get("native_turn_identity_unknown"))):
            names = identities(row)
            if not names or any(row.get(key) is not None and (not isinstance(row[key], str) or row[key] not in names)
                    for key in ("agent_id_hash", "native_agent_id_hash", "task_name_hash")):
                raise _ManagedWaitUnknown("unattributed", "conflicting native actor identity is unavailable")
            _wait_parent(state, row)

    collisions = state.get("identity_collisions")
    if (collisions is not None and not isinstance(collisions, list)) or state.get(_UNRECORDED_COLLISIONS):
        raise _ManagedWaitUnknown("unattributed", "identity collision participants are unavailable")
    for collision in collisions or []:
        if isinstance(collision, dict) and collision.get("management_disposition") == _DISPOSED:
            continue
        if not isinstance(collision, dict) or collision.get("overflow"):
            raise _ManagedWaitUnknown("unattributed", "identity collision participants are unavailable")
        if (not isinstance(collision.get("agent_id_hash"), str)
                or re.fullmatch(r"[0-9a-f]{64}", collision["agent_id_hash"]) is None):
            raise _ManagedWaitUnknown("unattributed", "identity collision actor is unavailable")
        participants = []
        for field, key in (("agent_id_hash", "agent_id_hash"), ("pending_handoff_id", "handoff_id")):
            selector = collision.get(field)
            if selector is None:
                continue
            matches = [row for row in records if row.get(key) == selector
                or field == "agent_id_hash" and row.get("native_agent_id_hash") == selector]
            # A relevant participant takes precedence over an unresolved second
            # participant; both diagnoses refuse the wait, neither disposes it.
            for row, scope in scoped:
                if any(match is row for match in matches):
                    raise _ManagedWaitUnknown(scope, "native identity collision affects this wait")
            if len(matches) != 1:
                raise _ManagedWaitUnknown("unattributed", "identity collision participant is not uniquely associated")
            participants.extend(matches)
        if not participants:
            raise _ManagedWaitUnknown("unattributed", "identity collision participants are unavailable")
        for participant in participants:
            _wait_parent(state, participant)


def _managed_wait_guard(root: Path, payload: dict[str, Any]) -> str:
    """Deny a known managed actor's empty/uncertain wait, never infer success.

    This is a pre-call check of captured exact native evidence, not a wake
    subscription. Interruptions end an agent execution; owned external process
    termination and product acceptance are separate, unproved facts.
    """
    task_id = _active_task_id(root)
    if task_id is None:
        return ""
    nested = any(payload.get(key) is not None for key in ("agent_id", "agent_type", "agentType"))
    try:
        task_authority.check(root)
        if not nested and active_controller_owner(root, task_id) != _session_id_hash(payload):
            return ""  # No authority over unrelated native waits.
        path = _lifecycle_path(root, task_id)
        state = _load_lifecycle(path, task_id)
        caller = _bound_child_record(state, payload) if nested else None
        if nested and caller is None:
            known = any(isinstance(row, dict) and row.get("agent_id_hash") == _identity_hash(payload.get("agent_id"))
                        for row in state["children"])
            if known or _managed_spawn_requested({"tool_input": payload}):
                raise _ManagedWaitUnknown("caller", "exact live caller binding is unresolved")
            return ""  # Unrelated ordinary native actor, not a managed grant.
        if any(not isinstance(row, dict) for row in state["children"]):
            raise _ManagedWaitUnknown("unattributed", "native dependency record is malformed")
        if (state["children"] or _pending_reservations(state)) and not lifecycle_stamp_compatible(state):
            raise _ManagedWaitUnknown("lifecycle", "native evidence protocol is unresolved")

        scoped = []
        if caller is not None:
            scoped.append((caller, "caller"))
            try:
                ancestor = _wait_parent(state, caller)
            except _ManagedWaitUnknown:
                raise _ManagedWaitUnknown("caller", "caller ancestry is unresolved") from None
            if ancestor is not None:
                scoped.append((ancestor, "ancestor"))
                if _native_execution_terminal(ancestor) or ancestor.get("management_disposition") == _DISPOSED:
                    raise _ManagedWaitUnknown("ancestor", "parent execution no longer supports this association")

        def selected(row: object) -> bool:
            if not isinstance(row, dict) or row.get("management_disposition") == "ABANDONED_DEPENDENCY":
                return False
            # Legacy/unbound records cannot establish a nested dependency.
            if row.get("depth") is None and row.get("handoff_id") is None and row.get("managed") is not True:
                return not nested
            parent = _wait_parent(state, row)
            return parent is caller if nested else parent is None

        rows = [row for row in state["children"] if selected(row)]
        pending = _pending_reservations(state)
        rows.extend(item for item in pending if selected(item))
        # V1 selects exact thread IDs; V2 waits across the direct dependencies.
        targets = _delegation_input(payload).get("targets")
        if targets is not None:
            if not isinstance(targets, list) or not all(isinstance(item, str) and item for item in targets):
                raise _ManagedWaitUnknown("target-selection", "native wait targets are invalid")
            hashes = {_identity_hash(item) for item in targets}
            matches = [row for row in rows if row.get("agent_id_hash", row.get("native_agent_id_hash")) in hashes]
            if len(matches) != len(hashes):
                raise _ManagedWaitUnknown("target-selection", "wait target is not an exact direct dependency")
            rows = matches
        # No target shape exempts a wait from the identity checks: an
        # unidentified reservation can never show that a named actor is
        # unrelated to it, so ``_wait_identity_conflicts`` always runs.
        records = [*state["children"], *pending]
        _wait_identity_conflicts(state, records, scoped + [(row, "direct-dependency") for row in rows],
                                 named_dependencies=targets is None)
        waitable = False
        stopped = False
        for row in rows:
            if _native_execution_terminal(row):
                if row.get("native_terminal_source") not in {"list_agents", "wait_agent", "interrupt_agent", "close_agent", "task_complete"}:
                    raise _ManagedWaitUnknown("direct-dependency", "terminal source is unavailable")
                continue
            if (row.get("stop_observed") is not None and not row.get("stop_waitable")
                    and (targets is None or row.get("task_name_hash") is not None)):
                stopped = True
                continue
            reserved = any(row is item for item in pending)
            if reserved and not (row.get("task_name_hash") or row.get("native_agent_id_hash")):
                raise _ManagedWaitUnknown("direct-dependency", "reserved dispatch has no observable native identity")
            if reserved or row.get("managed") is True and row.get("native_terminal_status") != "not_found":
                waitable = True
            else:
                raise _ManagedWaitUnknown("direct-dependency", "native dependency liveness is unknown")
        if waitable:
            return ""
        if stopped:
            return _permission_deny(
                "THALIRIS_WAIT_CHILD_STOP_OBSERVED: SubagentStop observed for a direct dependency without native terminal evidence. "
                "Use list_agents once to check native status, then close_agent if idle or completed."
                + ("" if nested else " " + dependency_recovery_hint(task_id)))
        return _permission_deny(
            "THALIRIS_WAIT_NO_UNFINISHED_DEPENDENCY: no unfinished direct managed agent dependency remains. "
            "Use available results or route the interrupted work; do not wait again on ended agents. "
            "Interruption is not success or permanent identity death; external process termination remains UNKNOWN. "
            "New work requires a fresh authorized handoff, not reuse of the ended turn.")
    except (OSError, ValueError, TypeError, KeyError) as error:
        diagnosis = (f"scope={error.scope}; {error.reason}" if isinstance(error, _ManagedWaitUnknown)
                     else "scope=lifecycle; authority or lifecycle evidence is unreadable")
        return _permission_deny(
            f"THALIRIS_WAIT_DEPENDENCY_UNKNOWN: {diagnosis}. "
            "Use one supported current native status check and resolve identity/conflict evidence before waiting; "
            "if evidence remains unavailable, return the blocker for an explicit dependency decision instead of repeating waits. "
            "Absence, messages, timeout and FINAL do not prove completion. No dependency was disposed."
            + (" " + dependency_recovery_hint(task_id) if not nested and isinstance(error, _ManagedWaitUnknown) else ""))


def _reject_non_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def _post_tool_response(payload: dict[str, Any]) -> object:
    """Read the native PostToolUse result across 0.146 payload variants."""
    tool = payload.get("tool_name") or payload.get("tool")
    is_collaboration_tool = isinstance(tool, str) and _tool_basename(tool) in _COLLABORATION_TOOL_NAMES
    for key in ("tool_response", "tool_result", "result", "output"):
        if key in payload:
            response = payload[key]
            if isinstance(response, str) and is_collaboration_tool:
                try:
                    decoded = json.loads(response, parse_constant=_reject_non_json_constant)
                except (TypeError, ValueError, json.JSONDecodeError):
                    return response
                return decoded if isinstance(decoded, dict) else response
            return response
    return None


def _record_execution_observation(root: Path, payload: dict[str, Any]) -> None:
    """Keep a privacy-preserving native payload-shape sample for doctor/probes."""
    tool = payload.get("tool_name") or payload.get("tool")
    response_field = next((key for key in ("tool_response", "tool_result", "result", "output") if key in payload), None)
    response = payload.get(response_field) if response_field is not None else None
    decoded = _post_tool_response(payload)
    item: dict[str, Any] = {
        "tool": _tool_basename(tool) if isinstance(tool, str) else "UNKNOWN",
        "response_field": response_field,
        "response_type": type(response).__name__,
        "decoded_response_type": type(decoded).__name__,
        "native_response_contract": _native_response_contract(_tool_basename(tool) if isinstance(tool, str) else "", decoded),
        "observed_at_ns": time.time_ns(),
        "outcome": _codex_bash_outcome(response) if isinstance(tool, str) and _tool_basename(tool) == "Bash" else _execution_outcome(response),
    }
    if isinstance(decoded, dict):
        item["response_keys"] = sorted(str(key) for key in decoded)[:16]
        nested = decoded.get("result")
        if isinstance(nested, dict):
            item["nested_result_keys"] = sorted(str(key) for key in nested)[:16]
        if isinstance(decoded.get("agents"), list):
            item["agent_entry_keys"] = sorted({str(key) for entry in decoded["agents"]
                if isinstance(entry, dict) for key in entry})[:16]
    with task_authority._lock(root):
        path = _session_dir(root, payload) / "runtime.json"
        state = _load_runtime(path)
        _runtime_metadata(state, payload)
        observed = state.setdefault("execution_observations", [])
        if isinstance(observed, list):
            # Retain the latest shape of each known tool. An initial burst of
            # shell calls must not permanently hide later collaboration wire.
            observed[:] = [entry for entry in observed
                if isinstance(entry, dict) and entry.get("tool") != item["tool"]]
            observed.append(item)
            del observed[:-MAX_RAW_RECORDS]
        _write_capture(path, state)


def _native_response_contract(tool: str, response: object) -> str:
    """Classify observed wire independently of unrelated wait capabilities."""
    if tool in {"followup_task", "send_message"} and response == "":
        return "CURRENT_V2"
    if not isinstance(response, dict):
        return "UNKNOWN"
    if tool == "spawn_agent":
        if set(response) == {"task_name"} and isinstance(response["task_name"], str) and response["task_name"]:
            return "CURRENT_V2"
        if (set(response) == {"agent_id", "nickname"} and isinstance(response["agent_id"], str)
                and response["agent_id"] and (response["nickname"] is None or isinstance(response["nickname"], str))):
            return "LEGACY_V1"
    if tool == "wait_agent" and type(response.get("timed_out")) is bool:
        if set(response) == {"message", "timed_out"} and isinstance(response["message"], str):
            return "CURRENT_V2"
        if set(response) == {"status", "timed_out"} and isinstance(response["status"], dict):
            return "LEGACY_V1"
    if (tool == "list_agents" and set(response) == {"agents"} and isinstance(response["agents"], list)
            and all(isinstance(entry, dict) and isinstance(entry.get("agent_name"), str)
                and _native_terminal_status(entry.get("agent_status")) is not None for entry in response["agents"])):
        return "CURRENT_V2"
    if (tool == "interrupt_agent" and set(response) == {"previous_status"}
            and _native_terminal_status(response["previous_status"]) is not None):
        return "CURRENT_V2"
    return "UNKNOWN"


def _post_tool_succeeded(response: object) -> bool:
    """Treat a completed PostToolUse spawn as success unless it says failure."""
    if isinstance(response, dict):
        if any(response.get(key) is True or response.get(key) not in (None, False, "") for key in ("isError", "failed", "error")):
            return False
        status = response.get("status")
        if isinstance(status, str) and status.strip().lower() in {"error", "failed", "failure", "rejected"}:
            return False
        nested = response.get("result")
        if isinstance(nested, dict):
            return _post_tool_succeeded(nested)
        return True
    if isinstance(response, str) and response.strip().lower() in {"error", "failed", "rejected"}:
        return False
    return True


def _execution_outcome(response: object) -> str:
    """Parse an explicit terminal-result contract for a future supported runtime.

    Codex stable 0.153.4 does not publish this contract for Bash.  Callers on
    that surface must use _codex_bash_outcome(), which intentionally remains
    UNKNOWN even when a synthetic payload happens to contain these fields.
    """
    if not isinstance(response, dict):
        return "UNKNOWN"
    if any(response.get(key) is True or response.get(key) not in (None, False, "") for key in ("isError", "failed", "error")):
        return "FAILED"
    for key in ("exit_code", "exitCode", "returncode", "return_code"):
        value = response.get(key)
        if type(value) is int:
            return "PASSED" if value == 0 else "FAILED"
    nested = response.get("result")
    return _execution_outcome(nested) if isinstance(nested, dict) else "UNKNOWN"


def _codex_bash_outcome(response: object) -> str:
    """Current Codex stable has no version-pinned Bash terminal-status fact."""
    del response
    return "UNKNOWN"


def _context_cli_tokens(arguments: str) -> list[str]:
    # Keep quoted Windows paths intact for --root="a path" as well as
    # --root "a path". shlex's non-POSIX mode splits the former at spaces;
    # POSIX mode instead consumes Windows path backslashes. Preserve bytes.
    words = list(re.finditer(r'''(?:[^\s'"]+|'[^']*'|"[^"]*")+''', arguments))
    end = 0
    for word in words:
        if arguments[end:word.start()].strip():
            raise ValueError("unsupported CLI quoting")
        end = word.end()
    if arguments[end:].strip():
        raise ValueError("unsupported CLI quoting")
    return [word.group() for word in words]


def _unquoted_cli_value(value: str) -> str:
    # Tokens keep `--name="a b"` verbatim so quoted Windows paths survive
    # tokenizing. Remove exactly one matched surrounding pair, so the equals
    # and separate forms agree; an unbalanced quote stays visible to the
    # caller's validation instead of being silently trimmed.
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _direct_context_root(payload: dict[str, Any]) -> Path | None:
    """Read one literal global root on a recognized standalone CLI route.

    Do not evaluate shell variables or use root-looking text in an operand.
    Root is navigation among existing associations, never actor authority.
    """
    command = _bash_command(payload)
    if command is None:
        return None
    arguments = _context_arguments(command)
    if arguments is None:
        return None
    if not _single_runner_segment(payload, command):
        return None
    tokens = _context_cli_tokens(arguments)
    if any(token.strip("\"'") in {"-h", "--help"} for token in tokens):
        return None
    roots: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        name, equals, value = token.partition("=")
        name = name.strip("\"'")
        if name in {"--root", "--task-id", "--session-id"}:
            if not equals:
                index += 1
                if index >= len(tokens) or tokens[index].startswith("--"):
                    raise ValueError("REPOSITORY_ASSOCIATION_INVALID_CLI_ROOT")
                value = tokens[index]
            if name == "--root":
                roots.append(value)
            index += 1
            continue
        if token.strip("\"'") == "--pretty":
            index += 1
            continue
        break
    if not roots:
        return None
    if len(roots) != 1 or _context_call(payload)[0] is None:
        raise ValueError("REPOSITORY_ASSOCIATION_INVALID_CLI_ROOT")
    raw = roots[0]
    # A single literal shell word only. Conservatively reject expansion syntax
    # even in single quotes so Hook and native CLI cannot disagree by dialect.
    value = raw[1:-1] if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'" else raw
    if (not value or any(char in value for char in "\"'$`%!~*?[]\r\n")
            or any("\u2018" <= char <= "\u201f" for char in value)):
        raise ValueError("REPOSITORY_ASSOCIATION_INVALID_CLI_ROOT")
    if os.name == "nt" and ntpath.splitdrive(value)[0] and not Path(value).is_absolute():
        raise ValueError("REPOSITORY_ASSOCIATION_INVALID_CLI_ROOT")
    return Path(value)


# A stdin-only producer: one literal string, optionally behind echo /
# Write-Output (PowerShell) or echo / printf (Bash, where a bare word would run
# a program). No expansion, call, redirection or second runner invocation.
_STDIN_LITERAL = re.compile(r"""(?is)(?:(echo|write-output|printf)\s+)?('(?:[^']|'')*'|"[^"$`]*")""")
# Operations whose identity the Hook injects; a compound form that hides one
# is refused by name instead of reaching the CLI without the identity.
IDENTITY_INJECTED_OPERATIONS = frozenset({"task-evidence-register", "task-observe", "task-verify", "work-prompts-update", *RECOVERY_CONTROLLER_OPERATIONS})
_OWNER_CLOSE_FLAGS = {"task-judge": "--close", "task-close": "--usage"}
_HIDDEN_IDENTITY_OPERATION = re.compile(
    r"(?i)(?<![\w.-])thaliris[\w.-]*['\"\u2018-\u201f]*[ \t]+(?:[^|;&\r\n]*?[ \t])?"
    r"['\"\u2018-\u201f]*(" + "|".join(sorted(IDENTITY_INJECTED_OPERATIONS | {"task-start", *_OWNER_CLOSE_FLAGS})) + r")(?![\w-])")
STANDALONE_RUNNER_FORM = ("one standalone runner command, optionally fed by a single literal on stdin: "
                          "'<json>' | & '<thaliris-run.cmd>' <operation> ... --input -")


def _stdin_literal_producer(segment: str, dialect: str) -> bool:
    match = _STDIN_LITERAL.fullmatch(segment.strip())
    if match is None:
        return False
    verb = (match.group(1) or "").casefold()
    if dialect == "bash":
        return verb in {"echo", "printf"}
    return verb in {"", "echo", "write-output"}


def _piped_runner_command(payload: dict[str, Any], command: str) -> str | None:
    """Return the runner invocation of ``<literal> | <runner call>``, else None.

    Only a pipeline whose earlier segment produces stdin data alone and whose
    final segment is exactly one direct runner invocation is accepted. Any
    other separator, redirection, expansion or a second invocation leaves the
    command unrecognized; ambiguous commands never receive injected identity.
    """
    dialect = _maintenance_shell_dialect(payload)
    separators: list[str] = []
    segments = _split_command_separators(command.strip(), separators, shell_dialect=dialect)
    if segments is None:
        return None
    if separators == ["|"] and len(segments) == 2:
        producer, consumer = segments
    elif dialect == "powershell" and separators == ["|", "&"] and len(segments) == 3 and segments[1] == "":
        # PowerShell's call operator directly after the pipe: `... | & 'runner' ...`.
        producer, consumer = segments[0], "& " + segments[2]
    else:
        return None
    if not consumer or not _stdin_literal_producer(producer, dialect):
        return None
    operation = _context_call({**payload, "tool_input": {**payload.get("tool_input", {}), "command": consumer}},
                              _piped=False)[0]
    if operation is None or operation in {"codex-install", "codex-uninstall", "controller-instructions"}:
        return None
    return consumer


def _effective_runner_command(payload: dict[str, Any], command: str) -> str:
    """The runner invocation a command denotes (the command itself, or a supported pipeline's tail)."""
    if "|" not in command:
        return command
    return _piped_runner_command(payload, command) or command


def _owner_close(operation: str | None, tokens: list[str]) -> bool:
    flag = _OWNER_CLOSE_FLAGS.get(operation)
    # A supplied hidden identity must also pass the Hook actor check. Match
    # whole option names, including quoted fragments and --usage=roles.
    return flag is not None and any(
        token.partition("=")[0].replace('"', "").replace("'", "") in {flag, "--controller-session-id-hash"}
        for token in tokens)


def _hidden_identity_operation(segment: str) -> str | None:
    match = _HIDDEN_IDENTITY_OPERATION.search(segment)
    if not match:
        return None
    operation = match.group(1).lower()
    if operation in _OWNER_CLOSE_FLAGS:
        try:
            tokens = _context_cli_tokens(segment)
        except ValueError:
            tokens = segment.split()  # Deny-only fallback for ambiguous syntax.
        if not _owner_close(operation, tokens):
            return None
    return operation


def _compound_identity_operation(payload: dict[str, Any]) -> str | None:
    """Name an identity-injected operation hidden in an unsupported compound command."""
    material = _command_material(payload)
    if material is None or _context_operation(payload) is not None:
        return None
    command = material if isinstance(material, str) else " ".join(material)
    # A direct evidence help request has no producer. Do not reinterpret it
    # as a hidden write just because the operation classifier omits help.
    if isinstance(material, str) and command.rstrip().endswith(("-h", "--help")):
        tool = payload.get("tool_name") or payload.get("tool")
        if isinstance(tool, str) and _tool_basename(tool) in _OBSERVED_EXECUTION_TOOL_NAMES:
            index, _ = _context_invocation(payload, evidence_help_only=True)
            if index is not None:
                return None
    dialect = _maintenance_shell_dialect(payload)
    segments = _split_command_separators(command, shell_dialect=dialect) if isinstance(material, str) else None
    for segment in segments or _COMMAND_SEPARATOR.split(command):
        operation, _ = _context_call({"tool_input": {"command": segment, "shell": dialect}}, _piped=False)
        if operation in IDENTITY_INJECTED_OPERATIONS:
            return operation
        if segments is not None:
            words = _write_scan_words(segment)
            if words and write_detection.read_command_may_write(
                    _unquoted_cli_value(words[0]), list(map(_unquoted_cli_value, words[1:]))) is False:
                continue
        hidden = _hidden_identity_operation(segment)
        if hidden:
            return hidden
    if segments is not None:
        return None
    # Redirection or expansion makes segments unparseable: a deny-only scan
    # still names a visible runner call so it is refused, never injected.
    return _hidden_identity_operation(command)


def _single_runner_segment(payload: dict[str, Any], command: str) -> bool:
    # A shell-tool template commonly ends in a newline. It terminates the
    # same standalone call; only separators between actual command bytes
    # make this a compound route. Keep non-whitespace suffixes visible.
    separator_check = command.lstrip()
    if separator_check.startswith("&") and len(separator_check) > 1 and separator_check[1].isspace():
        separator_check = separator_check[1:].lstrip()
    dialect = _maintenance_shell_dialect(payload)
    segments = _split_command_separators(separator_check, shell_dialect=dialect)
    if segments is not None and len(segments) > 1:
        # Validate the original first: trimming an escaped newline could
        # conceal unsupported syntax. Only empty terminal lines may vanish.
        segments = _split_command_separators(separator_check.rstrip(), shell_dialect=dialect)
    return segments is not None and len(segments) == 1


def _context_invocation(payload: dict[str, Any], *, validate_selected_maintenance: bool = True,
                        _piped: bool = True, evidence_help_only: bool = False) -> tuple[int | None, list[str]]:
    """Return the operation index and original tokens from one checked invocation."""
    command = _bash_command(payload)
    if command is None:
        return None, []
    if _piped and not evidence_help_only:
        command = _effective_runner_command(payload, command)
    if not _single_runner_segment(payload, command):
        return None, []
    arguments = _context_arguments(command, validate_selected_maintenance=validate_selected_maintenance)
    if arguments is None:
        return None, []
    try:
        tokens = _context_cli_tokens(arguments)
    except ValueError:
        return None, []
    # argparse handles help before required-argument validation and exits
    # without invoking the selected command. Keep help probes out of the
    # Controller operation classifier so `task-abandon --help` is never
    # treated as a state mutation.
    if not evidence_help_only and any(token.strip("\"'") in {"-h", "--help"} for token in tokens):
        return None, []
    index = 0
    while index < len(tokens):
        token = tokens[index].strip("\"'")
        if token == "--pretty":
            index += 1
            continue
        if token.partition("=")[0] in {"--root", "--task-id", "--session-id"}:
            index += 1 if "=" in token else 2
            continue
        if token not in _CONTEXT_OPERATIONS:
            return None, []
        if evidence_help_only and not (
            tokens[index] in _CHILD_LEDGER_APPENDS and tokens[index + 1:] in (["-h"], ["--help"])
        ):
            return None, []
        return index, tokens
    return None, []


def _context_call(payload: dict[str, Any], *, validate_selected_maintenance: bool = True,
                  _piped: bool = True) -> tuple[str | None, list[str]]:
    """Recognize a direct context call and its explicit bounded retrieval targets."""
    index, tokens = _context_invocation(payload, validate_selected_maintenance=validate_selected_maintenance,
                                        _piped=_piped)
    if index is None:
        return None, []
    token = tokens[index].strip("\"'")
    limit = 8 if token == "document-get" else 1 if token in {"task-get", "artifact-get", "catalog"} else 0
    if not limit:
        return token, []
    operands = [value.strip("\"'")[:256] for value in tokens[index + 1:] if value and not value.startswith("--")]
    return token, operands[:limit]


def _context_help_status(payload: dict[str, Any]) -> tuple[bool, bool]:
    """Return whether direct Thaliris help was requested and its syntax is unsafe."""
    command = _bash_command(payload)
    # CLI tokens preserve the original bytes of both -h and --help.
    if command is None or "-h" not in command:
        return False, False
    arguments = _context_arguments(command)
    if arguments is None:
        return False, False
    try:
        tokens = _context_cli_tokens(arguments)
    except ValueError:
        return False, False
    requested = any(token.strip("\"'") in {"-h", "--help"} for token in tokens)
    if not requested:
        return False, False
    return True, not _single_runner_segment(payload, command)


def _context_help_requested(payload: dict[str, Any]) -> bool:
    """Return whether safe direct Thaliris help was requested."""
    requested, unsafe = _context_help_status(payload)
    return requested and not unsafe


def _identity_note_listing(payload: dict[str, Any]) -> bool:
    """Recognize only the Controller’s standalone read before task admission."""
    index, tokens = _context_invocation(payload, _piped=False)
    if index is None or _unquoted_cli_value(tokens[index]) != "identity-note":
        return False
    args = [_unquoted_cli_value(token) for token in tokens[index + 1:]]
    if "--role" in args:
        i = args.index("--role")
        if args[i:i + 2] != ["--role", "controller"]:
            return False
        args[i:i + 2] = ["--role=controller"]
    return sorted(args) in (["--list", "--role=controller"], ["--include-retracted", "--list", "--role=controller"])


def _split_command_separators(command: str, separators: list[str] | None = None, *,
                              shell_dialect: str, write_scan: bool = False) -> list[str] | None:
    lexicon = _hook_lexicon.get()
    if lexicon is None:
        return _scan_separators(command, separators, shell_dialect, write_scan)
    splits = lexicon.splits
    key = (command, shell_dialect, write_scan)
    if key not in splits:
        matched: list[str] = []
        parts = _scan_separators(command, matched, shell_dialect, write_scan)
        splits[key] = (parts, matched)
    parts, matched = splits[key]
    if separators is not None:
        separators.extend(matched)
    return None if parts is None else parts.copy()


def _scan_separators(command: str, separators: list[str] | None,
                     shell_dialect: str, write_scan: bool) -> list[str] | None:
    """Split shell separators outside simple quotes; reject ambiguous syntax.

    ``separators``, when supplied, receives each matched separator in order.

    The direct-command recognizer only needs ordinary single- and
    double-quoted argument values. Separators inside those values are data.
    PowerShell expressions, redirections, shell expansion, and quote-escape
    forms that differ across Bash and PowerShell are rejected so they cannot
    hide shell side effects.
    """
    # PowerShell treats both ASCII and smart quotes as delimiters. Its
    # strict path refuses smart quotes. Bash keeps the same bytes as data.
    if shell_dialect == "powershell" and re.search(r"[\u2018-\u201f]", command):
        return None
    segments: list[str] = []
    quote: str | None = None
    start = 0
    index = 0
    while index < len(command):
        char = command[index]
        next_char = command[index + 1] if index + 1 < len(command) else ""
        if quote is None:
            if char in {"'", '"'}:
                quote = char
                index += 1
                continue
            if char == "`" or (char == "$" and next_char == "("):
                return None
            if write_scan and char == ">" and (stream := _STREAM_REDIRECT.match(command, index)):
                index = stream.end()
                continue
            if char == "<" or char == ">" and not write_scan:
                # Redirection runs before argparse, so even a help request
                # must not bypass managed-state admission when it contains
                # an unquoted shell redirection operator.
                return None
            if char in {"(", ")"} or (char == "@" and next_char in {"(", "{"}) or write_scan and char in "{}":
                # PowerShell can evaluate @(...)/@{...}, and parenthesized
                # expressions can execute before native argument dispatch.
                return None
            if char == "\\" and next_char in {"'", '"', "&", "|", ";", "<", ">", "\r", "\n"}:
                return None
            separator = _COMMAND_SEPARATOR.match(command, index)
            if separator is not None:
                segments.append(command[start:index].strip())
                if separators is not None:
                    separators.append(separator.group(0))
                index = separator.end()
                start = index
                continue
        elif quote == '"':
            if char == "`" or (char == "$" and next_char == "("):
                return None
            if char == "\\" and next_char == '"':
                return None
            if char == '"':
                quote = None
        elif char == "'":
            # Doubled single quotes are data in PowerShell and adjacent
            # quoted literals in Bash; either way the semicolon stays quoted.
            if next_char == "'":
                index += 2
                continue
            quote = None
        index += 1
    if quote is not None:
        return None
    segments.append(command[start:].strip())
    return segments


def _context_operation(payload: dict[str, Any]) -> str | None:
    return _context_call(payload)[0]


def _execution_wait_retrieval(payload: dict[str, Any]) -> bool:
    """The packaged waiting guide reads no task and launches no execution."""
    if "execution-wait" not in (_bash_command(payload) or ""):
        return False
    operation, tokens = _context_invocation(payload, _piped=False)
    if operation is None or tokens[operation] != "execution-wait":
        return False
    # A selector value may contain the operation's name. The actual operation
    # is at the end only for guide retrieval, optionally with --tool-source.
    index = 0
    while index < len(tokens):
        option, equals, _ = tokens[index].partition("=")
        if option == "--pretty":
            index += 1
        elif option in {"--root", "--task-id", "--session-id"}:
            index += 1 if equals else 2
        else:
            break
    return tokens[index:] in (["execution-wait"], ["execution-wait", "--tool-source"])


def _compound_host_maintenance_attempt(payload: dict[str, Any], *, shell_dialect: str | None = None) -> bool:
    """Identify a direct Host maintenance command embedded in shell syntax.

    Host install and uninstall require one checked standalone invocation. An
    otherwise ordinary command containing that invocation must not bypass the
    direct-command parser merely because the shell combines it with other work.
    """
    command = _bash_command(payload)
    if command is None:
        return False
    separator_check = command.lstrip()
    if separator_check.startswith("&") and len(separator_check) > 1 and separator_check[1].isspace():
        separator_check = separator_check[1:].lstrip()
    if shell_dialect is None:
        shell_dialect = _maintenance_shell_dialect(payload)
    segments = _split_command_separators(separator_check, shell_dialect=shell_dialect)
    if segments is not None and len(segments) < 2:
        return False
    # The strict parser establishes standalone eligibility. All other syntax
    # takes one deny-only lexical path, including comments between separators.
    segments = _unsupported_shell_command_prefixes(separator_check, shell_dialect=shell_dialect)
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return False
    for segment in segments:
        if not segment:
            continue
        candidate = dict(payload)
        candidate_input = dict(tool_input)
        candidate_input.pop("cmd", None)
        candidate_input["command"] = segment
        candidate["tool_input"] = candidate_input
        if _context_operation(candidate) in {"codex-install", "codex-uninstall", _CATALOG_REFRESH_OPERATION}:
            return True
    return False


def _release_maintenance_attempt(payload: dict[str, Any]) -> bool:
    """Deny-only classification of public release entrypoints in shell calls.

    This classifier grants nothing. Only the separate strict scope parser and
    current Hook observation can issue an operation capability.
    The shell lexer also finds calls in compounds and executable substitutions;
    quoted strings/comments cannot manufacture a call.
    """
    command = _bash_command(payload)
    if command is None:
        return False
    for segment in _unsupported_shell_command_prefixes(command, shell_dialect=_maintenance_shell_dialect(payload)):
        try:
            tokens = [part.strip("\"'") for part in shlex.split(segment, posix=False)]
        except ValueError:
            continue
        if tokens[:1] == ["&"]:
            tokens = tokens[1:]
        if not tokens:
            continue
        executable = tokens[0].replace("\\", "/").rsplit("/", 1)[-1].casefold()
        arguments = tokens[1:]
        if executable in {"thaliris-release", "thaliris-release.exe", "thaliris-release.cmd"}:
            release_args = arguments
        elif re.fullmatch(r"(?:pythonw?(?:3(?:\.\d+)?)?|pyw?)(?:\.exe)?", executable):
            entrypoint = _python_release_entrypoint(
                arguments, launcher=executable in {"py", "py.exe", "pyw", "pyw.exe"})
            if entrypoint is None:
                continue
            release_args = entrypoint
        elif executable == "thaliris-bootstrap.py":
            release_args = arguments
        else:
            continue
        # argparse help exits before any action. Other executable segments are
        # inspected independently, so a help probe cannot hide a second call.
        if any(part in {"-h", "--help"} for part in release_args):
            continue
        index = 0
        scalar = {"--manifest", "--manifest-sha256", "--artifacts", "--cache", "--home", "--project",
                  "--human-instruction", "--resume"}
        while index < len(release_args):
            token = release_args[index]
            if token in scalar:
                index += 2
                continue
            if token in {"install", "update", "repair", "uninstall"}:
                return True
            index += 1
    return False


def _release_maintenance_output(root: Path, payload: dict[str, Any], hook_abi: str | None) -> str:
    """One narrow native operation observation; actor assurance remains UNKNOWN."""
    from . import maintenance_capability as capability, release_manager
    try:
        capability.restrictions(payload)
        command = _bash_command(payload)
        parsed_command = command.strip() if command is not None else None
        dialect = _maintenance_shell_dialect(payload)
        if parsed_command and parsed_command.startswith("& ") and dialect == "powershell":
            parsed_command = parsed_command[2:].lstrip()
        segments = _split_command_separators(parsed_command, shell_dialect=dialect) if parsed_command is not None else None
        if segments is None or len(segments) != 1 or any(c in command for c in ("$", "`", "#", "\n", "\r")):
            raise ValueError("maintenance requires one exact standalone invocation")
        tokens = [part[1:-1] if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'" else part
                  for part in shlex.split(command, posix=False)]
        if tokens[:1] == ["&"] and dialect == "powershell":
            tokens = tokens[1:]
        if not tokens or not Path(tokens[0]).is_absolute():
            raise ValueError("select the absolute verified updater executable")
        home = _host_home_path().absolute()
        updater = capability.updater_identity(home)
        if os.path.normcase(tokens[0]) == os.path.normcase(updater["console"]):
            arguments = tokens[1:]
        elif (os.path.normcase(tokens[0]) == os.path.normcase(updater["python"]) and
                tokens[1:5] == ["-I", "-B", "-m", "thaliris_codex.release_manager"]):
            arguments = tokens[5:]
        else:
            raise ValueError("unapproved release entrypoint or interpreter options")
        # No argument abbreviation, duplicates, injected evidence or implicit cwd.
        options = [part.split("=", 1)[0] for part in arguments if part.startswith("--")]
        if (len(options) != len(set(options)) or
                any(part in options for part in ("--maintenance-capability", "--maintenance-session-hash", "--standalone-maintenance")) or
                not {"--home", "--cache", "--project", "--current-user-intent"}.issubset(options)):
            raise ValueError("maintenance scope must be explicit and unambiguous")
        try:
            parser = release_manager.argument_parser()
            def reject_arguments(_message):
                raise ValueError("unsupported release maintenance arguments")
            parser.error = reject_arguments
            args = parser.parse_args(arguments)
        except SystemExit as exc:
            raise ValueError("unsupported release maintenance arguments") from exc
        if args.home.absolute() != home:
            raise ValueError("maintenance home differs from current Hook home")
        for value in (args.home, args.cache, args.project, args.artifacts, args.resume):
            if value is not None and not value.is_absolute():
                raise ValueError("maintenance paths must be absolute")
        if args.manifest and not args.manifest.startswith("https://") and not Path(args.manifest).is_absolute():
            raise ValueError("maintenance manifest path must be absolute")
        request = capability.scope(args)
        token = capability.issue(home, payload, request, updater, hook_abi,
                                 root=root, task_id=core.selected_task(root))
        return _updated_command_output(payload, "--maintenance-capability " + token +
            " --maintenance-session-hash " + token.split(".")[1])
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError):
        return _permission_deny("THALIRIS_RELEASE_MAINTENANCE_CAPABILITY_REQUIRED: current user intent, exact session/scope and verified updater evidence are required.")


def _python_release_entrypoint(arguments: list[str], *, launcher: bool) -> list[str] | None:
    """Return arguments after a recognized release module or bootstrap script.

    Python permits grouped short flags, attached values for ``-W``/``-X``, and
    arguments to several switches. Walk those forms before deciding which
    token is the script/module so a switch value is never mistaken for code.
    The scanner is deny-only: unknown interpreter syntax is left unclassified.
    """
    no_value = frozenset("bBdEiIOqRsSuvxP")
    with_value = frozenset({"c", "m", "W", "X"})
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token == "--":
            # The interpreter's option terminator is followed by a script
            # filename, never by an option such as ``-m``.
            if index + 1 >= len(arguments):
                return None
            script = arguments[index + 1].replace("\\", "/").rsplit("/", 1)[-1].casefold()
            return arguments[index + 2:] if script == "thaliris-bootstrap.py" else None
        if launcher and (re.fullmatch(r"-3(?:\.\d+)?(?:-(?:32|64))?", token)
                         or token.startswith("-V:") and len(token) > 3):
            index += 1
            continue
        if token == "--check-hash-based-pycs":
            if index + 1 >= len(arguments):
                return None
            index += 2
            continue
        if token in {"--help", "--version", "-h", "-V"}:
            return None
        if not token.startswith("-") or token == "-":
            script = token.replace("\\", "/").rsplit("/", 1)[-1].casefold()
            return arguments[index + 1:] if script == "thaliris-bootstrap.py" else None
        if token.startswith("--"):
            # This covers the attached-value spelling without treating the
            # value as an executable path. Unknown long options stay unknown.
            if token.startswith("--check-hash-based-pycs="):
                index += 1
                continue
            return None

        flags = token[1:]
        if not flags:
            return None
        position = 0
        while position < len(flags):
            flag = flags[position]
            if flag in {"h", "V"}:
                return None
            if flag in no_value:
                position += 1
                continue
            if flag in with_value:
                attached = flags[position + 1:]
                if flag == "m":
                    if attached:
                        return arguments[index + 1:] if attached == "thaliris_codex.release_manager" else None
                    if index + 1 >= len(arguments):
                        return None
                    return arguments[index + 2:] if arguments[index + 1] == "thaliris_codex.release_manager" else None
                # -c executes code; -W/-X consume one value. Attached and
                # separate values remain opaque even when they contain text
                # that resembles a module or maintenance action.
                if flag == "c":
                    return None
                if attached:
                    position = len(flags)
                else:
                    if index + 1 >= len(arguments):
                        return None
                    index += 1
                    position = len(flags)
                break
            # Some Python options take one argument, and py launcher options
            # beyond the documented version selectors cannot safely be
            # guessed here.
            return None
        index += 1
    return None


def _maintenance_shell_dialect(payload: dict[str, Any]) -> str:
    """Resolve known explicit executor shells before using the host default."""
    tool_input = payload.get("tool_input")
    shell = tool_input.get("shell") if isinstance(tool_input, dict) else None
    if isinstance(shell, str) and shell.strip():
        stripped = shell.strip()
        quote = stripped[:1]
        if quote in {'"', "'"}:
            end = stripped.find(quote, 1)
            executable = stripped[1:end] if end > 0 else ""
        else:
            executable = stripped.split(maxsplit=1)[0]
            # Some executor schemas carry an unquoted binary path directly,
            # even when that path contains spaces. Match a known executable
            # suffix before falling back to ordinary command-line tokenizing.
            if "/" in stripped or "\\" in stripped:
                for name, dialect in (
                    ("bash.exe", "bash"), ("bash", "bash"), ("sh.exe", "bash"), ("sh", "bash"),
                    ("powershell.exe", "powershell"), ("powershell", "powershell"),
                    ("pwsh.exe", "powershell"), ("pwsh", "powershell"),
                ):
                    if re.match(rf"^.+[\\/]{re.escape(name)}(?=\s|$)", stripped, re.IGNORECASE):
                        return dialect
        basename = executable.replace("\\", "/").rsplit("/", 1)[-1].casefold()
        if basename in {"bash", "bash.exe", "sh", "sh.exe"}:
            return "bash"
        if basename in {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}:
            return "powershell"
    return "powershell" if os.name == "nt" else "bash"


def _unsupported_shell_command_prefixes(command: str, *, shell_dialect: str) -> list[str]:
    lexicon = _hook_lexicon.get()
    if lexicon is None:
        return _scan_command_prefixes(command, shell_dialect)
    key = (command, shell_dialect)
    if key not in lexicon.prefixes:
        lexicon.prefixes[key] = _scan_command_prefixes(command, shell_dialect)
    return lexicon.prefixes[key].copy()


def _scan_command_prefixes(command: str, shell_dialect: str) -> list[str]:
    """Extract visible calls using the active shell's quote and escape rules.

    This deny-only scan does not authorize shell syntax or resolve dynamic command
    names. Expressions are inspected as executable bodies; their values remain
    opaque outer arguments. Redirection targets use the same word reader, so
    expansion executes there too. PowerShell backticks and Bash backslash escapes
    are interpreted only by their respective shell dialects.
    """
    candidates: list[str] = []

    def render_word(value: str) -> str:
        # Literal metacharacters cannot become syntax when the existing direct
        # classifier reads a reconstructed candidate. Their exact data value is
        # irrelevant to recognizing the executable and maintenance operation.
        value = re.sub(r"[\"'`\r\n]", "_", value).replace("$(", "_expression_")
        return '"' + value + '"'

    def word(index: int) -> tuple[str, int]:
        value: list[str] = []
        quote: str | None = None
        while index < len(command):
            char = command[index]
            following = command[index + 1:index + 2]
            if shell_dialect == "powershell" and quote != "'" and char == "`" and following:
                value.append(following)
                index += 2
                continue
            if shell_dialect == "bash" and quote != "'" and char == "\\" and following:
                if quote is None or following in {'$', '`', '"', "\\", "\n"}:
                    if following != "\n":
                        value.append(following)
                    index += 2
                    continue
            if quote is not None:
                if char == quote:
                    if quote == "'" and following == "'":
                        value.append("'")
                        index += 2
                        continue
                    quote = None
                    index += 1
                    continue
            elif char in {"'", '"'}:
                quote = char
                index += 1
                continue
            elif char.isspace() or char in ";|&<>)":
                break
            if quote != "'" and (command[index:index + 2] in {"$(", "@("} or char == "(" and quote is None):
                offset = 2 if char in "$@" else 1
                index = statements(index + offset, closing=")")
                value.append("_expression_")
                continue
            value.append(char)
            index += 1
        return render_word("".join(value)), index

    def statements(index: int, *, closing: str | None = None) -> int:
        words: list[str] = []

        def finish() -> None:
            if words:
                candidates.append(" ".join(words))
                words.clear()

        while index < len(command):
            char = command[index]
            if char == closing:
                finish()
                return index + 1
            if char.isspace() and char not in "\r\n":
                index += 1
                continue
            # Comments cannot manufacture a maintenance call from literal text.
            if char == "#":
                newline = command.find("\n", index)
                index = len(command) if newline < 0 else newline
                continue
            if command[index:index + 2] == "<#":
                end = command.find("#>", index + 2)
                index = len(command) if end < 0 else end + 2
                continue
            redirect = re.match(r"(?:[0-9]+|\*)?(?:>>?|<<?)", command[index:])
            if redirect is not None:
                index += redirect.end()
                while index < len(command) and command[index].isspace():
                    index += 1
                stream = re.match(r"&(?:[0-9]+|-)", command[index:])
                if stream is not None:
                    index += stream.end()
                else:
                    _target, index = word(index)
                continue
            separator = _COMMAND_SEPARATOR.match(command, index)
            if separator is not None:
                if char == "&" and not words and command[index + 1:index + 2].isspace():
                    words.append("&")
                else:
                    finish()
                index = separator.end()
                continue
            token, end = word(index)
            if end == index:
                # An unmatched closing delimiter is unsupported syntax, not a
                # reason to rescan quoted data as an executable command.
                index += 1
                continue
            words.append(token)
            index = end
        finish()
        return index

    statements(0)
    return candidates


def _exact_standalone_controller_instructions_request(payload: dict[str, Any]) -> bool:
    """Recognize only the side-effect-free Controller-instructions CLI call."""
    tool = payload.get("tool_name") or payload.get("tool")
    if not isinstance(tool, str) or _tool_basename(tool) not in _CONTROLLER_EXECUTION_TOOL_NAMES:
        return False
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict) or ("command" in tool_input and "cmd" in tool_input):
        return False
    command = _bash_command(payload)
    if command is None or _context_operation(payload) != "controller-instructions":
        return False
    arguments = _context_arguments(command)
    if arguments is None:
        return False
    try:
        tokens = [token.strip("\"'") for token in _context_cli_tokens(arguments)]
    except ValueError:
        return False
    index = 0
    seen_pretty = False
    seen_root = False
    while index < len(tokens):
        token = tokens[index]
        if token == "--pretty" and not seen_pretty:
            seen_pretty = True
            index += 1
        elif token.partition("=")[0] == "--root" and not seen_root:
            if "=" in token:
                root_value = token.partition("=")[2].strip("\"'")
                index += 1
            elif index + 1 < len(tokens):
                root_value = tokens[index + 1]
                index += 2
            else:
                return False
            if not root_value or root_value.startswith("--"):
                return False
            seen_root = True
        elif token == "controller-instructions":
            from . import controller_instructions
            tail = tokens[index + 1:]
            if tail and tail[0] == "--resident" and len(tail) > 1:
                options = tail[1:]
                if len(options) % 2:
                    return False
                pairs = dict(zip(options[::2], options[1::2]))
                return (len(pairs) * 2 == len(options)
                        and "--offset" in pairs
                        and pairs.keys() <= {"--offset", "--limit", "--expected-sha256"}
                        and re.fullmatch(r"[0-9]+", pairs["--offset"]) is not None
                        and ("--limit" not in pairs
                             or (re.fullmatch(r"[0-9]+", pairs["--limit"]) is not None
                                 and 1 <= int(pairs["--limit"]) <= 16384))
                        and ("--expected-sha256" not in pairs or re.fullmatch(r"[0-9a-f]{64}", pairs["--expected-sha256"]) is not None))
            return (not tail
                    or tail == ["--resident"]
                    or (len(tail) == 2 and tail[0] == "--section"
                        and tail[1] in controller_instructions.SECTIONS))
        else:
            return False
    return False


def _direct_context_option(payload: dict[str, Any], names: set[str], *, digest_only: bool = True,
                            validate_selected_maintenance: bool = True) -> str | None:
    """Read a scalar option from the already recognized direct CLI invocation."""
    values = _direct_context_option_values(payload, names, validate_selected_maintenance=validate_selected_maintenance)
    return values[0] if len(values) == 1 and values[0] and (not digest_only or re.fullmatch(r"[0-9a-f]{64}", values[0])) else None


def _direct_context_option_values(payload: dict[str, Any], names: set[str], *,
                                  validate_selected_maintenance: bool = True) -> list[str]:
    _, tokens = _context_invocation(payload, validate_selected_maintenance=validate_selected_maintenance)
    values: list[str] = []
    for index, token in enumerate(tokens):
        # Dequote before splitting: `--name="a b"` carries the value's own
        # quotes, and stripping only the token's outer quote kept the opening
        # one in the selected value.
        option, equals, raw = _unquoted_cli_value(token).partition("=")
        if option not in names:
            continue
        if equals:
            values.append(_unquoted_cli_value(raw))
        else:
            values.append(_unquoted_cli_value(tokens[index + 1]) if index + 1 < len(tokens) else "")
    return values


def _compound_invalid_state_mutation(payload: dict[str, Any]) -> bool:
    """Find disallowed direct mutations in a separator-delimited command.

    This is a deny-only check for visible managed mutations. It does not authorize a
    compound command or interpret a shell wrapper as a Thaliris invocation.
    """
    command = _bash_command(payload)
    if command is None:
        return False
    dialect = _maintenance_shell_dialect(payload)
    segments = _split_command_separators(command, shell_dialect=dialect)
    if segments is None:
        # If the shell syntax is ambiguous, keep the former raw scan as a
        # conservative deny-only fallback. It never authorizes a command.
        if _COMMAND_SEPARATOR.search(command) is None:
            return False
        segments = _COMMAND_SEPARATOR.split(command)
    if len(segments) <= 1:
        return False
    for segment in segments:
        operation, _ = _context_call({"tool_input": {"command": segment, "shell": dialect}})
        if operation in _CHILD_CONTEXT_MUTATIONS:
            return True
    return False


def _visible_durable_paths(payload: dict[str, Any]) -> list[str]:
    """Best-effort observation of obvious durable paths, not a security boundary."""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict) or _obvious_write_attempt(payload):
        return []
    materials: list[str] = []
    command = _bash_command(payload)
    if isinstance(command, str):
        materials.append(command)
    serialized = json.dumps(tool_input, ensure_ascii=False, sort_keys=True)
    if serialized not in materials:
        materials.append(serialized)
    targets: list[str] = []
    for material in materials:
        for match in _DURABLE_PATH_TARGET.finditer(material):
            target = match.group(1).replace("\\", "/").rstrip(".,:)]}")[:256]
            if target not in targets:
                targets.append(target)
            if len(targets) == 8:
                return targets
    return targets


def _native_patch_targets(payload: dict[str, Any], root: Path) -> list[str] | None:
    """Recognize an unambiguous native patch; keep unknown forms on the old guard."""
    tool = payload.get("tool_name") or payload.get("tool")
    arguments = payload.get("tool_input")
    if not isinstance(tool, str) or _tool_basename(tool) != "apply_patch" or not isinstance(arguments, dict):
        return None
    patches = [arguments[key] for key in ("patch", "input") if key in arguments]
    if len(patches) != 1 or not isinstance(patches[0], str):
        return None
    lines = patches[0].strip().split("\n")
    lines = [line.removesuffix("\r") for line in lines]
    if len(lines) < 3 or lines[0].strip() != "*** Begin Patch" or lines[-1].strip() != "*** End Patch":
        return None
    if set(arguments) - {"patch", "input"}:
        return ["unsafe native patch target"]
    targets = []
    operation = None
    for line in lines[1:-1]:
        header = re.fullmatch(r"\*\*\* (Add File|Delete File|Update File|Move to): (.+)", line.lstrip())
        if header is not None:
            kind, name = header.groups()
            if kind == "Move to" and operation != "Update File":
                return ["unsafe native patch target"]
            operation = kind
            targets.append(name)
        elif operation is None or not (line.startswith(("+", "-", " ", "@@")) or line == "*** End of File"):
            return ["unsafe native patch target"]
    if not targets:
        return None
    cwd = payload.get("cwd")
    base = Path(cwd) if isinstance(cwd, str) and Path(cwd).is_absolute() else root
    paths = []
    for name in targets:
        parts = re.split(r"[\\/]", name)
        # Refuse traversal, Windows drive-relative/alternate-stream syntax,
        # trailing-dot/space aliases, and control characters before resolving.
        candidate = Path(name)
        if (any(part == ".." or part.endswith((" ", ".")) and part != "." for part in parts)
                or any(ord(character) < 32 for character in name)
                or ":" in name[len(candidate.drive):]
                or candidate.drive and not candidate.is_absolute()):
            return ["unsafe native patch target"]
        lexical = base / candidate
        try:
            actual = lexical.resolve()
            if not actual.is_relative_to(root.resolve()):
                paths.append("unsafe native patch target")
        except (OSError, ValueError, RuntimeError):
            paths.append("unsafe native patch target")
            continue
        paths.extend((lexical.as_posix(), actual.as_posix()))
    return paths


def _control_state_target(payload: dict[str, Any], root: Path | None = None) -> str | None:
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    cwd = payload.get("cwd")
    patch_root = root if root is not None else Path(cwd).resolve() if isinstance(cwd, str) and cwd else Path.cwd()
    targets = _native_patch_targets(payload, patch_root)
    if targets is not None and "unsafe native patch target" in targets:
        return "unsafe native patch target"
    return _protected_path_in(json.dumps(targets if targets is not None else tool_input, ensure_ascii=False, sort_keys=True))


def _protected_path_in(material: str) -> str | None:
    match = _CONTROL_STATE_TARGET.search(material.replace("\\\\", "/"))
    if match is not None:
        return match.group(0).replace("\\", "/")
    # Host ownership records are control state too. This is an obvious-path
    # guard on a shared OS, not a sandbox or proof of unknown actor identity.
    from . import host_maintenance
    normalized = material.replace("\\\\", "/").replace("\\", "/").casefold()
    recovery_root = f"{core._CONTEXT_DIR}/{recovery.DIRECTORY}"
    protected_recovery_paths = (
        recovery_root,
        f"{recovery_root}/{fulfillment.DIRECTORY}",
        f"{recovery_root}/{recovery.TASK_EVIDENCE_DIRECTORY}",
    )
    for protected in protected_recovery_paths:
        if re.search(re.escape(protected) + r"(?=[/\s\"'|;&<>]|$)", normalized):
            return protected
    from . import maintenance_capability
    capability_directory = maintenance_capability.directory().as_posix().casefold()
    if capability_directory in normalized or ".thaliris/host-maintenance" in normalized:
        return capability_directory
    # Recorded config-capability probe results: reporting evidence a forged
    # entry must not be able to plant.
    from . import config_capability
    probe_cache = config_capability.cache_directory().as_posix().casefold()
    if probe_cache in normalized or ".thaliris/host-capability" in normalized:
        return probe_cache
    home = _host_home_path()
    paths = [home / name for name in (runtime_identity.MANIFEST_NAME,
        host_maintenance.RECEIPT_NAME, "thaliris-host-transition.json", "thaliris-host-maintenance.lock", "AGENTS.md", "hooks.json", "config.toml",
        HOST_HOOK_SCRIPT_NAME, HOST_RUN_SCRIPT_NAME, host_preflight.NAME)]
    for path in paths:
        if path.as_posix().casefold() in normalized:
            return path.as_posix()
    agents = (home / "agents").as_posix().casefold() + "/"
    generations = (home / "thaliris-host-generations").as_posix().casefold() + "/"
    if generations in normalized:
        return generations
    return agents if agents in normalized else None


_WRITE_SCAN_WORD = re.compile(r"""(?:[^\s'"<>]+|'(?:[^']|'')*'|"[^"]*")+|""" + _STREAM_REDIRECT.pattern + r"|>>?")
_CONTENT_DESTINATION_COMMANDS = frozenset({"set-content", "add-content", "clear-content", "out-file",
                                           "export-csv", "export-clixml", "tee-object"})
_CONTENT_DESTINATION_OPTIONS = frozenset({"-path", "-literalpath", "-filepath"})
_CONTENT_VALUE_OPTIONS = frozenset({"-encoding", "-value", "-depth", "-delimiter", "-width"})
_CONTENT_SWITCHES = frozenset({"-force", "-nonewline", "-append", "-noclobber", "-notypeinformation"})


def _write_scan_segments(command: str, *, shell_dialect: str) -> list[str] | None:
    return _split_command_separators(command.strip(), shell_dialect=shell_dialect, write_scan=True)


def _write_scan_words(segment: str) -> list[str]:
    return _WRITE_SCAN_WORD.findall(segment)


def _segment_write_attempt(segment: str, *, broad: bool) -> bool:
    lexicon = _hook_lexicon.get()
    if lexicon is None:
        return _scan_segment_write(segment, broad)
    key = (segment, broad)
    if key not in lexicon.writes:
        lexicon.writes[key] = _scan_segment_write(segment, broad)
    return lexicon.writes[key]


def _scan_segment_write(segment: str, broad: bool) -> bool:
    words = _write_scan_words(segment)
    if not words:
        return False
    if any(word in {">", ">>"} for word in words):
        return True
    executable, *arguments = map(_unquoted_cli_value, words)
    # A Windows executable path and a quoted search expression are lexical
    # words, including when either has a space or punctuation in it.
    known_read = write_detection.read_command_may_write(executable, arguments)
    if known_read is not None:
        return known_read
    return _OBVIOUS_WRITE.search(segment) is not None or broad and write_detection.broad_write(segment)


def _content_destination(words: list[str]) -> str | None:
    """Accept one explicit PowerShell write path when parameter binding is clear."""
    if not words or words[0].casefold() not in _CONTENT_DESTINATION_COMMANDS:
        return None
    path = None
    index = 1
    while index < len(words):
        word = words[index].casefold()
        if word in _CONTENT_SWITCHES:
            index += 1
            continue
        if word in _CONTENT_DESTINATION_OPTIONS | _CONTENT_VALUE_OPTIONS:
            if index + 1 >= len(words) or words[index + 1].startswith("-"):
                return None
            index += 1
            if word in _CONTENT_DESTINATION_OPTIONS:
                if path is not None:
                    return None
                path = words[index]
        elif words[index].startswith("-") or words[index].startswith(("$", "@")):
            return None
        elif path is None:
            path = words[index]
        else:
            # Multiple positional operands are ambiguous across cmdlets.
            return None
        index += 1
    return path


def _literal_destination(word: str) -> str | None:
    value = _unquoted_cli_value(word)
    if (not value or any(char in value for char in "\"'`$%*?[],;")
            or any(ord(char) < 32 or "\u2018" <= char <= "\u201f" for char in value)):
        return None
    return value


def _control_state_write_target(payload: dict[str, Any], root: Path) -> str | None:
    """Detect protected write paths, keeping read operands separate from destinations."""
    tool = payload.get("tool_name") or payload.get("tool")
    normalized = _tool_basename(tool) if isinstance(tool, str) else ""
    if _obvious_mutation_tool(normalized) or normalized in _CONTROLLER_MUTATION_TOOL_NAMES:
        return _control_state_target(payload, root)
    command = _bash_command(payload)
    if command is None:
        return _control_state_target(payload, root) if _obvious_write_attempt(payload, broad=True) else None
    segments = _write_scan_segments(command, shell_dialect=_maintenance_shell_dialect(payload))
    if segments is None:
        return _control_state_target(payload, root) if _obvious_write_attempt(payload, broad=True) else None
    unresolved = False
    for segment in segments:
        if not _segment_write_attempt(segment, broad=True):
            continue
        words = _write_scan_words(segment)
        redirects = [idx for idx, word in enumerate(words) if word in {">", ">>"}]
        if redirects == [len(words) - 2] and not _segment_write_attempt(" ".join(words[:-2]), broad=True):
            operand = words[-1]
        else:
            operand = _content_destination(words) if not redirects else None
        destination = _literal_destination(operand) if operand is not None else None
        if destination is None:
            # Dynamic destinations can refer back to any visible path in the
            # command. Keep the coarse guard when the shell scope is unknown.
            unresolved = True
            continue
        target = _protected_path_in(destination.replace("\\", "/"))
        try:
            path = Path(destination)
            absolute = path.is_absolute() or ntpath.isabs(destination)
            if not absolute:
                # A relative destination may already name a protected path
                # from the initial cwd. Cwd changes within the shell remain
                # unresolved and retain the coarse deny-only fallback.
                candidate_cwd = payload.get("cwd")
                workdir = payload.get("tool_input", {}).get("workdir")
                cwd = root
                if isinstance(candidate_cwd, str) and candidate_cwd:
                    cwd = cwd / candidate_cwd
                if isinstance(workdir, str) and workdir:
                    cwd = cwd / workdir
                path = cwd / path
                unresolved = True
            target = target or _protected_path_in(path.resolve().as_posix())
        except (OSError, ValueError, RuntimeError):
            unresolved = True
            continue
        if target is not None:
            return target
    return _control_state_target(payload, root) if unresolved else None


def _command_material(payload: dict[str, Any]) -> str | list[str] | None:
    """The shell command text, or the argv list of a shell-array ``command``."""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    command = tool_input.get("command") or tool_input.get("cmd")
    if isinstance(command, str):
        return command if command.strip() else None
    if isinstance(command, list) and command:
        return [str(item) for item in command]
    return None


def _obvious_write_attempt(payload: dict[str, Any], *, broad: bool = False) -> bool:
    """Heuristic write detection; ``broad`` widens it for deny-only contexts.

    The legacy pattern stays the default for every caller. ``broad=True`` also
    recognizes the wider command families of ``write_detection`` (file moves,
    in-place editors, Git working-tree and ref changes, package installs,
    script one-liners, shell-array commands). Only a call site that already
    refuses writes (a readonly, parallel-readonly or non-write role actor) may
    pass it, because it can only make that refusal stricter. A site that could
    refuse an authorized writer, or that observes rather than denies, must not.
    """
    tool = payload.get("tool_name") or payload.get("tool")
    if not isinstance(tool, str):
        return False
    if _tool_basename(tool) in _CONTROLLER_MUTATION_TOOL_NAMES:
        return True
    if _context_operation(payload) in _CHILD_LEDGER_APPENDS:
        # The strict runner recognizer has already ruled out executable shell
        # syntax. Observation text and declared check IDs are operands.
        return False
    command = _bash_command(payload)
    if isinstance(command, str):
        segments = _write_scan_segments(command, shell_dialect=_maintenance_shell_dialect(payload))
        if segments is not None:
            return any(_segment_write_attempt(segment, broad=broad) for segment in segments)
        if _OBVIOUS_WRITE.search(command) is not None:
            return True
    if not broad:
        return False
    material = _command_material(payload)
    if material is None:
        return False
    if isinstance(material, list):
        known_read = write_detection.read_command_may_write(material[0], material[1:])
        if known_read is not None:
            return known_read
        if _OBVIOUS_WRITE.search(" ".join(material)) is not None:
            return True
    return write_detection.broad_write(material, powershell=_maintenance_shell_dialect(payload) == "powershell")


def _obvious_mutation_tool(tool: str) -> bool:
    return bool(_CHILD_CONTROL_MUTATION_ACTIONS.intersection(re.split(r"[^A-Za-z0-9]+", _tool_basename(tool).casefold())))


def _updated_command_output(payload: dict[str, Any], argument: str) -> str:
    original = payload.get("tool_input")
    if not isinstance(original, dict):
        return _permission_deny("MANAGED_CURRENT_SESSION_NOT_ATTESTED")
    key = next((name for name in ("cmd", "command") if isinstance(original.get(name), str)), None)
    if key is None:
        return _permission_deny("MANAGED_CURRENT_SESSION_NOT_ATTESTED")
    updated = dict(original)
    command = original[key]
    ending = re.search(r"[\r\n]\s*\Z", command)
    end = ending.start() if ending else len(command)
    # Identity options must remain on the invocation line, before any
    # terminal newline supplied by the native shell-tool template.
    shell = original.get("shell")
    bash_crlf_comment = (
        " #"
        if ending is not None
        and command.startswith("\r", end)
        and isinstance(shell, str)
        and shell.casefold() == "bash"
        else ""
    )
    # Bash treats the CR in a CRLF command ending as part of the last word.
    # Keep the supplied ending byte-for-byte while making it shell comment
    # text, so injected identity arguments remain exact.
    updated[key] = f"{command[:end]} {argument}{bash_crlf_comment}{command[end:]}"
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "updatedInput": updated,
    }}, ensure_ascii=False, separators=(",", ":"))


def _recovery_task_id(root: Path, diagnostic: dict[str, Any]) -> str | None:
    """Read the task identity from the exact state bytes being recovered."""
    state_sha256 = diagnostic.get("state_sha256")
    if not isinstance(state_sha256, str):
        return None
    try:
        path = core._safe_without_final_symlink(root, core._STATE_NAME)
        if not path.is_file() or path.stat().st_size > 512 * 1024:
            return None
        raw_bytes = path.read_bytes()
        if hashlib.sha256(raw_bytes).hexdigest() != state_sha256:
            return None
        state = json.loads(raw_bytes.decode("utf-8"))
    except (OSError, ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    task_id = state.get("task_id") if isinstance(state, dict) else None
    return task_id if isinstance(task_id, str) else None


def _recovery_command_admitted(root: Path, payload: dict[str, Any], diagnostic: dict[str, Any] | None) -> bool:
    """Require the hook to confirm the exact observed state before recovery."""
    if not isinstance(diagnostic, dict) or diagnostic.get("recoverable") is not True:
        return False
    task_id = _recovery_task_id(root, diagnostic)
    if task_id is None or task_state_recovery_blocker(root, task_id) is not None:
        return False
    command = _bash_command(payload)
    if command is None:
        return False
    arguments = _context_arguments(command)
    if arguments is None:
        return False
    try:
        tokens = [token.strip("\"'") for token in _context_cli_tokens(arguments)]
    except ValueError:
        return False
    expected_values: list[str] = []
    abandon_active = False
    for index, token in enumerate(tokens):
        if token == "--expected-sha256" and index + 1 < len(tokens):
            expected_values.append(tokens[index + 1])
        elif token.startswith("--expected-sha256="):
            expected_values.append(token.split("=", 1)[1])
        elif token == "--abandon-active":
            abandon_active = True
    observed = diagnostic.get("state_sha256")
    if len(expected_values) != 1 or expected_values[0] != observed:
        return False
    return diagnostic.get("abandon_active_confirmation_required") is not True or abandon_active


def _parallel_readonly_actor(root: Path, payload: dict[str, Any]) -> bool:
    """Deny-only: the native dispatch carries an enforced read-only binding."""
    agent_hash = _identity_hash(payload.get("agent_id"))
    task_id = _active_task_id(root)
    if agent_hash is None or task_id is None:
        return False
    try:
        ledger = _load_lifecycle(_lifecycle_path(root, task_id), task_id, verify_authority=False)
    except (OSError, ValueError, TypeError, KeyError):
        return False
    return any(isinstance(child, dict) and child.get("agent_id_hash") == agent_hash
               and child.get("managed") is True and child.get("parallel_readonly") is True
               for child in ledger["children"])


def _child_pre_tool_output(root: Path, payload: dict[str, Any]) -> str:
    """Allow reads with telemetry; block only mechanical protocol mutations."""
    _best_effort_record(_record_child_runtime_event, root, payload, "PreToolUse")
    mcp_tool = payload.get("tool_name") or payload.get("tool")
    if foreign_session.is_mcp_tool(mcp_tool):
        denied = _mcp_child_denial(root, payload, mcp_tool)
        if denied:
            return denied
    ordinary = None
    if managed_task_state(root)[0] == "ACTIVE":
        bound, diagnostic = _bound_child_pretool_diagnostic(root, payload)
        if not bound:
            _best_effort_record(_record_bound_role_session_denial, root, payload, diagnostic)
            if _context_operation(payload) in _CHILD_LEDGER_APPENDS:
                return _permission_deny("THALIRIS_EVIDENCE_IDENTITY_UNKNOWN: exact live native handoff identity is unavailable")
            tool_ = payload.get("tool_name") or payload.get("tool")
            normalized_ = _tool_basename(tool_) if isinstance(tool_, str) else ""
            task_id = _active_task_id(root)
            try:
                ordinary = _ordinary_child_record(root, _load_lifecycle(_lifecycle_path(root, task_id), task_id), payload)
            except (OSError, ValueError, TypeError, KeyError):
                ordinary = None
            if (_managed_control_dependency(payload, root)
                    or ordinary is None and _managed_spawn_requested({"tool_input": payload})
                    and (_obvious_write_attempt(payload) or _obvious_mutation_tool(normalized_))):
                return _permission_deny("THALIRIS_BOUND_ROLE_SESSION_REQUIRED: managed grants and task writes require a currently authorized exact role binding; diagnostic reads remain available")
    tool = payload.get("tool_name") or payload.get("tool")
    if not isinstance(tool, str):
        return ""
    normalized = _tool_basename(tool)
    if tool == "mcp__codex_app__create_thread":
        return _permission_deny("THALIRIS_ROLE_SESSION_CONTROL_STATE_MUTATION: a native role session cannot create a new Controller task")
    native_agent_type = _native_spawn_agent_type({"tool_input": payload})
    if native_agent_type is None and ordinary is not None:
        native_agent_type = ordinary["agent_type"]
    role = _native_agent_roles().get(native_agent_type, "unknown")
    binding = roles.get_codex_binding(role)
    role_names = _native_role_names()
    if normalized == "send_message" and _bound_child_parent_message(root, payload):
        return ""
    if normalized in _DELEGATION_TOOL_NAMES:
        if normalized == "spawn_agent" and roles.is_astra_model(_delegation_input(payload).get("model")):
            return _permission_deny("THALIRIS_ROLE_SESSION_DELEGATION: explicit Astra selection is Controller-only. Respect user model policy and frozen constraints.")
        if normalized == "spawn_agent" and native_agent_type is None and not _managed_spawn_requested(payload):
            # An ordinary native child may use native delegation; this never
            # establishes a managed parent or task-control grant.
            anchor = task_authority.check(root)
            if anchor is not None and anchor["contract"]["execution_mode"] == "single-agent":
                return _permission_deny("THALIRIS_SINGLE_AGENT_TASK: the human instruction selected no children.")
            if anchor is not None and anchor["contract"].get("execution_constraint") == "luna-only":
                return _permission_deny("THALIRIS_EXECUTION_CONSTRAINT: luna-only requires an observable named execution binding.")
            return ""
        if native_agent_type is None and normalized in _FRESH_CHILD_REUSE_TOOL_NAMES and not _managed_collaboration_target(root, payload):
            return ""
        if normalized != "spawn_agent" or binding is None or not binding.allowed_delegation_targets:
            return _permission_deny(f"THALIRIS_ROLE_SESSION_DELEGATION: a managed {role_names} session may only use its explicit allowed fresh delegation targets.")
        if managed_task_state(root)[0] == "ACTIVE":
            updated_input: list[dict[str, Any]] = []
            decision = _reserve_managed_spawn(root, payload, updated_input=updated_input)
            if decision:
                return decision
            if updated_input:
                return _pre_tool_updated_input_output(updated_input[0])
            return ""
        target = _managed_spawn_role(payload)
        if target not in binding.allowed_delegation_targets:
            return _permission_deny("THALIRIS_ROLE_SESSION_DELEGATION: only Investigator delegation is permitted.")
        return _pre_admission_role_route(root, payload)
    operation, context_targets = _context_call(payload)
    hidden = _compound_identity_operation(payload) if operation is None else None
    if hidden is not None:
        if hidden in _CHILD_LEDGER_APPENDS:
            return _permission_deny(
                f"THALIRIS_ROLE_SESSION_CONTROL_STATE_MUTATION: run {hidden} alone in a separate tool call. "
                f"Use the literal pinned runner and --root path, no shell variables. For help, pass only {hidden} --help "
                "after the root path.")
        return _permission_deny(
            f"THALIRIS_ROLE_SESSION_CONTROL_STATE_MUTATION: use {STANDALONE_RUNNER_FORM} for {hidden}.")
    raw_command = _bash_command(payload)
    if isinstance(raw_command, str) and _RAW_CORE_IDENTITY_STATE.search(raw_command):
        _best_effort_record(_record_protocol_deviation, root, payload, operation="identity-raw-core", target="thaliris-core identity", blocked=True)
        return _permission_deny(f"THALIRIS_ROLE_SESSION_CONTROL_STATE_MUTATION: a {role_names} session may not run Controller-owned identity state commands.")
    if operation in _CHILD_LEDGER_APPENDS | {"document-maintain"}:
        task_id = _active_task_id(root)
        if task_id is None:
            return _permission_deny("THALIRIS_EVIDENCE_TASK_UNAVAILABLE: selected evidence operations require an active task")
        ledger = _load_lifecycle(_lifecycle_path(root, task_id), task_id)
        child = _bound_child_record(ledger, payload)
        if child is None:
            code = ("THALIRIS_EVIDENCE_IDENTITY_UNKNOWN" if operation in _CHILD_LEDGER_APPENDS
                    else "THALIRIS_EVIDENCE_PRODUCER_CONFLICT")
            return _permission_deny(code + ": exact live native handoff identity is unavailable")
        selected_handoffs = _direct_context_option_values(payload, {"--handoff-id"})
        selected_roles = _direct_context_option_values(payload, {"--role"})
        selected_tasks = _direct_context_option_values(payload, {"--task-id"})
        if (selected_handoffs and selected_handoffs != [child["handoff_id"]]
                or (selected_roles or operation not in _CHILD_LEDGER_APPENDS)
                and selected_roles != [child["role"]]):
            return _permission_deny("THALIRIS_EVIDENCE_PRODUCER_CONFLICT: exact live role and handoff required")
        if any(task != task_id for task in selected_tasks):
            return _permission_deny("THALIRIS_EVIDENCE_TASK_CONFLICT: selected task differs from the native handoff")
        if operation in _CHILD_LEDGER_APPENDS:
            actors = _direct_context_option_values(payload, {"--agent-id-hash"})
            if actors and actors != [child["agent_id_hash"]]:
                return _permission_deny("THALIRIS_EVIDENCE_PRODUCER_CONFLICT: " + (
                    "observation" if operation == "task-observe" else "verification") + " native producer differs")
        elif child["role"] != "curator":
            return _permission_deny("THALIRIS_CURATOR_SELECTION_REQUIRED")
        additions = []
        if not selected_roles:
            additions.append("--role " + child["role"])
        if not selected_tasks:
            additions.append("--task-id " + task_id)
        if not selected_handoffs:
            additions.append("--handoff-id " + child["handoff_id"])
        if operation in _CHILD_LEDGER_APPENDS and not actors:
            additions.append("--agent-id-hash " + child["agent_id_hash"])
        return _updated_command_output(payload, " ".join(additions)) if additions else ""
    if operation in _CHILD_CONTEXT_MUTATIONS:
        target = f"thaliris {operation}"
        _best_effort_record(_record_protocol_deviation, root, payload, operation=operation, target=target, blocked=True)
        return _permission_deny(f"THALIRIS_ROLE_SESSION_CONTROL_STATE_MUTATION: a {role_names} session may not modify Controller-owned control state.")
    if _execution_wait_retrieval(payload):
        return ""
    if operation in _CHILD_CONTEXT_READS:
        for target in context_targets or [f"thaliris {operation}"]:
            _best_effort_record(
                _record_protocol_deviation,
                root,
                payload,
                operation=operation,
                target=target,
                blocked=False,
                notify_controller=role in roles.notice_roles(),
            )
        if operation == "task-status":
            return _updated_command_output(payload, "--suppress-protocol-notice")
        return ""
    write_target = _control_state_write_target(payload, root)
    target = write_target or _control_state_target(payload, root)
    if target is not None:
        mutation = write_target is not None
        # Project identity files are ordinary readable repository content;
        # only an obvious write is control-state misuse, so a read of them is
        # not recorded as a deviation.
        if mutation or not target.casefold().startswith(".project-identity/"):
            _best_effort_record(
                _record_protocol_deviation,
                root,
                payload,
                operation="control-state-write" if mutation else "control-state-read",
                target=target,
                blocked=mutation,
                notify_controller=mutation or role in roles.notice_roles(),
            )
        if mutation:
            return _permission_deny(f"THALIRIS_ROLE_SESSION_CONTROL_STATE_MUTATION: a {role_names} session may not modify Controller-owned control state.")
    for durable_target in _visible_durable_paths(payload):
        _best_effort_record(
            _record_protocol_deviation,
            root,
            payload,
            operation="durable-path-read",
            target=durable_target,
            blocked=False,
            notify_controller=role in roles.notice_roles(),
        )
    if _obvious_write_attempt(payload, broad=True) and _parallel_readonly_actor(root, payload):
        _best_effort_record(
            _record_protocol_deviation,
            root,
            payload,
            operation="parallel-readonly-write-attempt",
            target=normalized,
            blocked=True,
        )
        return _permission_deny("THALIRIS_READONLY_ACTOR: this dispatch was admitted read-only. Repository writes require a separate authorized handoff.")
    if binding is not None and not binding.repo_write_allowed and _obvious_write_attempt(payload, broad=True):
        _best_effort_record(
            _record_protocol_deviation,
            root,
            payload,
            operation=f"{role}-write-attempt",
            target=normalized,
            blocked=True,
        )
        code = binding.write_denial_code or "THALIRIS_ROLE_SESSION_WRITE_BLOCKED"
        reason = binding.write_denial_reason or "this role may not write repository files."
        return _permission_deny(f"{code}: {reason}")
    return ""


def _load_runtime(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"version": 4}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("version") != 4:
        raise ValueError("unsupported audit runtime state")
    return value


def _identity_hash(value: object) -> str | None:
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if isinstance(value, str) and value else None


def managed_task_state(root: Path) -> tuple[str, str | None]:
    """Distinguish absent/inactive state from an unreadable mechanical ledger."""
    if core.selected_task(root) is None:
        return "NO_TASK", None
    path = core._state_path(root)
    if not path.is_file():
        return "NO_TASK", None
    try:
        value = core._load_state(root)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return "INVALID_STATE", None
    if value.get("status") != "ACTIVE":
        return "NO_TASK", None
    task_id = value.get("task_id")
    return ("ACTIVE", task_id) if isinstance(task_id, str) else ("INVALID_STATE", None)


def _active_task_id(root: Path) -> str | None:
    status, task_id = managed_task_state(root)
    return task_id if status == "ACTIVE" else None


def _task_key(task_id: str | None) -> str:
    return hashlib.sha256((task_id or "unknown-task").encode("utf-8")).hexdigest()[:24]


def _start_attestation_path(root: Path, nonce: str) -> Path:
    digest = hashlib.sha256(nonce.encode("utf-8")).hexdigest()
    return root / ".context" / "audit" / "task-start-attestations" / f"{digest}.json"


def _direct_init_call(root: Path, payload: dict[str, Any]) -> bool:
    """Recognize only a direct init targeting this worktree."""
    command = _bash_command(payload)
    if command is None:
        return False
    separator_check = command.lstrip()
    if separator_check.startswith("&") and len(separator_check) > 1 and separator_check[1].isspace():
        separator_check = separator_check[1:].lstrip()
    segments = _split_command_separators(separator_check, shell_dialect=_maintenance_shell_dialect(payload))
    if segments is None or len(segments) != 1:
        return False
    arguments = _context_arguments(command)
    if arguments is None:
        return False
    try:
        tokens = [_unquoted_cli_value(token) for token in _context_cli_tokens(arguments)]
    except ValueError:
        return False
    if tokens:
        name, equals, value = tokens[0].partition("=")
        if name == "--root":
            if equals:
                value = _unquoted_cli_value(value)
                if not value:
                    return False
                tokens = tokens[1:]
            else:
                if len(tokens) < 3 or not tokens[1]:
                    return False
                value = _unquoted_cli_value(tokens[1])
                tokens = tokens[2:]
            cwd = payload.get("cwd")
            base = Path(cwd) if isinstance(cwd, str) and cwd else root
            target = Path(value)
            if not target.is_absolute():
                target = base / target
            if target.resolve(strict=False) != root.resolve(strict=False):
                return False
    return (
        tokens == ["init"]
        or len(tokens) == 3
        and tokens[0] == "init"
        and tokens[1] == "--accept-managed-instruction-sha256"
        and re.fullmatch(r"[0-9a-f]{64}", tokens[2]) is not None
    )


def _post_init_attestation(root: Path, payload: dict[str, Any], managed_hook_abi: str | None) -> str:
    """Deliver one current-session proof from a successful direct init callback."""
    if managed_hook_abi != MANAGED_HOOK_ABI or managed_task_state(root)[0] != "NO_TASK" or not _direct_init_call(root, payload):
        return ""
    response = _post_tool_response(payload)
    if response is None or not _post_tool_succeeded(response) or _execution_outcome(response) == "FAILED":
        return ""
    from . import codex_adapter

    if codex_adapter._project_definition_facts(root)["project_definition_present"] != "YES":
        return ""
    digest = codex_adapter._controller_bridge()["controller_bridge_sha256"]
    return _issue_task_start_attestation(root, payload, managed_hook_abi, bridge_sha256=digest, event="PostToolUse")


def new_role_profile_files(root: Path, session_hash: str) -> list[str] | None:
    """Compare current disk role filenames with this session's disk snapshot.

    The result is a file-presence observation.  It is never a native Host
    role-catalog observation.
    """
    try:
        runtime = json.loads((root / ".context" / "audit" / session_hash[:24] / "runtime.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(runtime, dict) or runtime.get("session_id_hash") != session_hash
        or not lifecycle_stamp_compatible(runtime)
        or type(runtime.get("session_start_monotonic_ns")) is not int
    ):
        return None
    snapshot = runtime.get(_PROFILE_FILES_PRESENT_AT_SESSION_START)
    if not isinstance(snapshot, dict):
        return None
    project = snapshot.get("project")
    user_host = snapshot.get("user_host")
    if not isinstance(project, dict) or not isinstance(user_host, dict):
        return None
    project_directory = project.get("directory")
    project_files = project.get("files")
    host_directory = user_host.get("directory")
    host_files = user_host.get("files")
    if (
        project_directory != ".codex/agents"
        or not isinstance(project_files, list)
        or not all(isinstance(name, str) for name in project_files)
        or not isinstance(host_directory, str)
        or not host_directory
        or not isinstance(host_files, list)
        or not all(isinstance(name, str) for name in host_files)
    ):
        return None
    start_project_names = set(project_files)
    start_host_names = set(host_files)
    current_project_dir = root / ".codex" / "agents"
    current_host_dir = Path(host_directory)
    added = [
        f".codex/agents/{name}" for name in roles.agent_profiles()
        if (current_project_dir / name).is_file() and name not in start_project_names
    ]
    added.extend(
        str(current_host_dir / name) for name in roles.agent_profiles()
        if (current_host_dir / name).is_file() and name not in start_host_names
    )
    return sorted(added)


def role_catalog_session_status(root: Path, session_hash: str) -> str:
    added = new_role_profile_files(root, session_hash)
    if added is None:
        return HOST_ROLE_CATALOG_UNKNOWN
    if added:
        return NEW_ROLE_CATALOG_IDENTITY_NOT_ACTIVE
    # The current hook payload has no authenticated native Host catalog
    # observation.  In particular, a writable audit field cannot promote the
    # file-presence result to OBSERVED.
    return HOST_ROLE_CATALOG_UNKNOWN


def _issue_task_start_attestation(root: Path, payload: dict[str, Any], managed_hook_abi: str | None = None, *, bridge_sha256: str | None = None, event: str = "PreToolUse") -> str:
    explicit = _direct_context_option(payload, {"--authority-contract"}, digest_only=False)
    contract_path = Path(explicit) if explicit else None
    if contract_path is not None and not contract_path.is_absolute():
        contract_path = Path(str(payload.get("cwd") or root)) / contract_path
    if _controller_actor_assurance(payload) != "CONTROLLER" and not (explicit and _controller_actor_assurance(payload) == "UNKNOWN"):
        return _permission_deny("THALIRIS_CONTROLLER_ACTOR_UNKNOWN") if event == "PreToolUse" else ""
    if explicit and event == "PreToolUse":
        # Selected human intent is the admission contract. A Hook bearer or
        # instruction digest cannot authenticate its author on a shared OS.
        # CLI validation and the external anchor retain the actual boundary.
        return ""
    session_hash = _session_id_hash(payload)
    if session_hash is None or managed_hook_abi != MANAGED_HOOK_ABI:
        return _permission_deny("MANAGED_CURRENT_SESSION_NOT_ATTESTED") if event == "PreToolUse" else ""
    if bridge_sha256 is None:
        bridge_sha256 = _direct_context_option(payload, {"--bootstrap-receipt", "--controller-bridge-sha256"})
        if bridge_sha256 is None:
            return _permission_deny("THALIRIS_CONTROLLER_BRIDGE_REQUIRED: acknowledge the exact managed instruction SHA-256.")
    nonce = secrets.token_urlsafe(24)
    token = f"v1.{session_hash}.{nonce}"
    now = time.time_ns()
    record = {
        "version": 1,
        "nonce_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "session_id_hash": session_hash,
        "managed_hook_spec_hash": managed_hook_spec_hash(),
        "adapter_protocol_version": CODEX_ADAPTER_PROTOCOL_VERSION,
        "managed_hook_abi": MANAGED_HOOK_ABI,
        "controller_bridge_sha256": bridge_sha256,
        "created_at_ns": now,
        "expires_at_ns": now + _START_ATTESTATION_TTL_NS,
        "authority_contract_sha256": task_authority.digest(contract_path) if contract_path else None,
        "authority_provenance": "CONTROLLER_ASSERTED_HUMAN_INSTRUCTION" if explicit else "LEGACY_SYNTHETIC_CONTROLLER",
    }
    with task_authority._lock(root):
        _write_capture(_start_attestation_path(root, token), record)
    if event == "PostToolUse":
        return json.dumps({"hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": f"Current-session Thaliris admission proof: --hook-attestation {token}. Use the task_start_receipt returned by codex-bootstrap when calling task-start.",
        }}, ensure_ascii=False, separators=(",", ":"))
    return _updated_command_output(payload, f"--hook-attestation {token}")


def _issue_task_abandon_attestation(root: Path, payload: dict[str, Any], managed_hook_abi: str | None = None) -> str:
    if _controller_actor_assurance(payload) != "CONTROLLER" and not (_controller_actor_assurance(payload) == "UNKNOWN" and task_authority.check(root, enforce_execution_constraint=False) is not None):
        return _permission_deny("THALIRIS_CONTROLLER_ACTOR_UNKNOWN")
    session_hash = _session_id_hash(payload)
    if session_hash is None or managed_hook_abi != MANAGED_HOOK_ABI:
        return _permission_deny("MANAGED_CURRENT_SESSION_NOT_ATTESTED")
    token = f"v1.{session_hash}.{secrets.token_urlsafe(24)}"
    now = time.time_ns()
    record = {
        "version": 1,
        "operation": "task-abandon",
        "nonce_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "session_id_hash": session_hash,
        "managed_hook_spec_hash": managed_hook_spec_hash(),
        "adapter_protocol_version": CODEX_ADAPTER_PROTOCOL_VERSION,
        "managed_hook_abi": MANAGED_HOOK_ABI,
        "created_at_ns": now,
        "expires_at_ns": now + _START_ATTESTATION_TTL_NS,
    }
    with task_authority._lock(root):
        _write_capture(_start_attestation_path(root, token), record)
    return _updated_command_output(payload, f"--hook-attestation {token}")


def _issue_bootstrap_observation(root: Path, task_id: str, payload: dict[str, Any], managed_hook_abi: str | None = None) -> str:
    """Bind one direct ACTIVE bootstrap call to this Hook session observation."""
    session_hash = _session_id_hash(payload)
    if session_hash is None or managed_hook_abi != MANAGED_HOOK_ABI:
        return _permission_deny("MANAGED_CURRENT_SESSION_NOT_ATTESTED")
    token = f"v1.{session_hash}.{secrets.token_urlsafe(24)}"
    now = time.time_ns()
    record = {
        "version": 1,
        "operation": "codex-bootstrap",
        "nonce_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "session_id_hash": session_hash,
        "task_id_hash": _task_key(task_id),
        "managed_hook_spec_hash": managed_hook_spec_hash(),
        "adapter_protocol_version": CODEX_ADAPTER_PROTOCOL_VERSION,
        "managed_hook_abi": MANAGED_HOOK_ABI,
        "created_at_ns": now,
        "expires_at_ns": now + _START_ATTESTATION_TTL_NS,
    }
    with task_authority._lock(root):
        _write_capture(_start_attestation_path(root, token), record)
    return _updated_command_output(payload, f"--hook-attestation {token}")


def consume_bootstrap_observation(root: Path, task_id: str, token: str | None) -> str | None:
    """Consume a single-use Hook proof; absence leaves session identity unknown."""
    if token is None:
        return None
    error = ValueError("MANAGED_CURRENT_SESSION_NOT_ATTESTED")
    match = re.fullmatch(r"v1\.([0-9a-f]{64})\.([A-Za-z0-9_-]{16,128})", token)
    if match is None:
        raise error
    path = _start_attestation_path(root, token)
    with task_authority._lock(root):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            raise error
        valid = (
            isinstance(record, dict)
            and record.get("version") == 1
            and record.get("operation") == "codex-bootstrap"
            and record.get("nonce_sha256") == hashlib.sha256(token.encode("utf-8")).hexdigest()
            and record.get("session_id_hash") == match.group(1)
            and record.get("task_id_hash") == _task_key(task_id)
            and record.get("managed_hook_spec_hash") == managed_hook_spec_hash()
            and record.get("adapter_protocol_version") == CODEX_ADAPTER_PROTOCOL_VERSION
            and record.get("managed_hook_abi") == MANAGED_HOOK_ABI
            and type(record.get("created_at_ns")) is int
            and type(record.get("expires_at_ns")) is int
            and record["created_at_ns"] <= time.time_ns() <= record["expires_at_ns"]
        )
        if not valid:
            raise error
        try:
            path.unlink()
        except OSError:
            raise error
    return match.group(1)


def consume_task_start_attestation(root: Path, token: str | None, controller_bridge_sha256: str | None = None, authority_contract_sha256: str | None = None) -> str:
    """Consume one current-hook, current-session bearer attestation."""
    if _controller_actor_assurance({}) != "CONTROLLER" and authority_contract_sha256 is None:
        raise ValueError("THALIRIS_CONTROLLER_ACTOR_UNKNOWN")
    error = ValueError("MANAGED_CURRENT_SESSION_NOT_ATTESTED")
    if not isinstance(token, str):
        raise error
    match = re.fullmatch(r"v1\.([0-9a-f]{64})\.([A-Za-z0-9_-]{16,128})", token)
    if match is None:
        raise error
    path = _start_attestation_path(root, token)
    with task_authority._lock(root):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            raise error
        valid = (
            isinstance(record, dict)
            and record.get("version") == 1
            and record.get("operation") in (None, "task-start")
            and record.get("nonce_sha256") == hashlib.sha256(token.encode("utf-8")).hexdigest()
            and record.get("session_id_hash") == match.group(1)
            and record.get("managed_hook_spec_hash") == managed_hook_spec_hash()
            and record.get("adapter_protocol_version") == CODEX_ADAPTER_PROTOCOL_VERSION
            and record.get("managed_hook_abi") == MANAGED_HOOK_ABI
            and record.get("controller_bridge_sha256") == controller_bridge_sha256
            and record.get("authority_contract_sha256") == authority_contract_sha256
            and type(record.get("created_at_ns")) is int
            and type(record.get("expires_at_ns")) is int
            and record["created_at_ns"] <= time.time_ns() <= record["expires_at_ns"]
        )
        if not valid:
            raise error
        try:
            path.unlink()
        except OSError:
            raise error
    return match.group(1)


def consume_task_abandon_attestation(root: Path, token: str | None) -> tuple[str, str]:
    """Consume one hook-issued recovery proof and return session and proof hashes."""
    if _controller_actor_assurance({}) != "CONTROLLER" and task_authority.check(root, enforce_execution_constraint=False) is None:
        raise ValueError("THALIRIS_CONTROLLER_ACTOR_UNKNOWN")
    error = ValueError("MANAGED_CURRENT_SESSION_NOT_ATTESTED")
    match = re.fullmatch(r"v1\.([0-9a-f]{64})\.([A-Za-z0-9_-]{16,128})", token or "")
    if match is None:
        raise error
    path = _start_attestation_path(root, token)
    with task_authority._lock(root):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            raise error
        valid = (
            isinstance(record, dict)
            and record.get("version") == 1
            and record.get("operation") == "task-abandon"
            and record.get("nonce_sha256") == hashlib.sha256(token.encode("utf-8")).hexdigest()
            and record.get("session_id_hash") == match.group(1)
            and record.get("managed_hook_spec_hash") == managed_hook_spec_hash()
            and record.get("adapter_protocol_version") == CODEX_ADAPTER_PROTOCOL_VERSION
            and record.get("managed_hook_abi") == MANAGED_HOOK_ABI
            and type(record.get("created_at_ns")) is int
            and type(record.get("expires_at_ns")) is int
            and record["created_at_ns"] <= time.time_ns() <= record["expires_at_ns"]
        )
        if not valid:
            raise error
        try:
            path.unlink()
        except OSError:
            raise error
    return match.group(1), hashlib.sha256(token.encode("utf-8")).hexdigest()


def _write_capture(path: Path, state: dict[str, Any]) -> None:
    if path.parent.name == "lifecycle" and path.parent.parent.name == "audit":
        task_authority.check(path.parents[3])
    core._atomic_write(path, (json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8"))
    task_authority.capture(path, state)


def _normalized_agent_role(tool_input: dict[str, Any], payload: dict[str, Any]) -> str:
    value = next(
        (tool_input.get(key) for key in ("agent_type", "agentType", "role", "agent_role") if tool_input.get(key) is not None),
        next((payload.get(key) for key in ("agent_type", "agentType", "role", "agent_role") if payload.get(key) is not None), None),
    )
    if not isinstance(value, str) or not value.strip():
        return "unknown"
    normalized = "-".join(value.strip().lower().replace("_", "-").split())
    aliases = roles.role_aliases()
    return aliases.get(normalized, normalized[:64])


def _child_identity_hash(tool: str, tool_input: dict[str, Any]) -> str | None:
    if _tool_basename(tool) not in {"followup_task", "send_input", "send_message"}:
        return None
    for key in ("task_id", "child_id", "target", "task_name", "agent_id", "id"):
        value = tool_input.get(key)
        if isinstance(value, (str, int)) and str(value):
            return _identity_hash(f"{key}:{value}")
    return None


def _tool_basename(tool: str) -> str:
    """Normalize dotted and 0.146 V2 flattened collaboration tool names."""
    dotted = tool.rsplit(".", 1)[-1]
    if dotted != tool:
        return dotted
    if tool.startswith("collaboration"):
        return tool[len("collaboration") :]
    return tool


def _delegation_input(payload: dict[str, Any]) -> dict[str, Any]:
    """Read the native tool input without retaining unrelated payload fields.

    V2 uses ``tool_input``.  Older V1 ``send_input`` events can expose only
    an ``input`` object (or, in minimal payloads, the message fields directly).
    The fallback is deliberately narrow and only supplies fields needed for
    text, role normalization, and a hashed child identity.
    """
    value = payload.get("tool_input")
    if isinstance(value, dict) and value:
        return value
    value = payload.get("input")
    if isinstance(value, dict):
        return value
    if isinstance(payload.get("tool_input"), dict):
        return payload["tool_input"]
    return {key: payload[key] for key in ("message", "input", "text", "agent_type", "agentType", "role", "agent_role", "task_id", "child_id", "target", "task_name", "agent_id", "id", "fork_turns", "fork_context", "isolation_reason", "fork_turns_reason", "model", "reasoning_effort", "thinking", "model_reasoning_effort", "workstream_id", "workstream", "dispatch_workstream") if key in payload}


def _delegation_text(tool_input: dict[str, Any]) -> object:
    for key in ("message", "input", "text"):
        value = tool_input.get(key)
        if isinstance(value, str):
            return value
    return None


def _dispatch_workstream_id(payload: dict[str, Any]) -> str | None:
    """Extract one explicit workstream binding from native input or handoff."""
    tool_input = _delegation_input(payload)
    values: list[str] = []
    for key in ("workstream_id", "dispatch_workstream"):
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    value = tool_input.get("workstream")
    if isinstance(value, dict) and isinstance(value.get("id"), str) and value["id"].strip():
        values.append(value["id"].strip())
    elif isinstance(value, str) and value.strip():
        values.append(value.strip())
    text = _delegation_text(tool_input)
    if isinstance(text, str):
        markers = re.findall(r"(?m)^thaliris-workstream:\s*([A-Za-z0-9_.:/-]{1,256})\s*$", text)
        values.extend(markers)
        json_markers = re.findall(r'(?m)^thaliris-workstream-json:\s*(\{.*\})\s*$', text)
        for marker in json_markers:
            try:
                item = json.loads(marker)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip():
                values.append(item["id"].strip())
    return values[0] if values and len(set(values)) == 1 else None


def _isolation_classification(tool: str, tool_input: dict[str, Any], _role: str) -> dict[str, str] | None:
    """Classify every completed native root spawn, independent of agent_type."""
    if _tool_basename(tool) != "spawn_agent":
        return None
    fork = tool_input.get("fork_turns")
    if _explicit_fresh_spawn(tool_input):
        return {"required": "YES", "fork_turns": "NONE", "status": "PASS"}
    if fork is None:
        return {"required": "YES", "fork_turns": "MISSING", "status": "FAIL"}
    if fork == "all":
        return {"required": "YES", "fork_turns": "ALL", "status": "FAIL"}
    if isinstance(fork, str) and fork in {"1", "2"}:
        return {"required": "YES", "fork_turns": "SMALL", "status": "FAIL"}
    return {"required": "YES", "fork_turns": "OTHER", "status": "FAIL"}


def _managed_handoff_target(root: Path, payload: dict[str, Any], *, verify_authority: bool = False) -> dict[str, Any] | None:
    """Require a unique bound recipient. Only deny-only checks may skip authority verification."""
    task_id = _active_task_id(root)
    if task_id is None:
        return None
    try:
        state = _load_lifecycle(_lifecycle_path(root, task_id), task_id, verify_authority=verify_authority)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        if verify_authority:
            raise
        return None
    matches = _collaboration_targets(state["children"] + _pending_reservations(state), payload)
    if len(matches) == 1 and matches[0].get("managed") is True and matches[0].get("handoff_bound") is True:
        return matches[0]
    return None


def _stopped_followup_reason(child: dict[str, Any]) -> str:
    reason = ("THALIRIS_CHILD_STOP_OBSERVED: SubagentStop observed for this child. "
              "followup_task cannot start another turn under this handoff. ")
    if child.get("management_disposition") == _DISPOSED:
        return reason + "This dependency was disposed. Review the disposal decision before routing further work."
    if child.get("native_status_conflict") or child.get("native_turn_identity_unknown"):
        return reason + "Resolve the native identity conflict before dispatching further work."
    if not _native_execution_terminal(child):
        if child.get("stop_waitable") and child.get("native_terminal_status") != "not_found":
            return reason + "The child is still waitable. Use wait_agent for its result."
        return reason + (
            "Native completion is unconfirmed. Use list_agents once to check this child's exact native status.")
    if child.get("external"):
        return reason + "Check the external handoff result before routing further work."
    if child["native_terminal_status"] != "completed":
        return reason + "Review the terminal outcome and any available evidence before routing unfinished work."
    return reason + (
        "Use any evidence already received. If work remains, create a new handoff for only that work "
        'with spawn_agent, a fresh task_name, a named role and fork_turns="none".')


def _active_child_communication(root: Path, payload: dict[str, Any]) -> bool:
    """Supplement an existing live handoff before its Stop observation."""
    child = _managed_handoff_target(root, payload, verify_authority=True)
    return child is not None and _can_supplement(child)


def _can_supplement(child: dict[str, Any]) -> bool:
    return (child.get("management_disposition") != _DISPOSED
        and not _native_execution_terminal(child) and child.get("native_terminal_status") != "not_found"
        and not child.get("native_status_conflict") and child.get("stop_observed") is None)


def _pre_tool_output(payload: dict[str, Any], root: Path | None = None, managed_hook_abi: str | None = None) -> str:
    """Protect explicit control boundaries without gating ordinary work."""
    tool = payload.get("tool_name") or payload.get("tool")
    if not isinstance(tool, str):
        return ""
    root = _associated_repository_root(root or Path.cwd(), payload)
    normalized = _tool_basename(tool)
    if normalized in _CONTROLLER_EXECUTION_TOOL_NAMES and _release_maintenance_attempt(payload):
        return _release_maintenance_output(root, payload, managed_hook_abi)
    # Plain direct argparse help is read-only. Check its shell syntax before
    # managed-state admission so expressions or redirections cannot use the
    # help exemption to run before native invocation.
    if normalized in _CONTROLLER_EXECUTION_TOOL_NAMES:
        help_requested, unsafe_help_syntax = _context_help_status(payload)
        if help_requested:
            if unsafe_help_syntax:
                return _permission_deny(
                    "THALIRIS_UNSAFE_HELP_SYNTAX: direct Thaliris help cannot include shell expressions, redirections, or compound commands."
                )
            return ""
    if _offline_administration_requested(payload):
        return _permission_deny("THALIRIS_OFFLINE_ADMINISTRATION_REQUIRES_DISCONNECTED_INTEGRATION: automated actors have no offline recovery grant while managed hooks are present.")
    if normalized in _CONTROLLER_EXECUTION_TOOL_NAMES and _compound_host_maintenance_attempt(payload):
        return _permission_deny("THALIRIS_HOST_MAINTENANCE_INTENT_REQUIRED: Host maintenance must remain one exact standalone checked command.")
    operation = _context_operation(payload) if normalized in _CONTROLLER_EXECUTION_TOOL_NAMES else None
    if operation == "work-prompts-update":
        from . import xhost
        if managed_hook_abi != MANAGED_HOOK_ABI or not xhost.pinned_controller_command(payload):
            return _permission_deny("WORK_PROMPTS_PINNED_RUNNER_REQUIRED")
        try:
            return _updated_command_output(payload, work_prompts.authorize(root, payload))
        except (ValueError, OSError, RuntimeError):
            return _permission_deny("WORK_PROMPTS_AUTHORIZATION_REQUIRED: use the owning Controller, current task revision and one explicit user-authorized command.")
    if operation in {"consult", "xhost-reserve", "xhost-run"}:
        from . import xhost
        if managed_hook_abi != MANAGED_HOOK_ABI or not xhost.pinned_controller_command(payload):
            return _permission_deny("XHOST_CONTROLLER_REQUIRED")
        option = "--launch-ticket" if operation == "xhost-run" else "--xhost-ticket"
        if _direct_context_option(payload, {option}, digest_only=False) is not None:
            return _permission_deny("XHOST_CONTROLLER_REQUIRED: omit the ticket option, which the Hook supplies")
        try:
            if operation == "xhost-run":
                handoff = _direct_context_option(payload, {"--handoff"}, digest_only=False)
                ticket = xhost.issue_launch_ticket(root, handoff, payload)
            else:
                ticket = xhost.issue_reservation_ticket(root, payload, consult=operation == "consult")
        except ValueError as exc:
            return _permission_deny(str(exc))
        return _updated_command_output(payload, option + " " + ticket)
    if operation == "controller-instructions":
        # Public instruction retrieval grants no control and survives damaged
        # task/authority state, including recovery and pre-admission use.
        if _exact_standalone_controller_instructions_request(payload):
            return ""
    if (operation is None and normalized in _CONTROLLER_EXECUTION_TOOL_NAMES
            and "--authority-json" in (_bash_command(payload) or "")
            and _compound_identity_operation(payload) == "task-start"):
        return _permission_deny(_START_LITERAL_REQUIRED)
    if normalized in _CONTROLLER_EXECUTION_TOOL_NAMES and _execution_wait_retrieval(payload):
        return ""
    if operation in {"codex-install", "codex-uninstall"}:
        if _controller_actor_assurance(payload) == "CHILD" or not _trusted_host_maintenance_route(payload):
            return _permission_deny("THALIRIS_HOST_MAINTENANCE_INTENT_REQUIRED: exact Host operation and approved immutable identity are required.")
        return ""
    if operation == _CATALOG_REFRESH_OPERATION:
        # Refreshes only the receipt-owned catalog under the recorded install
        # instruction. A delegated, readonly or fenced actor never triggers it.
        if (_controller_actor_assurance(payload) == "CHILD" or payload.get("readonly") is True
                or payload.get("fenced") is True):
            return _permission_deny("THALIRIS_CATALOG_REFRESH_ACTOR_DENIED: the model catalog refresh is Controller-only.")
        return ""
    state_status, _task_id = managed_task_state(root)
    operation = _context_operation(payload) if normalized in _CONTROLLER_EXECUTION_TOOL_NAMES else None
    if operation == "task-recover-authority":
        return "" if _controller_actor_assurance(payload) == "UNKNOWN" else _permission_deny("THALIRIS_CHILD_AUTHORITY_MUTATION")

    try:
        try:
            anchor = task_authority.check(root)
        except task_authority.ExecutionConstraintUnsatisfied as exc:
            # The installation no longer meets the frozen constraint (or the
            # constraint is unknown to this code). Managed control stays
            # refused; close-out that dispatches nothing remains available.
            if operation not in _CONSTRAINT_EXEMPT_OPERATIONS:
                # Any native delegation would run outside the frozen policy.
                if _managed_control_dependency(payload, root) or normalized in _DELEGATION_TOOL_NAMES:
                    return _permission_deny(f"THALIRIS_EXECUTION_CONSTRAINT_UNSATISFIED: {str(exc)[:160]}; restore an installation that satisfies the frozen constraint, or task-abandon / task-close")
                return ""
            anchor = task_authority.check(root, enforce_execution_constraint=False)
    except (OSError, ValueError, KeyError, TypeError):
        if _managed_control_dependency(payload, root):
            return _permission_deny("THALIRIS_TASK_AUTHORITY_CONFLICT: selected task evidence changed; preserve it and resolve before managed control")
        return ""
    explicit_start = operation == "task-start" and _direct_context_option(payload, _START_CONTRACT_OPTIONS, digest_only=False) is not None
    if normalized == "spawn_agent" and dispatch.direct_requested(_delegation_input(payload).get("task_name")):
        role = _managed_spawn_role(payload)
        if state_status == "ACTIVE" and (role is None or not _controller_context_recipient(payload)):
            return _permission_deny("THALIRIS_DIRECT_DISPATCH: only the owning Controller can select work on an exact Thaliris profile.")
        if role is not None and (anchor is None or state_status != "ACTIVE"):
            return _permission_deny("THALIRIS_DIRECT_DISPATCH: use the owning Controller of an ACTIVE task.")
    write_target = _control_state_write_target(payload, root)
    if (anchor is not None or _controller_actor_assurance(payload) == "CONTROLLER") and write_target is not None:
        return _permission_deny("THALIRIS_CONTROL_STATE_DIRECT_WRITE: use explicit checked Thaliris operations.")
    if _controller_actor_assurance(payload) != "CONTROLLER" and anchor is None and not explicit_start:
        if operation == "identity-note" and _controller_context_recipient(payload) and _identity_note_listing(payload):
            return ""
        # Codex 0.159.2 Review delegates share the owner's session_id and omit
        # agent fields. Session matches and field absence are not Root proof.
        # Keep ordinary work available; withhold only dangerous control grants.
        if (operation in _CHILD_CONTEXT_MUTATIONS or _compound_invalid_state_mutation(payload)
                or state_status == "ACTIVE" and _managed_control_dependency(payload, root)
                or write_target is not None):
            if "task-start" in (_bash_command(payload) or ""):
                return _permission_deny(
                    "THALIRIS_CONTROLLER_ACTOR_UNKNOWN: managed control authority is unavailable. "
                    "The owning Controller should run the pinned runner alone with --root <repo> "
                    "task-start <goal> --authority-json '<JSON object>'. For a file, write it in a separate tool call "
                    "and use --root <repo> --session-id <current native thread ID> "
                    "task-start <goal> --authority-contract <absolute file path>.")
            return _permission_deny("THALIRIS_CONTROLLER_ACTOR_UNKNOWN: this Host cannot distinguish every Controller from delegated actors; managed control authority is unavailable.")
        if operation == "codex-bootstrap" and state_status == "ACTIVE":
            return _issue_bootstrap_observation(root, _task_id, payload, managed_hook_abi)
        if normalized == "spawn_agent" and _native_spawn_agent_type(payload) in _native_agent_roles():
            if not _explicit_fresh_spawn(_delegation_input(payload)):
                return _permission_deny("THALIRIS_ISOLATION_REQUIRED: named Thaliris work requires a fresh context even without managed admission.")
            # Ordinary degraded delegation: no reservation, owner, or managed
            # child binding is created from this ambiguous actor.
            return _pre_admission_role_route(root, payload)
        return ""

    if state_status == "INVALID_STATE":
        # Damaged managed state does not make unrelated native tools unsafe.
        # Deny only direct Controller-owned mutations that are mechanically
        # visible without interpreting an arbitrary command or tool name.
        if operation == "init":
            # Project bootstrap repairs only the definition and activation
            # surface.  It never reads or changes the incompatible task
            # ledger; init's CLI retains the exact managed-instruction
            # confirmation check for user-owned instruction blocks.
            _best_effort_record(_record_controller_guard_event, root, payload, "CONTEXT_init", "allowed")
            return ""
        schema_mismatch = core.task_state_schema_diagnostic(root) if operation == "task-recover-state" else None
        if operation == "task-recover-state" and _recovery_command_admitted(root, payload, schema_mismatch):
            return _issue_task_start_attestation(root, payload, managed_hook_abi)
        if operation in _CHILD_CONTEXT_MUTATIONS or _compound_invalid_state_mutation(payload) or write_target is not None:
            _best_effort_record(_record_controller_guard_event, root, payload, "INVALID_STATE", "blocked")
            return _permission_deny("THALIRIS_INVALID_STATE: managed control is unavailable until the task state is diagnosed or repaired.")
        return ""

    if operation == "task-start":
        if explicit_start and _direct_context_option_values(payload, {"--authority-json"}):
            # The literal and session were checked before routing. As with the
            # file form, the CLI still validates the selected contract.
            return ""
        return _issue_task_start_attestation(root, payload, managed_hook_abi)

    if state_status == "ACTIVE":
        if operation in {"init", "rollback", "task-recover-state"}:
            return _permission_deny("THALIRIS_TASK_AUTHORITY_REPLACEMENT_REQUIRES_CONTROLLER_DECISION")
        if operation == "uninstall":
            return _permission_deny("THALIRIS_ACTIVE_TASK_CONTROL_REQUIRES_CONTROLLER_DECISION: project integration cannot be uninstalled during an active task.")
        if operation == "codex-bootstrap":
            if anchor is not None:
                return ""
            return _issue_bootstrap_observation(root, _task_id, payload, managed_hook_abi)
        if operation in {"codex-install", "codex-uninstall"} and _trusted_host_maintenance_route(payload):
            _best_effort_record(_record_controller_guard_event, root, payload, f"HOST_{operation}", "allowed")
            return ""
        if operation == "task-abandon":
            return _issue_task_abandon_attestation(root, payload, managed_hook_abi)
        try:
            owner = active_controller_owner(root, _task_id)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            owner = None
        if anchor is None and (owner is None or owner != _session_id_hash(payload)):
            if normalized in {"list_agents", "wait_agent"} or operation in {
                "doctor", "milestone-check", "memory-status", "task-status", "task-get",
                "artifact-get", "catalog", "document-get", "version",
                "identity-status", "identity-get", "identity-trace",
            }:
                return ""
            if _managed_control_dependency(payload, root):
                return _permission_deny("THALIRIS_ACTIVE_OWNER_REQUIRED: ACTIVE control requires the owning Hook session; use direct codex-bootstrap for recovery evidence.")
            return ""
        if normalized == "followup_task" and (child := _managed_handoff_target(root, payload)):
            # followup_task asks the native child to run another turn. A new
            # turn never inherits the old handoff, so refuse it before it
            # becomes an after-the-fact identity conflict.
            _best_effort_record(_record_controller_guard_event, root, payload, "CHILD_FOLLOWUP", "blocked")
            hint = " For a live child, send supplemental evidence with send_message." if _can_supplement(child) else ""
            return _permission_deny(
                "THALIRIS_FOLLOWUP_NEW_TURN: a new native turn cannot inherit this child's handoff."
                ' Put the selected evidence in a new handoff and spawn a fresh named-role child with fork_turns="none".' + hint)
        if normalized in {"send_message", "send_input"} and _active_child_communication(root, payload):
            return ""
        if operation == "task-verify" and payload.get("readonly") is True:
            # A bound readonly role verifies through its own exact handoff, never as the Controller.
            return _permission_deny("THALIRIS_READONLY_ACTOR: Controller verification is unavailable to a readonly actor")
        if operation is None and normalized in _CONTROLLER_EXECUTION_TOOL_NAMES:
            hidden = _compound_identity_operation(payload)
            if hidden is not None:
                return _permission_deny(
                    f"THALIRIS_CONTROLLER_IDENTITY_NOT_INJECTED: the Thaliris PreToolUse hook cannot attach the Controller"
                    f" identity to {hidden} inside this compound command. Use {STANDALONE_RUNNER_FORM}; no other"
                    " separator, redirection or second command.")
        # Only the new close paths need the same owner binding as recovery.
        owner_close = operation in _OWNER_CLOSE_FLAGS and _owner_close(operation, _context_invocation(payload)[1])
        if operation in IDENTITY_INJECTED_OPERATIONS or owner_close:
            if owner_close and (owner is None or owner != _session_id_hash(payload)):
                return _permission_deny("THALIRIS_CONTROLLER_NOT_OWNER: this close request requires the owning Controller.")
            if operation in RECOVERY_CONTROLLER_OPERATIONS and (owner is None or owner != _session_id_hash(payload)):
                return _permission_deny("THALIRIS_CONTROLLER_NOT_OWNER: recovery evidence requires the owning Controller.")
            if operation == "task-observe" and payload.get("readonly") is True:
                # Readonly children have their separate exact handoff append
                # path. That exception cannot become a Controller-local grant.
                return _permission_deny("THALIRIS_READONLY_ACTOR: Controller local/import writes are unavailable to a readonly actor")
            # Existing session association, not an authority or bearer token.
            # CLI preselection and Controller-local facts compare the owner;
            # legacy registration/import keeps its existing authority behavior.
            supplied = _direct_context_option_values(payload, {"--controller-session-id-hash"})
            session_hash = _session_id_hash(payload)
            if session_hash is None or supplied and supplied != [session_hash]:
                return _permission_deny(
                    "THALIRIS_EVIDENCE_DISPATCH_CONFLICT: Controller session association differs from the Hook actor."
                    " Omit --controller-session-id-hash: the Hook supplies this session's current value. A copied value"
                    " from another session or an earlier thread is not current.")
            additions = [] if supplied else ["--controller-session-id-hash " + session_hash]
            if (operation in _CHILD_LEDGER_APPENDS | RECOVERY_CONTROLLER_OPERATIONS and owner == session_hash
                    and not _direct_context_option_values(payload, {"--task-id", "--session-id"})):
                additions.append("--task-id " + _task_id)
            if additions:
                return _updated_command_output(payload, " ".join(additions))
        if normalized in _FRESH_CHILD_REUSE_TOOL_NAMES and _managed_collaboration_target(root, payload) or normalized == "Agent":
            _best_effort_record(_record_controller_guard_event, root, payload, "CHILD_REUSE", "blocked")
            return _permission_deny("THALIRIS_FRESH_ROLE_SESSION_REQUIRED: continue work with a new named-role spawn_agent(fork_turns=\"none\") handoff.")
        if normalized == "spawn_agent":
            if anchor is not None:
                denial = controller_dispatch_denial(anchor["contract"]["execution_mode"], _managed_spawn_role(payload))
                if denial:
                    return _permission_deny(denial)
            tool_input = _delegation_input(payload)
            if not _managed_spawn_requested(payload):
                if anchor is not None and anchor["contract"].get("execution_constraint") == "luna-only":
                    return _permission_deny("THALIRIS_EXECUTION_CONSTRAINT: luna-only requires an observable named execution binding.")
                return ""
            if not _explicit_fresh_spawn(tool_input):
                return _permission_deny(f"THALIRIS_ISOLATION_REQUIRED: spawn a fresh {_native_role_names()} session explicitly with fork_turns=\"none\" (V2) or fork_context=false (V1).")
            updated_input: list[dict[str, Any]] = []
            decision = _reserve_managed_spawn(root, payload, _task_id, updated_input=updated_input)
            if decision:
                return decision
            if updated_input:
                return _pre_tool_updated_input_output(updated_input[0])
            return ""
        if anchor is not None and anchor["contract"]["execution_mode"] in {"controller-direct", "single-agent"}:
            if operation in {"task-start", "init", "rollback", "task-recover-state"}:
                return _permission_deny("THALIRIS_TASK_AUTHORITY_REPLACEMENT_REQUIRES_CONTROLLER_DECISION")
            return ""
        if normalized in _ROOT_MANAGED_TOOL_NAMES or tool in _ROOT_CODEX_APP_CONTROL_TOOLS:
            _best_effort_record(_record_controller_guard_event, root, payload, normalized, "allowed")
            return ""
        if operation in _ACTIVE_ROOT_CONTEXT_OPERATIONS:
            _best_effort_record(_record_controller_guard_event, root, payload, f"CONTEXT_{operation}", "allowed")
            return ""
        # Delegation is the default semantic routing guidance, not a native
        # tool allowlist. Explicit control, readonly and fence guards above
        # still apply to diagnostics, Git, reads and source repair alike.
        return ""

    # NO_TASK is transparent: ordinary Codex workflows are not managed and
    # therefore do not inherit Thaliris spawn isolation requirements.
    if normalized == "spawn_agent":
        return _pre_admission_role_route(root, payload)
    return ""


def _permission_deny(reason: str) -> str:
    return json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }, ensure_ascii=False, separators=(",", ":"))


def _pre_tool_updated_input_output(updated: dict[str, Any]) -> str:
    """Return the authorized native argument supplement for PreToolUse."""
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "updatedInput": updated,
    }}, ensure_ascii=False, separators=(",", ":"))


def _ordinary_native_role_routing(
    root: Path,
    payload: dict[str, Any],
    *,
    enabled: bool = True,
    work: str | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Select defaults for an exact ordinary Thaliris profile without admission.

    The result only describes a native argument update or a target compatibility
    refusal. Callers remain responsible for running their existing isolation,
    readonly, fence, role, task-control, and authority guards first. In
    particular, this helper never creates a reservation or lifecycle binding.
    """
    native_type = _native_spawn_agent_type(payload)
    role = _native_agent_roles().get(native_type) if native_type is not None else None
    binding = roles.get_codex_binding(role) if role is not None else None
    if (
        not enabled
        or role not in roles.ROLE_MODEL_ROUTING_DEFAULTS
        or binding is None
        or native_type != binding.native_profile
    ):
        return "", None

    tool_input = _delegation_input(payload)
    model = tool_input.get("model")
    reasoning_effort = tool_input.get("reasoning_effort")
    if any(
        value is not None and (not isinstance(value, str) or not value.strip())
        for value in (model, reasoning_effort)
    ):
        return _permission_deny(
            "THALIRIS_ROLE_MODEL_ARGUMENT_INVALID: model and reasoning_effort must be non-empty strings when supplied."
        ), None

    routed_input = None
    default_model, default_effort = dispatch.defaults(role, work)
    if work in dispatch.GUARDED_WORK:
        for key in ("reasoning_effort", "model_reasoning_effort", "thinking"):
            effort = tool_input.get(key)
            conflict = dispatch.route_conflict(work, model or default_model, default_effort if effort is None else effort)
            if conflict:
                return _permission_deny(conflict), None
    if work in dispatch.GUARDED_WORK and model is not None and reasoning_effort is None:
        routed_input = {**tool_input, "reasoning_effort": default_effort}
    elif model is None and reasoning_effort is None:
        routed_input = dict(tool_input)
        routed_input["model"] = default_model
        routed_input["reasoning_effort"] = default_effort
    elif model is None:
        routed_input = dict(tool_input)
        routed_input["model"] = default_model

    from . import codex_adapter, profile_compatibility

    profile_decision = profile_compatibility.check(
        root,
        codex_adapter._codex_home(),
        native_type,
        routed_input or tool_input,
        cwd=payload.get("cwd"),
    )
    if profile_decision:
        return _permission_deny(profile_decision), None
    return "", routed_input


def _pre_admission_role_route(root: Path, payload: dict[str, Any]) -> str:
    """Apply native role defaults where no managed reservation is created."""
    if _managed_spawn_role(payload) in roles.EXTERNAL_RELAYS:
        return _permission_deny("XHOST_SELECTION_REQUIRED: use a managed task and next_dispatch.external.")
    decision, routed_input = _ordinary_native_role_routing(root, payload)
    if decision:
        return decision
    if routed_input is not None and (
        isinstance(payload.get("tool_input"), dict) or isinstance(payload.get("input"), dict)
    ):
        return _pre_tool_updated_input_output(routed_input)
    return ""


def _controller_actor_assurance(payload: dict[str, Any]) -> str:
    """Observe known delegation, without authorizing persistent task intent.

    ThreadSpawn supplies agent_id/type positively. Built-in Review shares the
    owner's session_id but omits those fields. No user input, inherited env,
    PID, process ancestry, SessionSource string, or absent field repairs this.
    """
    return "CHILD" if payload.get("agent_id") is not None or payload.get("agent_type") is not None else "UNKNOWN"


def _foreign_session(root: Path, payload: dict[str, Any]) -> str | None:
    """Name the environment marker of an unmanaged foreign session, or None.

    A session started by another agent (``AGENT_BRIDGE_DEPTH`` > 0 or
    ``THALIRIS_FOREIGN_CHILD=1`` in the Host process environment the hook inherits)
    is UNKNOWN and not a Controller. The environment only lowers authority: it
    mints nothing. A valid, live Thaliris child binding is the one exception, so
    a bound role session is judged by its own binding.
    """
    marked = foreign_session.marker()
    if marked is None:
        return None
    try:
        if payload.get("agent_id") is not None and _bound_managed_child(root, payload):
            return None
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        pass
    return marked


def _foreign_pre_tool_decision(root: Path, payload: dict[str, Any]) -> str | None:
    """Foreign-session PreToolUse policy: None continues, a string is the final output.

    Refuses authority-establishing or authority-using runner commands and managed
    Thaliris spawns. Read-only status, diagnostics and ordinary work are untouched.
    """
    marked = _foreign_session(root, payload)
    if marked is None:
        return None
    tool = payload.get("tool_name") or payload.get("tool")
    normalized = _tool_basename(tool) if isinstance(tool, str) else ""
    if normalized in _CONTROLLER_EXECUTION_TOOL_NAMES:
        operation = _context_operation(payload)
        if operation == "codex-bootstrap":
            # The runner answers a foreign session with a short note, never guidance.
            return ""
        if operation in foreign_session.DENIED_COMMANDS or operation in RECOVERY_CONTROLLER_OPERATIONS:
            return _permission_deny(foreign_session.command_denial(f"thaliris {operation}"))
        command = _bash_command(payload)
        hidden = foreign_session.mentions_denied_command(command) if command is not None else None
        if hidden is not None:
            return _permission_deny(foreign_session.command_denial(f"thaliris {hidden}"))
    if normalized in {"spawn_agent", "Agent"} and (
            _managed_spawn_requested(payload) or _native_spawn_agent_type(payload) in _native_agent_roles()):
        return _permission_deny("THALIRIS_FOREIGN_SESSION: an unmanaged foreign session (started by another agent) "
                                "cannot spawn managed Thaliris children; it is UNKNOWN and holds no Controller standing.")
    return None


def _mcp_child_denial(root: Path, payload: dict[str, Any], tool: str) -> str:
    """Refuse MCP tools that let a Thaliris child escape its role.

    Covers a bound or registered role session, a native agent typed as a Thaliris
    role, and any subagent of a foreign session. A generic native subagent of an
    ordinary session and the Controller are unaffected. Spawn-class tools are
    refused for every covered child; a read-only or unverified role may call
    read-class tools only. ``writes`` comes from the live binding, never from a
    claimed agent_type.
    """
    declared = _native_agent_roles().get(_native_spawn_agent_type({"tool_input": payload}))
    record = None
    try:
        task_id = _active_task_id(root)
        if task_id is not None:
            state = _load_lifecycle(_lifecycle_path(root, task_id), task_id)
            record = _bound_child_record(state, payload) or _ordinary_child_record(root, state, payload)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        record = None
    if record is None and declared is None and _foreign_session(root, payload) is None:
        return ""
    binding = roles.get_codex_binding(record["role"]) if record is not None else None
    writes: bool | None = binding.repo_write_allowed if binding is not None else None
    if payload.get("readonly") is True or record is not None and record.get("parallel_readonly") is True:
        writes = False
    reason = foreign_session.mcp_denial(tool, writes)
    return _permission_deny(reason) if reason else ""


def _session_fence_path(root: Path) -> Path:
    return core._safe_without_final_symlink(root, f".context/audit/abandoned/{_task_key(core.selected_task(root))}/session-fence.json")


def _read_session_fence(root: Path) -> set[str]:
    path = _session_fence_path(root)
    if not path.is_file():
        return set()
    value = json.loads(path.read_text(encoding="utf-8"))
    hashes = value.get("session_id_hashes") if isinstance(value, dict) and value.get("version") == 1 else None
    if not isinstance(hashes, list) or any(not isinstance(item, str) or re.fullmatch(r"[0-9a-f]{64}", item) is None for item in hashes):
        raise ValueError("invalid abandoned session fence")
    return set(hashes)


def _session_fenced(root: Path, session_hash: str | None) -> bool:
    return session_hash is not None and session_hash in _read_session_fence(root)


def _abandoned_child_fence_path(root: Path) -> Path:
    return core._safe_without_final_symlink(root, f".context/audit/abandoned/{_task_key(core.selected_task(root))}/abandoned-child-fence.json")


def _read_abandoned_child_fence(root: Path) -> list[dict[str, str]]:
    path = _abandoned_child_fence_path(root)
    if not path.is_file():
        return []
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("children"), list):
        raise ValueError("invalid abandoned child fence")
    children = value["children"]
    if any(not isinstance(child, dict) or set(child) != {"agent_id_hash", "session_id_hash", "turn_id_hash"}
           or any(not isinstance(item, str) or re.fullmatch(r"[0-9a-f]{64}", item) is None for item in child.values())
           for child in children):
        raise ValueError("invalid abandoned child fence")
    return children


def _read_abandoned_owner_hashes(root: Path) -> set[str]:
    path = _abandoned_child_fence_path(root)
    if not path.is_file():
        return set()
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("version") != 1:
        raise ValueError("invalid abandoned owner fence")
    owners = value.get("owner_session_id_hashes", [])
    if not isinstance(owners, list) or any(not isinstance(item, str) or re.fullmatch(r"[0-9a-f]{64}", item) is None for item in owners):
        raise ValueError("invalid abandoned owner fence")
    return set(owners)


def _read_abandoned_spawn_provenance(root: Path) -> tuple[set[str], list[dict[str, Any]]]:
    """Read exact old reservations; absent legacy provenance remains unknown."""
    path = _abandoned_child_fence_path(root)
    if not path.is_file():
        return set(), []
    value = json.loads(path.read_text(encoding="utf-8"))
    complete = value.get("owner_spawn_provenance_complete", [])
    records = value.get("owner_spawn_provenance", [])
    if not isinstance(complete, list) or not isinstance(records, list):
        raise ValueError("invalid abandoned spawn provenance")
    if any(not isinstance(item, str) or re.fullmatch(r"[0-9a-f]{64}", item) is None for item in complete):
        raise ValueError("invalid abandoned spawn provenance")
    required = {"session_id_hash", "turn_id_hash", "payload_hash", "agent_type", "parent_agent_id_hash"}
    if any(not isinstance(item, dict) or set(item) != required or
           not isinstance(item["session_id_hash"], str) or
           re.fullmatch(r"[0-9a-f]{64}", item["session_id_hash"]) is None or
           any(value is not None and (not isinstance(value, str) or not value)
               for key, value in item.items() if key != "session_id_hash")
           for item in records):
        raise ValueError("invalid abandoned spawn provenance")
    return set(complete), records


def _matches_abandoned_spawn(root: Path, payload: dict[str, Any]) -> bool:
    session = _session_id_hash(payload)
    if session not in _read_abandoned_owner_hashes(root):
        return False
    complete, records = _read_abandoned_spawn_provenance(root)
    if session not in complete:
        return True
    text = _delegation_text(_delegation_input(payload))
    if not isinstance(text, str):
        return True
    current = {
        "turn_id_hash": _turn_id_hash(payload),
        "payload_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "agent_type": _native_spawn_agent_type(payload),
        "parent_agent_id_hash": _identity_hash(payload.get("agent_id")),
    }
    return any(item["session_id_hash"] == session and
               all(item[key] is None or item[key] == current[key] for key in current)
               for item in records)


def _read_abandoned_agent_hashes(root: Path) -> set[str]:
    path = _abandoned_child_fence_path(root)
    if not path.is_file():
        return set()
    value = json.loads(path.read_text(encoding="utf-8"))
    agents = value.get("agent_id_hashes", []) if isinstance(value, dict) and value.get("version") == 1 else None
    if not isinstance(agents, list) or any(not isinstance(item, str) or re.fullmatch(r"[0-9a-f]{64}", item) is None for item in agents):
        raise ValueError("invalid abandoned agent fence")
    return set(agents)


def _offline_administration_requested(payload: dict[str, Any]) -> bool:
    command = _bash_command(payload)
    if command is None:
        return False
    # Recognize invocation, not a source read, patch, grep, or test mentioning
    # the runner. Shared OS shell access is governance, not privilege isolation.
    return re.search(
        r'''(?ix)(?:^|[;&|])\s*&?\s*["']?(?:[^\s"';|&]*[\\/])?
        (?:python[0-9.]*(?:\.exe)?|py(?:\.exe)?)["']?\s+
        (?:-(?:I|B)\s+)*
        (?:["']?[^\r\n]*thaliris_offline_recovery\.py\b|-m\s+thaliris\.offline_recovery\b)''', command
    ) is not None or _context_operation(payload) == "task-recover-external"


def _abandoned_child_fenced(root: Path, payload: dict[str, Any]) -> bool:
    identity = {
        "agent_id_hash": _identity_hash(payload.get("agent_id")),
        "session_id_hash": _session_id_hash(payload),
        "turn_id_hash": _turn_id_hash(payload),
    }
    return identity["agent_id_hash"] in _read_abandoned_agent_hashes(root) or (all(identity.values()) and identity in _read_abandoned_child_fence(root))


def _dispatch_status(response: object) -> str:
    rejected = {"error", "failed", "failure", "rejected"}
    accepted = {"ok", "success", "completed"}
    if isinstance(response, str):
        return "REJECTED" if response.strip().lower() in rejected else "UNKNOWN"
    if not isinstance(response, dict):
        return "UNKNOWN"
    status = response.get("status")
    normalized = status.strip().lower() if isinstance(status, str) else None
    explicit_failure = any(
        response.get(key) is True or response.get(key) not in (None, False, "")
        for key in ("isError", "failed", "error")
    )
    if explicit_failure or normalized in rejected:
        return "REJECTED"
    nested = response.get("result")
    nested_status = _dispatch_status(nested) if isinstance(nested, (dict, str)) else "UNKNOWN"
    if nested_status != "UNKNOWN":
        return nested_status
    if response.get("isError") is False or response.get("success") is True or normalized in accepted:
        return "ACCEPTED"
    return "UNKNOWN"


def task_abandon(
    root: Path, task_id: str, revision: int, state_sha256: str,
    lifecycle_sha256: str, reason: str, recovery_session_hash: str,
    attestation_sha256: str,
) -> dict[str, object]:
    """Archive exact ACTIVE evidence before releasing the current task slot."""
    root = core._repo_root(root)
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 4096 or any(ord(c) < 32 and c not in "\n\t" for c in reason):
        raise ValueError("task-abandon requires a bounded explicit reason")
    if type(revision) is not int or revision < 1:
        raise ValueError("invalid expected task revision")
    for value in (state_sha256, recovery_session_hash, attestation_sha256):
        if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
            raise ValueError("invalid recovery identity or SHA-256")
    if lifecycle_sha256 != "ABSENT" and (not isinstance(lifecycle_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", lifecycle_sha256) is None):
        raise ValueError("invalid lifecycle identity or SHA-256")
    try:
        uuid.UUID(task_id)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("invalid expected task id") from exc

    with task_authority._lock(root):
        state_path = core._state_path(root, task_id)
        try:
            state_raw = state_path.read_bytes()
        except FileNotFoundError as exc:
            raise ValueError("task-abandon task identity changed or is absent") from exc
        if len(state_raw) > 512 * 1024:
            raise ValueError("task state exceeds 512 KiB")
        state = core._validate_state(root, json.loads(state_raw.decode("utf-8")))
        if state["status"] != "ACTIVE" or state["task_id"] != task_id or state["revision"] != revision:
            raise ValueError("task-abandon task identity or revision changed")
        if hashlib.sha256(state_raw).hexdigest() != state_sha256:
            raise ValueError("task-abandon state bytes changed")

        lifecycle_path = _lifecycle_path(root, task_id)
        lifecycle_present = lifecycle_path.is_file()
        if lifecycle_present != (lifecycle_sha256 != "ABSENT"):
            raise ValueError("task-abandon lifecycle presence changed")
        lifecycle_raw = lifecycle_path.read_bytes() if lifecycle_present else None
        if lifecycle_raw is not None and hashlib.sha256(lifecycle_raw).hexdigest() != lifecycle_sha256:
            raise ValueError("task-abandon lifecycle bytes changed")
        lifecycle_state = _load_lifecycle(lifecycle_path, task_id) if lifecycle_present else {}
        reservations = _pending_reservations(lifecycle_state)
        owner_hash = lifecycle_state.get("owner_session_id_hash")
        owner_provenance = "TASK_START" if owner_hash is not None else "UNKNOWN"
        if owner_hash is None and _pending_controller_owner(lifecycle_state) is not None:
            owner_hash = _pending_controller_owner(lifecycle_state)
            owner_provenance = "DEPTH_ONE_PENDING_RESERVATION"
        if owner_hash is not None and (not isinstance(owner_hash, str) or re.fullmatch(r"[0-9a-f]{64}", owner_hash) is None):
            raise ValueError("invalid lifecycle Controller owner")
        owner_abort = owner_hash == recovery_session_hash
        # A reservation with no SubagentStart has no native child identity to
        # fence. The owner must first recover it using trusted terminal proof.
        # Abandoning management preserves the unknown dispatch in the archive;
        # it does not claim the native process stopped.

        fence_sources: dict[str, list[str]] = {}
        def add_fence(candidate: object, source: str) -> None:
            if isinstance(candidate, str) and re.fullmatch(r"[0-9a-f]{64}", candidate):
                fence_sources.setdefault(candidate, []).append(source)
        add_fence(owner_hash, "owner:" + owner_provenance)
        for index, pending in enumerate(reservations):
            add_fence(pending.get("session_id_hash"),
                      "pending_authorized_spawn" if index == 0 else f"pending_authorized_spawns[{index - 1}]")
        for index, child in enumerate(lifecycle_state.get("children", [])):
            if isinstance(child, dict):
                add_fence(child.get("session_id_hash"), f"children[{index}]")
        add_fence(lifecycle_state.get("session_id_hash"), "top_level_telemetry")
        if not owner_abort and recovery_session_hash in fence_sources:
            raise ValueError("task-abandon recovery session has old task activity evidence")
        child_fence = _read_abandoned_child_fence(root)
        owner_fence = _read_abandoned_owner_hashes(root)
        provenance_complete, spawn_provenance = _read_abandoned_spawn_provenance(root)
        if owner_abort:
            previously_fenced = recovery_session_hash in owner_fence
            owner_fence.add(recovery_session_hash)
            if not previously_fenced:
                provenance_complete.add(recovery_session_hash)
            for child in lifecycle_state.get("children", []):
                if isinstance(child, dict) and child.get("managed") is True and child.get("session_id_hash") == recovery_session_hash:
                    spawn_provenance.append({
                        "session_id_hash": recovery_session_hash,
                        "turn_id_hash": child.get("spawn_turn_id_hash"),
                        "payload_hash": child.get("payload_hash"),
                        "agent_type": child.get("agent_type"),
                        "parent_agent_id_hash": child.get("parent_agent_id_hash"),
                    })
        old_child_count = 0
        for child in lifecycle_state.get("children", []):
            if not isinstance(child, dict) or child.get("managed") is not True:
                continue
            identity = {key: child.get(key) for key in ("agent_id_hash", "session_id_hash", "turn_id_hash")}
            if any(not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None for value in identity.values()):
                if owner_abort:
                    raise ValueError("owner task-abandon cannot fence an old managed child identity")
                continue
            old_child_count += 1
            if identity not in child_fence:
                child_fence.append(identity)

        archive = root / ".context" / "audit" / "abandoned" / f"{_task_key(task_id)}-{uuid.uuid4().hex}"
        archive.mkdir(parents=True, exist_ok=False)
        core._atomic_write(archive / "state.json", state_raw)
        if lifecycle_raw is not None:
            core._atomic_write(archive / "lifecycle.json", lifecycle_raw)
        manifest = {
            "version": 1,
            "status": "ABANDONED",
            "lifecycle_status": "RECOVERED_INCOMPLETE",
            "task_id": task_id,
            "revision": revision,
            "state_sha256": state_sha256,
            "lifecycle_sha256": lifecycle_sha256,
            "lifecycle_presence": "PRESENT" if lifecycle_present else "ABSENT",
            "reason": reason,
            "old_controller_session_id_hash": owner_hash or "UNKNOWN",
            "old_controller_owner_provenance": owner_provenance,
            "fenced_old_session_provenance": fence_sources,
            "recovery_mode": "OWNER_ABORT" if owner_abort else "FOREIGN_TAKEOVER",
            "owner_session_retained": owner_abort,
            "fenced_old_child_identities": old_child_count,
            "recovery_session_id_hash": recovery_session_hash,
            "recovery_attestation_sha256": attestation_sha256,
            "managed_hook_spec_hash": managed_hook_spec_hash(),
            "adapter_protocol_version": CODEX_ADAPTER_PROTOCOL_VERSION,
            "recovered_at_ns": time.time_ns(),
        }
        core._atomic_write(archive / "manifest.json", (json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8"))
        if (archive / "state.json").read_bytes() != state_raw or (archive / "lifecycle.json").is_file() != lifecycle_present or (lifecycle_raw is not None and (archive / "lifecycle.json").read_bytes() != lifecycle_raw):
            raise ValueError("task-abandon archive verification failed")
        fence = _read_session_fence(root) | (set(fence_sources) - {recovery_session_hash} if owner_abort else set(fence_sources))
        _write_capture(_session_fence_path(root), {"version": 1, "session_id_hashes": sorted(fence)})
        if _read_session_fence(root) != fence:
            raise ValueError("task-abandon session fence verification failed")
        _write_capture(_abandoned_child_fence_path(root), {"version": 1, "children": child_fence, "agent_id_hashes": sorted(_read_abandoned_agent_hashes(root)), "owner_session_id_hashes": sorted(owner_fence), "owner_spawn_provenance_complete": sorted(provenance_complete), "owner_spawn_provenance": spawn_provenance})
        if (_read_abandoned_child_fence(root) != child_fence or _read_abandoned_owner_hashes(root) != owner_fence
                or _read_abandoned_spawn_provenance(root) != (provenance_complete, spawn_provenance)):
            raise ValueError("task-abandon child fence verification failed")
        state_path.unlink()
        task_authority.checkpoint(root)
        from . import xhost
        for launch in lifecycle_state.get(xhost.DIRECT_RUNS, {}).values():
            xhost.signal_cancel(launch)
    return {"ok": True, "status": "ABANDONED", "task_id": task_id, "revision": revision, "archive": str(archive.relative_to(root)).replace("\\", "/"), "lifecycle_status": "RECOVERED_INCOMPLETE"}
