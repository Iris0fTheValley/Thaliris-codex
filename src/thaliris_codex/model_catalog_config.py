"""Exact catalog surgery and receipt-owned, Host-global catalog configuration.

Refresh is an explicit maintenance operation, never a runtime hook or service.
The exporter must exclude this override and establish freshness independently.
"""
from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path
import re
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone

from . import catalog_instruction_bytes, wait_guidance_config as field

KEY = "model_catalog_json"
RECORD_KEY = "native_model_catalog"
NAME = "thaliris-model-catalog.json"
MARKER = "# thaliris:model-catalog\n"
TARGET = "- Avoid performing blocking sleep or wait calls longer than 60 seconds, as they may prevent you from communicating with the user for their duration."
_COMMENTARY_HEADING = "## Intermediate commentary"
_TOOL_PREAMBLE = "If the user's request requires calling tools, start with a message in the `commentary` channel. "
_COMMUNICATION = "Prefer sending consistent, frequent communication to the user during your turn. "
_LONG_WAIT = (
    "When the user asks you to wait or monitor through completion or if it's needed for a longer horizon task, "
    "you can sleep for as long as is required (generally 60 seconds by default) between checks."
)
_CADENCE = ", and should not be left without a commentary update for more than 60 seconds during ongoing work"
_DEFAULT_INTERVAL = " (generally 60 seconds by default)"
_COMMENTARY_CLAUSES = {
    _TOOL_PREAMBLE + "The user appreciates consistent, frequent communication during your turn" + _CADENCE + ".": _CADENCE,
    _TOOL_PREAMBLE + _COMMUNICATION + _LONG_WAIT: _DEFAULT_INTERVAL,
    _TOOL_PREAMBLE + _COMMUNICATION + "You don’t need to send updates while nothing has changed. " + _LONG_WAIT: _DEFAULT_INTERVAL,
}
_CLI_VERSION_PATTERN = re.compile(
    r"^codex-cli (0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-(?:0|[1-9]\d*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9]\d*|[0-9A-Za-z-]*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)
_MULTILINE_PREVIOUS = (
    "- For multiline PR descriptions, issue bodies, and comments, prefer a structured tool argument. "
    "When using gh, write the exact text to a temporary file and pass it with --body-file. "
    "Preserve actual newlines and intentional literal escapes."
)
_ESCAPING_PREVIOUS = (
    "- Exercise caution when escaping text for exec_command calls - backticks and \x60$()\x60 "
    "passed to the \x60cmd\x60 argument will still execute. DO NOT use escape sequences that risk "
    "accidental exposure of sensitive data in tool call outputs."
)
_NEXT = (
    "- When declaring env vars or script variables, always avoid common system options. "
    "Never repurpose \x60$HOME\x60, \x60$home\x60, or \x60$CODEX_HOME\x60. "
    "Instead, use a task-specific variable name."
)
_MODEL_PROFILES = {
    "online": {
        "matched": frozenset({
            "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra",
            "gpt-6-astra", "gpt-6.1-sol", "gpt-6-sol", "gpt-6-luna",
            "gpt-reserve", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna",
            "codex-auto-review",
        }),
        "absent": frozenset({"gpt-5.5"}),
    },
    "bundled": {
        "matched": frozenset({
            "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra",
            "gpt-6-astra", "gpt-6.1-sol", "gpt-6-sol", "gpt-6-luna",
            "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna",
            "gpt-daybreak-blue-latest", "gpt-daybreak-red-latest",
            "codex-auto-review",
        }),
        "absent": frozenset({"gpt-5.5"}),
    },
}
# The fresh online Astra 6.3 export supplies the same target-free text in both
# instruction fields. Pin that text before allowing the model through unchanged.
_PINNED_ABSENT = {
    "online": {
        "gpt-6.3-astra": "6e6fec53f844610a8e2283eb363f6796ac96ae04a6ac9cdbaab04edc1b968655",
    },
}
_KNOWN_TARGET_CONTEXT = {
    "gpt-6.2-sol": (_MULTILINE_PREVIOUS, _NEXT),
    "gpt-6.2-astra": (_MULTILINE_PREVIOUS, _NEXT),
    "gpt-6.1-terra": (_MULTILINE_PREVIOUS, _NEXT),
    "gpt-6-astra": (_MULTILINE_PREVIOUS, _NEXT),
    "gpt-6.1-sol": (_MULTILINE_PREVIOUS, _NEXT),
    "gpt-6-sol": (_MULTILINE_PREVIOUS, _NEXT),
    "gpt-6-luna": (_MULTILINE_PREVIOUS, _NEXT),
    "gpt-reserve": (_ESCAPING_PREVIOUS, _NEXT),
    "gpt-5.6-sol": (_ESCAPING_PREVIOUS, _NEXT),
    "gpt-5.6-terra": (_ESCAPING_PREVIOUS, _NEXT),
    "gpt-5.6-luna": (_ESCAPING_PREVIOUS, _NEXT),
    "gpt-daybreak-blue-latest": (_ESCAPING_PREVIOUS, _NEXT),
    "gpt-daybreak-red-latest": (_ESCAPING_PREVIOUS, _NEXT),
    "codex-auto-review": (_ESCAPING_PREVIOUS, _NEXT),
}


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def reuse_contract(source: str, evidence: dict) -> dict | None:
    """Bind reuse to the actual executable and this transformation contract."""
    cli_sha = evidence.get("cli_sha256")
    if not isinstance(cli_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", cli_sha):
        return None
    try:
        implementation = [inspect.getsource(fn) for fn in (patch_catalog, _instruction_spans, catalog_instruction_bytes)]
    except (OSError, TypeError):
        return None
    transformation = {"format": "scoped-instruction-spans-v2", "target": TARGET,
                      "commentary_heading": _COMMENTARY_HEADING, "commentary_clauses": _COMMENTARY_CLAUSES,
                      "contexts": _KNOWN_TARGET_CONTEXT,
                      "implementation": implementation}
    profile = _MODEL_PROFILES[source]
    roster = {key: sorted(value) for key, value in profile.items()}
    roster["pinned_absent"] = _PINNED_ABSENT.get(source, {})
    return {"format": "thaliris-catalog-reuse-v1", "cli_sha256": cli_sha,
            "transformation_sha256": digest(json.dumps(transformation, sort_keys=True).encode()),
            "roster_sha256": digest(json.dumps(roster, sort_keys=True).encode())}


def _executable() -> str | None:
    from .config_capability import resolve_executable
    return resolve_executable()


def _version_provenance(executable: str) -> str:
    """Record the reported version line; an absent or odd line is UNKNOWN, not a block."""
    result = subprocess.run([executable, "--version"], capture_output=True, timeout=10, check=False)
    version = result.stdout.decode("utf-8", "replace").strip()
    if result.returncode or not version or len(version) > 200 or "\n" in version:
        return "UNKNOWN"
    return version


def current_cli_identity() -> dict | None:
    """Observe direct executable bytes; launcher scripts cannot prove a binary.

    The binary SHA-256 is the identity. The version line is provenance only.
    """
    from .config_capability import LAUNCHER_SUFFIXES
    executable = _executable()
    if executable is None:
        return None
    path = Path(executable)
    if path.suffix.lower() in LAUNCHER_SUFFIXES:
        return None
    try:
        binary = path.read_bytes()
        if binary.startswith(b"#!"):
            return None
        identity = digest(binary)
        version = _version_provenance(executable)
        if digest(path.read_bytes()) != identity:
            return None
        return {"cli_version": version, "cli_sha256": identity}
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def compatible_owned_source(record: dict, source: str) -> bool:
    if record.get("reuse_contract", {}).get("format") != "thaliris-catalog-reuse-v1":
        return False
    identity = current_cli_identity()
    proof = reuse_contract(source, identity) if identity is not None else None
    return (identity is not None and record["source"]["kind"] == source
            and record["source"]["cli_version"] == identity["cli_version"]
            and proof is not None and record["reuse_contract"] == proof)


def cache_client_version(cli_version: str) -> str | None:
    """Return the cache's whole CLI version, which omits prerelease labels."""
    match = _CLI_VERSION_PATTERN.fullmatch(cli_version.strip())
    return ".".join(match.group(index) for index in (1, 2, 3)) if match else None


def status(name: str, *, changed: bool = False, **facts) -> dict:
    return {"status": name, "changed": changed, "key_path": KEY,
            "scope": "Host-global model catalog", "effective_session_status": "UNKNOWN",
            "online_freshness": "UNKNOWN", **facts}


def _instruction_spans(value, *, known_context, known_absent, require_target):
    """Identify the legacy whole line and the observed clauses in their official section."""
    lines = value.splitlines(keepends=True)
    occurrences = value.count(TARGET)
    if known_absent and occurrences:
        return [], "KNOWN_ABSENT_MODEL_CHANGED"
    if occurrences > 1:
        return [], "TARGET_MULTIPLE_MATCHES"
    if require_target and not known_absent and not occurrences:
        return [], "TARGET_ABSENT_UNEXPECTED"

    spans = []
    offset = 0
    section = ""
    fence = ""
    saw_target = saw_commentary = False
    for index, line in enumerate(lines):
        text = line.rstrip("\r\n")
        delimiter = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", text)
        if fence or delimiter:
            if not fence:
                fence = delimiter[1]
            elif delimiter and delimiter[1].startswith(fence) and not delimiter[2].strip():
                fence = ""
            offset += len(line)
            continue
        if text.startswith("#"):
            section = text
        if text == TARGET:
            if known_context:
                neighbors = (lines[index - 1].rstrip("\r\n") if index else None,
                             lines[index + 1].rstrip("\r\n") if index + 1 < len(lines) else None)
                if neighbors != known_context:
                    return [], "TARGET_LOCATION_CHANGED"
            saw_target = True
            spans.append((offset, offset + len(line)))
        elif section == _COMMENTARY_HEADING and (clause := _COMMENTARY_CLAUSES.get(text)):
            if known_absent:
                return [], "KNOWN_ABSENT_MODEL_CHANGED"
            if saw_commentary:
                return [], "TARGET_MULTIPLE_MATCHES"
            saw_commentary = True
            left = offset + text.index(clause)
            spans.append((left, left + len(clause)))
        offset += len(line)
    if occurrences and not saw_target:
        return [], "TARGET_CHANGED_OR_EMBEDDED"
    return spans, None


def patch_catalog(raw: bytes, *, cli_version: str | None = None,
                  source: str | None = None) -> tuple[bytes | None, dict]:
    """Remove observed wait policies only in catalog-supplied instruction fields.

    The source-specific model roster and adjacent target lines form the
    compatibility contract. CLI version strings are recorded as provenance,
    but the catalog itself determines whether the capability is present. New
    models are accepted only with one exact full-line target. Present known
    models must retain their observed target context or pinned target-free text.
    """
    try:
        catalog = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        return None, status("CATALOG_JSON_UNSUPPORTED", error=str(exc))
    if not isinstance(catalog, dict) or not isinstance(catalog.get("models"), list) or not catalog["models"]:
        return None, status("CATALOG_SCHEMA_UNSUPPORTED")
    count = 0
    profile = None
    if source is not None:
        profile = _MODEL_PROFILES.get(source)
        if profile is None:
            return None, status("CATALOG_PROFILE_UNKNOWN", cli_version=cli_version, source=source)
    elif cli_version is not None:
        return None, status("CATALOG_PROFILE_UNKNOWN", cli_version=cli_version, source=source)
    known_absent = profile["absent"] if profile else frozenset()
    known_matched = profile["matched"] if profile else frozenset()
    pinned_absent = _PINNED_ABSENT.get(source, {})
    seen_slugs: set[str] = set()
    template_statuses = {"EXACT_MATCH": 0, "KNOWN_ABSENT": 0}
    edits = {}
    base_count = 0
    for index, model in enumerate(catalog["models"]):
        if not isinstance(model, dict):
            return None, status("MODEL_SCHEMA_UNSUPPORTED")
        slug = model.get("slug")
        if not isinstance(slug, str) or not slug:
            return None, status("MODEL_IDENTITY_UNSUPPORTED")
        if slug in seen_slugs:
            return None, status("DUPLICATE_MODEL_IDENTITY", model_slug=slug)
        seen_slugs.add(slug)
        messages = model.get("model_messages")
        if messages is not None and not isinstance(messages, dict):
            return None, status("MODEL_TEMPLATE_UNSUPPORTED", model_slug=slug)
        template = (messages or {}).get("instructions_template")
        if template is not None and not isinstance(template, str):
            return None, status("MODEL_TEMPLATE_UNSUPPORTED", model_slug=slug)
        fields = [] if template is None else [(("model_messages", "instructions_template"), template)]
        if model.get("base_instructions") is not None:
            if not isinstance(model["base_instructions"], str):
                return None, status("MODEL_TEMPLATE_UNSUPPORTED", model_slug=slug, field="base_instructions")
            fields.append((("base_instructions",), model["base_instructions"]))
        if not fields:
            return None, status("MODEL_TEMPLATE_UNSUPPORTED", model_slug=slug)
        absent_digest = pinned_absent.get(slug)
        is_absent = slug in known_absent or absent_digest is not None
        if absent_digest is not None and len(fields) != 2:
            return None, status("KNOWN_ABSENT_MODEL_CHANGED", model_slug=slug)
        for path, value in fields:
            is_template = len(path) == 2
            spans, error = _instruction_spans(
                value, known_context=_KNOWN_TARGET_CONTEXT[slug] if slug in known_matched else None,
                known_absent=is_absent, require_target=is_template or template is None,
            )
            if error:
                return None, status(error, model_slug=slug, field=".".join(path))
            if absent_digest is not None and digest(value.encode("utf-8", errors="surrogatepass")) != absent_digest:
                return None, status("KNOWN_ABSENT_MODEL_CHANGED", model_slug=slug, field=".".join(path))
            if spans:
                edits[("models", index, *path)] = spans
                if not is_template:
                    base_count += 1
        if template is not None:
            template_statuses["KNOWN_ABSENT" if is_absent else "EXACT_MATCH"] += 1
            count += int(not is_absent)
    if not edits:
        return None, status("NO_COMPATIBLE_TARGETS")
    try:
        patched = catalog_instruction_bytes.remove_spans(raw, catalog, edits)
    except ValueError as exc:
        return None, status("CATALOG_SCHEMA_UNSUPPORTED", error=str(exc))
    return patched, status("COMPATIBLE", patched_templates=count, patched_base_instructions=base_count,
                           removed_spans=sum(map(len, edits.values())), template_statuses=template_statuses)


def fragment(home: Path, newline: str) -> str:
    return newline + MARKER.replace("\n", newline) + KEY + " = " + json.dumps(str((home / NAME).absolute())) + newline


def validate(record: object, home: Path | None = None) -> None:
    if record is None:
        return
    fields = {"path", "catalog_path", "prior", "fragment", "catalog_sha256", "source"}
    if not isinstance(record, dict) or set(record) not in (fields, fields | {"reuse_contract"}):
        raise ValueError("invalid model catalog ownership record")
    if record["prior"] != {"present": False} or not all(isinstance(record[k], str) for k in ("path", "catalog_path", "fragment", "catalog_sha256")):
        raise ValueError("invalid model catalog ownership fields")
    if not re.fullmatch(r"[0-9a-f]{64}", record["catalog_sha256"]):
        raise ValueError("invalid model catalog byte identity")
    catalog_path = Path(record["catalog_path"])
    expected_home = catalog_path.parent
    if catalog_path.name != NAME or not catalog_path.is_absolute() or record["path"] != str(expected_home / "config.toml"):
        raise ValueError("invalid model catalog ownership paths")
    if home is not None and expected_home != home.absolute():
        raise ValueError("model catalog ownership differs from CODEX_HOME")
    if record["fragment"] not in (fragment(expected_home, "\n"), fragment(expected_home, "\r\n")):
        raise ValueError("invalid model catalog owned fragment")
    source = record["source"]
    if not isinstance(source, dict) or source.get("kind") not in {"bundled", "online"} or not isinstance(source.get("cli_version"), str) or not re.fullmatch(r"[0-9a-f]{64}", source.get("upstream_sha256", "")):
        raise ValueError("invalid model catalog upstream provenance")
    if "reuse_contract" in record:
        proof = record["reuse_contract"]
        if not isinstance(proof, dict):
            raise ValueError("invalid model catalog reuse contract")
        # An unrecognized reuse schema grants no reuse. Exact byte ownership is
        # still independently valid and a real export can migrate its evidence.
        if proof.get("format") == "thaliris-catalog-reuse-v1" and (
                set(proof) != {"format", "cli_sha256", "transformation_sha256", "roster_sha256"}
                or any(not isinstance(proof.get(key), str) or not re.fullmatch(r"[0-9a-f]{64}", proof[key])
                       for key in ("cli_sha256", "transformation_sha256", "roster_sha256"))
                or proof["cli_sha256"] != source.get("cli_sha256")):
            raise ValueError("invalid model catalog reuse contract")


def matches(raw: bytes, config: dict, record: dict) -> bool:
    frag = record["fragment"].encode()
    if config.get(KEY) != record["catalog_path"] or raw.count(frag) != 1:
        return False
    import tomllib
    return KEY not in tomllib.loads(raw.replace(frag, b"", 1).decode())


def read_catalog(home: Path) -> bytes | None:
    from .host_maintenance import safe
    path = home / NAME
    safe(path)
    return path.read_bytes() if path.exists() else None


def read(home: Path) -> tuple[bytes, dict]:
    from .host_maintenance import safe
    import tomllib
    path = home / "config.toml"
    safe(path)
    raw = path.read_bytes() if path.exists() else b""
    return raw, tomllib.loads(raw.decode("utf-8"))


def export_upstream(home: Path, *, source: str = "online", timeout: float = 90) -> tuple[bytes, dict]:
    """Export from the CLI, never this installation's patched catalog.

    Some CLI releases swallow refresh errors. A newly created isolated cache,
    consistent with stdout, is required as network evidence. Its own
    ``client_version`` is the cache key; a parsed CLI version only corroborates
    it, and an absent or unparseable version line is provenance UNKNOWN.
    No cache and no original managed catalog enters the disposable CODEX_HOME.
    Provider/auth config is preserved; unsupported credential stores stay unknown.
    """
    from .host_maintenance import safe
    executable = _executable()
    if executable is None:
        raise ValueError("VERSION_SUPPORT_UNKNOWN")
    try:
        cli_version = _version_provenance(executable)
    except (OSError, subprocess.SubprocessError) as exc:
        # The CLI cannot even start; nothing below could run either.
        raise ValueError("VERSION_SUPPORT_UNKNOWN") from exc
    reported_cache_version = cache_client_version(cli_version)
    if source not in {"online", "bundled"}:
        raise ValueError("unsupported model catalog source")
    raw, config = read(home)
    if source == "online":
        # This entrypoint can also be called independently. Strip a root leaf
        # only with its durable exact receipt, never erase an arbitrary override.
        if KEY in config:
            receipt_path = home / "thaliris-ownership.json"
            safe(receipt_path)
            receipt = json.loads(receipt_path.read_bytes()) if receipt_path.exists() else {}
            owned = receipt.get(RECORD_KEY)
            validate(owned, home)
            if owned is None or not matches(raw, config, owned):
                raise ValueError("CUSTOM_CATALOG_SOURCE_UNSUPPORTED")
            raw = raw.replace(owned["fragment"].encode(), b"", 1)
        import tomllib
        sanitized = tomllib.loads(raw.decode())
        def has_override(value):
            return isinstance(value, dict) and (KEY in value or any(has_override(item) for item in value.values()))
        if has_override(sanitized):
            raise ValueError("PROFILE_CATALOG_SOURCE_UNSUPPORTED")
        # External auth/remote cache paths cannot be isolated by copying config.
        # They require separate provider support rather than silent substitution.
        if sanitized.get("cli_auth_credentials_store", "file") != "file":
            raise ValueError("AUTH_STORE_SOURCE_UNSUPPORTED")
    cli_hash = digest(Path(executable).read_bytes())
    with tempfile.TemporaryDirectory(prefix="thaliris-catalog-export-") as directory:
        isolated = Path(directory).absolute()
        env = os.environ.copy()
        env["CODEX_HOME"] = str(isolated)
        if source == "online":
            (isolated / "config.toml").write_bytes(raw)
            auth = home / "auth.json"
            safe(auth)
            if auth.exists():
                # Disposable private state, never a repository or logged payload.
                shutil.copyfile(auth, isolated / "auth.json")
        started = datetime.now(timezone.utc)
        args = [executable, "debug", "models"] + (["--bundled"] if source == "bundled" else [])
        try:
            result = subprocess.run(args, cwd=isolated, env=env, capture_output=True, timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("UPSTREAM_EXPORT_FAILED") from exc
        if result.returncode != 0:
            raise ValueError("UPSTREAM_EXPORT_FAILED")
        exported = json.loads(result.stdout)
        if not isinstance(exported, dict) or not isinstance(exported.get("models"), list) or not exported["models"]:
            raise ValueError("UPSTREAM_EXPORT_SHAPE_UNSUPPORTED")
        if source == "online":
            cache_path = isolated / "models_cache.json"
            if not cache_path.exists():
                raise ValueError("ONLINE_FRESHNESS_UNVERIFIED")
            cache = json.loads(cache_path.read_bytes())
            if not isinstance(cache, dict) or not isinstance(cache.get("fetched_at"), str):
                raise ValueError("ONLINE_FRESHNESS_UNVERIFIED")
            fetched = datetime.fromisoformat(cache.get("fetched_at", "").replace("Z", "+00:00"))
            # The isolated home started empty, so only this CLI process wrote
            # the cache; its own client_version is the key. A parsed CLI
            # version that disagrees with it is contradictory evidence.
            client_version = cache.get("client_version")
            if (fetched.tzinfo is None or fetched < started or fetched > datetime.now(timezone.utc)
                    or not isinstance(client_version, str) or not client_version.strip()
                    or (reported_cache_version is not None and client_version != reported_cache_version)
                    or not isinstance(cache.get("identity"), str)
                    or not cache["identity"] or not isinstance(cache.get("models"), list) or not cache["models"]):
                raise ValueError("ONLINE_FRESHNESS_UNVERIFIED")
            # Models manager fills omitted instruction fields from the binary;
            # cache must still identify models present in the exported catalog.
            output_models = {model.get("slug"): model for model in exported["models"] if isinstance(model, dict)}
            for model in cache["models"]:
                if not isinstance(model, dict) or model.get("slug") not in output_models:
                    raise ValueError("ONLINE_CACHE_EXPORT_MISMATCH")
                cached_messages = model.get("model_messages")
                cached_template = cached_messages.get("instructions_template") if isinstance(cached_messages, dict) else None
                output_messages = output_models[model["slug"]].get("model_messages")
                output_template = output_messages.get("instructions_template") if isinstance(output_messages, dict) else None
                if cached_template is not None and cached_template != output_template:
                    raise ValueError("ONLINE_CACHE_EXPORT_MISMATCH")
                cached_base = model.get("base_instructions")
                if cached_base is not None and cached_base != output_models[model["slug"]].get("base_instructions"):
                    raise ValueError("ONLINE_CACHE_EXPORT_MISMATCH")
        if digest(Path(executable).read_bytes()) != cli_hash:
            raise ValueError("CLI_CHANGED_DURING_EXPORT")
        return result.stdout, {"kind": source, "cli_version": cli_version, "cli_sha256": cli_hash,
                               "online_freshness": "VERIFIED" if source == "online" else "UNKNOWN"}


def _exported_record(home: Path, record: dict | None, source: str, raw: bytes, *,
                     timeout: float = 90) -> tuple[dict | None, dict | None, bytes | None, dict | None, dict | None]:
    """Export from the current CLI, patch it, and build the owned record it would establish.

    Returns ``(record, failure, patched, compatibility, evidence)``; exactly
    one of ``record`` and ``failure`` is set. Nothing is written.
    """
    try:
        upstream, evidence = export_upstream(home, source=source, timeout=timeout)
        if evidence.get("kind") != source:
            raise ValueError("model catalog export source differs from selected maintenance source")
        cli_version = evidence.get("cli_version")
        patched, compatibility = patch_catalog(upstream, cli_version=cli_version, source=source)
    except (OSError, ValueError, RuntimeError) as exc:
        result_status = "VERSION_SUPPORT_UNKNOWN" if str(exc) == "VERSION_SUPPORT_UNKNOWN" else "UPSTREAM_REFRESH_FAILED_PRESERVED"
        return None, status(result_status, error=str(exc)), None, None, None
    if patched is None:
        return None, status("TEMPLATE_INCOMPATIBILITY_PRESERVED", template_compatibility=compatibility), None, None, None
    newline = "\r\n" if b"\r\n" in raw else "\n"
    updated = {"path": str((home / "config.toml").absolute()), "catalog_path": str((home / NAME).absolute()),
               "prior": {"present": False}, "fragment": record["fragment"] if record else fragment(home, newline),
               "catalog_sha256": digest(patched), "source": evidence | {"upstream_sha256": digest(upstream)}}
    proof = reuse_contract(source, evidence)
    if proof is not None:
        updated["reuse_contract"] = proof
    validate(updated, home)
    return updated, None, patched, compatibility, evidence


def plan_install(home: Path, ownership: dict, *, source: str = "online", refresh: bool = False,
                 export_timeout: float = 90) -> tuple[dict | None, dict, bytes | None]:
    original_record = ownership.get(RECORD_KEY)
    validate(original_record, home)
    record = original_record
    retained_backing_reclaimed = False
    restored_field_reacquired = False
    if source not in {"online", "bundled"}:
        raise ValueError("model catalog source must be online or explicitly bundled")
    if type(refresh) is not bool:
        raise ValueError("model catalog refresh intent must be boolean")
    if original_record and original_record["source"]["kind"] == "online" and source == "bundled":
        return original_record, status("SOURCE_DOWNGRADE_PRESERVED"), None
    try:
        raw, config = read(home)
        current = read_catalog(home)
    except (OSError, ValueError):
        return original_record, status("OPTIONAL_CONFIG_UNAVAILABLE_PRESERVED"), None
    if original_record:
        if matches(raw, config, original_record) and current is not None and digest(current) == original_record["catalog_sha256"]:
            record = original_record
        elif KEY not in config and current is not None:
            from . import catalog_recovery
            policy = ownership.get(catalog_recovery.POLICY_KEY)
            try:
                catalog_recovery.validate_policy(policy)
                retained = catalog_recovery.retained_record(home)
            except (OSError, ValueError, RuntimeError, TypeError, KeyError):
                retained = None
            if (isinstance(policy, dict) and policy.get("restored") is True and
                    retained == original_record and digest(current) == original_record["catalog_sha256"]):
                record = original_record
                restored_field_reacquired = True
            else:
                return original_record, status("USER_CHANGED_PRESERVED"), None
        else:
            return original_record, status("USER_CHANGED_PRESERVED"), None
    elif KEY in config:
        return None, status("USER_CONFIG_PRESERVED"), None
    elif current is not None:
        from . import catalog_recovery
        try:
            retained = catalog_recovery.retained_record(home)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError):
            retained = None
        if retained is None:
            return None, status("USER_CATALOG_PRESERVED"), None
        try:
            validate(retained, home)
        except (ValueError, TypeError, KeyError):
            return None, status("USER_CATALOG_PRESERVED"), None
        if digest(current) != retained["catalog_sha256"]:
            return None, status("USER_CATALOG_PRESERVED"), None
        record = retained
        retained_backing_reclaimed = True
    if (original_record and not refresh and not retained_backing_reclaimed and not restored_field_reacquired
            and compatible_owned_source(original_record, source)):
        return original_record, status("MANAGED", source=original_record["source"],
                                       compatible_reuse=True), None
    updated, failure, patched, compatibility, evidence = _exported_record(
        home, record, source, raw, timeout=export_timeout)
    if failure is not None:
        return original_record, failure, None
    if retained_backing_reclaimed:
        planned_status = "PLANNED"
    elif restored_field_reacquired:
        planned_status = "UPDATE_PLANNED"
    else:
        planned_status = "MANAGED" if record and patched == current else "UPDATE_PLANNED" if record else "PLANNED"
    facts = {"source": updated["source"], "template_compatibility": compatibility,
             "online_freshness": "VERIFIED" if source == "online" and evidence.get("online_freshness") == "VERIFIED" else "UNKNOWN"}
    if retained_backing_reclaimed:
        facts["retained_backing_reclaimed"] = True
    if restored_field_reacquired:
        facts["restored_field_reacquired"] = True
    return updated, status(planned_status, **facts), patched


def apply(home: Path, record: dict | None, *, remove=False, allow_insert=False) -> dict:
    from .codex_adapter import _atomic_host_write
    import tomllib
    validate(record, home)
    if record is None:
        return status("LEGACY_UNMANAGED")
    raw, config = read(home)
    matched = matches(raw, config, record)
    if remove:
        if KEY not in config:
            return status("ALREADY_ABSENT")
        if not matched:
            return status("USER_CHANGED_PRESERVED")
        after = raw.replace(record["fragment"].encode(), b"", 1)
    else:
        current = read_catalog(home)
        if current is None or digest(current) != record["catalog_sha256"]:
            return status("CATALOG_CHANGED_PRESERVED")
        if matched:
            return status("MANAGED", source=record["source"])
        if KEY in config or not allow_insert:
            return status("USER_CHANGED_PRESERVED")
        after = field._insert(raw, record["fragment"].encode())
        if not matches(after, tomllib.loads(after.decode()), record):
            return status("STRUCTURE_UNSUPPORTED_PRESERVED")
    if read(home)[0] != raw:
        raise ValueError("model catalog config changed before field write")
    _atomic_host_write(home / "config.toml", after)
    if read(home)[0] != after:
        raise ValueError("model catalog config write verification failed")
    return status("RESTORED_ABSENT" if remove else "MANAGED", changed=True, source=record["source"])


def finish_install(home: Path, transition: dict) -> dict:
    from . import host_transition
    finish = transition["finish"]
    selected = finish.get("model_catalog_status", status("LEGACY_UNMANAGED"))
    if selected["status"] not in {"PLANNED", "UPDATE_PLANNED", "MANAGED"}:
        return selected
    record = finish["model_catalog_record"]
    # Finalization may be replayed after a committed transition. Historical
    # reuse evidence cannot certify a Codex binary replaced in the meantime.
    if selected.get("compatible_reuse") is True and not compatible_owned_source(record, record["source"]["kind"]):
        return status("VERSION_SUPPORT_UNKNOWN")
    def report(result):
        if "template_compatibility" in selected:
            result["template_compatibility"] = selected["template_compatibility"]
        if result["status"] == "MANAGED":
            result["online_freshness"] = selected.get("online_freshness", "UNKNOWN")
            if selected.get("compatible_reuse") is True:
                result["compatible_reuse"] = True
        return result
    needs_insert = (
        selected["status"] == "PLANNED" or
        selected.get("retained_backing_reclaimed") is True or
        selected.get("restored_field_reacquired") is True
    )
    if not needs_insert:
        return report(apply(home, record))
    phase = finish.get("model_catalog_phase")
    if phase in {"ATTEMPTING", "APPLIED"}:
        result = apply(home, record)
        if result["status"] != "MANAGED":
            return status("APPLY_OUTCOME_UNKNOWN_PRESERVED")
        result["changed"] = True
        return report(result)
    finish["model_catalog_phase"] = "ATTEMPTING"
    host_transition._write(home, transition)
    result = apply(home, record, allow_insert=True)
    finish["model_catalog_phase"] = "APPLIED"
    finish["model_catalog_result"] = result
    host_transition._write(home, transition)
    return report(result)


def validate_transition(finish: dict, previous: dict, next_record: dict | None, before: dict, after: dict, home: Path, *, install: bool) -> None:
    old = previous.get(RECORD_KEY)
    validate(old, home)
    if "model_catalog_record" not in finish:
        if NAME in before:
            raise ValueError("unrecorded model catalog transition")
        return
    new = finish["model_catalog_record"]
    validate(new, home)
    if new != (next_record if install else old):
        raise ValueError("model catalog journal differs from ownership receipt")
    if not install:
        if after.get(NAME) is None and before.get(NAME) is not None and (old is None or digest(before[NAME]) != old["catalog_sha256"]):
            raise ValueError("uninstall catalog lacks exact ownership")
        return
    selected = finish.get("model_catalog_status", {}).get("status")
    allowed = {"PLANNED", "UPDATE_PLANNED", "MANAGED", "USER_CHANGED_PRESERVED", "USER_CONFIG_PRESERVED", "USER_CATALOG_PRESERVED", "OPTIONAL_CONFIG_UNAVAILABLE_PRESERVED", "UPSTREAM_REFRESH_FAILED_PRESERVED", "TARGET_MULTIPLE_MATCHES", "TARGET_CHANGED_OR_EMBEDDED", "TARGET_ABSENT", "TEMPLATE_INCOMPATIBILITY_PRESERVED", "SOURCE_DOWNGRADE_PRESERVED", "VERSION_SUPPORT_UNKNOWN"}
    if selected not in allowed:
        raise ValueError("invalid model catalog planning status")
    status_record = finish.get("model_catalog_status", {})
    if status_record.get("compatible_reuse") is True and (
            selected != "MANAGED" or new is None or new != old or before.get(NAME) != after.get(NAME)
            or new.get("reuse_contract") is None
            or new["reuse_contract"] != reuse_contract(new["source"]["kind"], new["source"])
            or status_record.get("online_freshness") != "UNKNOWN"):
        raise ValueError("model catalog reuse lacks unchanged compatibility evidence")
    reclaimed = status_record.get("retained_backing_reclaimed") is True
    restored = status_record.get("restored_field_reacquired") is True
    if selected in {"PLANNED", "UPDATE_PLANNED", "MANAGED"}:
        if finish.get("model_catalog_status", {}).get("template_compatibility", {}).get("status") in {
                "TARGET_ABSENT", "TARGET_ABSENT_UNEXPECTED", "KNOWN_ABSENT_MODEL_CHANGED",
                "TARGET_MULTIPLE_MATCHES", "TARGET_CHANGED_OR_EMBEDDED", "MODEL_IDENTITY_UNSUPPORTED",
                "MODEL_TEMPLATE_UNSUPPORTED", "DUPLICATE_MODEL_IDENTITY", "NO_COMPATIBLE_TARGETS",
                "TARGET_LOCATION_CHANGED", "CATALOG_PROFILE_UNKNOWN",
                "CATALOG_JSON_UNSUPPORTED", "CATALOG_SCHEMA_UNSUPPORTED", "MODEL_SCHEMA_UNSUPPORTED"}:
            raise ValueError("incompatible model catalog template cannot be managed")
        if new is None or after.get(NAME) is None or digest(after[NAME]) != new["catalog_sha256"]:
            raise ValueError("model catalog transition lacks exact planned catalog")
        if reclaimed:
            if (selected != "PLANNED" or restored or old is not None or before.get(NAME) is None or
                    not _config_field_absent(before.get("config.toml", b""))):
                raise ValueError("invalid retained model catalog reclaim")
            from . import catalog_recovery
            retained = catalog_recovery.retained_record(home, before[NAME])
            if (retained is None or
                    any(new[key] != retained[key] for key in ("path", "catalog_path", "prior", "fragment"))):
                raise ValueError("retained model catalog archive does not prove the prior artifact")
        elif selected == "PLANNED" and (old is not None or before.get(NAME) is not None):
            raise ValueError("model catalog transition cannot reacquire ownership")
        if restored:
            from . import catalog_recovery
            policy = previous.get(catalog_recovery.POLICY_KEY)
            if (selected != "UPDATE_PLANNED" or old is None or not isinstance(policy, dict) or
                    policy.get("restored") is not True or
                    before.get(NAME) is None or digest(before[NAME]) != old["catalog_sha256"] or
                    any(new[key] != old[key] for key in ("path", "catalog_path", "prior", "fragment")) or
                    not _config_field_absent(before.get("config.toml", b""))):
                raise ValueError("restored model catalog field lacks exact recovery provenance")
        if reclaimed and restored:
            raise ValueError("conflicting retained catalog recovery markers")
        if selected == "UPDATE_PLANNED" and (old is None or before.get(NAME) is None or digest(before[NAME]) != old["catalog_sha256"] or new["fragment"] != old["fragment"]):
            raise ValueError("model catalog update lacks prior owned bytes")
        if selected == "MANAGED" and (old is None or before.get(NAME) != after.get(NAME) or new["fragment"] != old["fragment"]):
            raise ValueError("managed model catalog lacks unchanged owned generation")
    elif before.get(NAME) != after.get(NAME):
        raise ValueError("preserved model catalog transition changes bytes")
    elif new != old:
        raise ValueError("preserved model catalog transition changes ownership")
    insert_planned = selected == "PLANNED" or reclaimed or restored
    if "model_catalog_phase" in finish and (not insert_planned or finish["model_catalog_phase"] not in {"ATTEMPTING", "APPLIED"}):
        raise ValueError("invalid model catalog field write phase")
    if finish.get("model_catalog_phase") == "APPLIED" and (not isinstance(finish.get("model_catalog_result"), dict) or type(finish["model_catalog_result"].get("changed")) is not bool or finish["model_catalog_result"].get("status") not in {"MANAGED", "USER_CHANGED_PRESERVED", "CATALOG_CHANGED_PRESERVED", "STRUCTURE_UNSUPPORTED_PRESERVED"}):
        raise ValueError("invalid model catalog field write result")


def _config_field_absent(raw: bytes) -> bool:
    import tomllib
    return KEY not in tomllib.loads(raw.decode("utf-8"))
