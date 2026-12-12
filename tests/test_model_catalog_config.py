from copy import deepcopy
import json
from datetime import datetime, timezone
import subprocess

import pytest

from thaliris_codex import model_catalog_config as catalog, codex_adapter as adapter, host_maintenance as maintenance, host_transition
from tests.test_host_maintenance_contract import intent
from tests.model_catalog_fixtures import observed_catalog, bundled_compatible_catalog, supply

PRODUCTION_EXPORTER = catalog.export_upstream


def complete_supply(monkeypatch, raw=None, *, source="online"):
    identity = {"cli_version": "codex-cli 0.162.2", "cli_sha256": "a" * 64}
    monkeypatch.setattr(catalog, "current_cli_identity", lambda: identity.copy())
    monkeypatch.setattr(catalog, "export_upstream", lambda *_args, **_kwargs: (
        raw or observed_catalog(source), identity | {"kind": source,
            "online_freshness": "VERIFIED" if source == "online" else "UNKNOWN"}))
    return identity


def refresh_intent(tmp_path, home, exe):
    path = intent(tmp_path, home, exe)
    value = json.loads(path.read_bytes())
    value["refresh_model_catalog"] = True
    path.write_text(json.dumps(value))
    return path


def upstream(extra=False):
    model = {"slug": "test", "capabilities": {"arbitrary": [1, "new", False]},
             "model_messages": {"instructions_template": "first\n" + catalog.TARGET + "\nlast\n", "variables": {"keep": "exact"}}}
    return json.dumps({"metadata": {"etag": "original"}, "models": [model] + ([dict(deepcopy(model), slug="new-model")] if extra else [])}).encode()


def test_only_exact_sentence_changes_and_new_models_preserved():
    raw = upstream(True)
    patched, result = catalog.patch_catalog(raw)
    expected = json.loads(raw)
    for model in expected["models"]:
        model["model_messages"]["instructions_template"] = "first\nlast\n"
    assert json.loads(patched) == expected
    assert result["status"] == "COMPATIBLE"
    assert result["patched_templates"] == 2


@pytest.mark.parametrize("template,status", [("missing", "TARGET_ABSENT_UNEXPECTED"), (catalog.TARGET + "\n" + catalog.TARGET, "TARGET_MULTIPLE_MATCHES"), ("prefix " + catalog.TARGET, "TARGET_CHANGED_OR_EMBEDDED")])
def test_compatibility_refuses_fuzzy_or_multiple(template, status):
    value = json.loads(upstream())
    value["models"][0]["model_messages"]["instructions_template"] = template
    patched, result = catalog.patch_catalog(json.dumps(value).encode())
    assert patched is None and result["status"] == status


def test_split_target_line_is_not_accepted_as_exact():
    split = catalog.TARGET.replace("longer than 60", "longer than\n60")
    value = json.loads(upstream())
    value["models"][0]["model_messages"]["instructions_template"] = "before\n" + split + "\nafter\n"
    patched, result = catalog.patch_catalog(json.dumps(value).encode())
    assert patched is None and result["status"] == "TARGET_ABSENT_UNEXPECTED"


def test_observed_bundled_11_models_allow_only_known_absent_slug():
    raw = bundled_compatible_catalog()
    patched, result = catalog.patch_catalog(raw, cli_version="codex-cli 0.162.0-alpha.17.2", source="bundled")
    assert result["status"] == "COMPATIBLE"
    assert result["patched_templates"] == 10
    assert result["template_statuses"] == {"EXACT_MATCH": 10, "KNOWN_ABSENT": 1}
    original = json.loads(raw)
    expected = deepcopy(original)
    for model in expected["models"]:
        if model["slug"] != "gpt-5.5":
            lines = model["model_messages"]["instructions_template"].splitlines(keepends=True)
            model["model_messages"]["instructions_template"] = "".join(
                line for line in lines if line.rstrip("\r\n") != catalog.TARGET
            )
    assert json.loads(patched) == expected


@pytest.mark.parametrize("cli_version", [
    "codex-cli 0.162.0",
    "codex-cli 0.162.1",
    "codex-cli 0.162.2",
    "codex-cli 0.163.0",
])
def test_catalog_capability_uses_content_not_release_allowlist(cli_version):
    patched, result = catalog.patch_catalog(
        observed_catalog("online"), cli_version=cli_version, source="online"
    )
    assert patched is not None and result["status"] == "COMPATIBLE"
    assert result["patched_templates"] == 9


@pytest.mark.parametrize("cli_version,expected", [
    ("codex-cli 0.162.0-alpha.17.2", "0.162.0"),
    ("codex-cli 0.162.0", "0.162.0"),
    ("codex-cli 0.162.1", "0.162.1"),
    ("codex-cli 0.163.4-beta.2", "0.163.4"),
    ("codex-cli 0.163.4+build.2", "0.163.4"),
])
def test_model_cache_version_uses_cli_whole_release(cli_version, expected):
    assert catalog.cache_client_version(cli_version) == expected


@pytest.mark.parametrize("cli_version", [
    "codex-cli unknown", "0.162.1", "codex-cli 0.162", "codex-cli 0.162.0-",
    "codex-cli 0.162.0-01", "codex-cli 00.162.0",
])
def test_model_cache_version_requires_parseable_cli_identity(cli_version):
    assert catalog.cache_client_version(cli_version) is None


def test_observed_online_10_models_have_source_specific_roster():
    patched, result = catalog.patch_catalog(
        observed_catalog("online"), cli_version="codex-cli 0.162.0-alpha.17.2", source="online"
    )
    assert patched is not None and result["status"] == "COMPATIBLE"
    assert result["patched_templates"] == 9
    assert result["template_statuses"] == {"EXACT_MATCH": 9, "KNOWN_ABSENT": 1}


@pytest.fixture
def online_astra63(monkeypatch):
    instructions = "# Instructions\n\n## Intermediate commentary\n\nExample of target-free commentary.\n"
    monkeypatch.setitem(catalog._PINNED_ABSENT["online"], "gpt-6.3-astra", catalog.digest(instructions.encode()))
    return {
        "slug": "gpt-6.3-astra", "visibility": "list", "base_instructions": instructions,
        "model_messages": {"instructions_template": instructions, "variables": {"keep": "exact"}},
    }


def test_pinned_online_model_is_preserved_byte_for_byte(online_astra63):
    raw = upstream()
    patched, _ = catalog.patch_catalog(raw, source="online")
    model_bytes = json.dumps(online_astra63, indent=2).encode()
    patched_with_new, result = catalog.patch_catalog(raw[:-2] + b", " + model_bytes + raw[-2:], source="online")
    assert patched_with_new == patched[:-2] + b", " + model_bytes + patched[-2:]
    assert result["template_statuses"] == {"EXACT_MATCH": 1, "KNOWN_ABSENT": 1}
    assert result["patched_templates"] == 1 and result["patched_base_instructions"] == 0


@pytest.mark.parametrize("case,source,expected", [
    ("unchanged", "bundled", "TARGET_ABSENT_UNEXPECTED"),
    ("other-slug", "online", "TARGET_ABSENT_UNEXPECTED"),
    ("changed-template", "online", "KNOWN_ABSENT_MODEL_CHANGED"),
    ("changed-base", "online", "KNOWN_ABSENT_MODEL_CHANGED"),
    ("legacy-target", "online", "KNOWN_ABSENT_MODEL_CHANGED"),
    ("missing-field", "online", "KNOWN_ABSENT_MODEL_CHANGED"),
])
def test_pinned_online_model_rejects_source_identity_or_instruction_drift(online_astra63, case, source, expected):
    if case == "other-slug":
        online_astra63["slug"] = "future-model"
    elif case == "changed-template":
        online_astra63["model_messages"]["instructions_template"] += "changed\n"
    elif case == "changed-base":
        online_astra63["base_instructions"] += "changed\n"
    elif case == "legacy-target":
        online_astra63["base_instructions"] += catalog.TARGET + "\n"
    elif case == "missing-field":
        del online_astra63["base_instructions"]
    value = json.loads(upstream())
    value["models"].append(online_astra63)
    patched, result = catalog.patch_catalog(json.dumps(value).encode(), source=source)
    assert patched is None and result["status"] == expected


def test_pinned_online_template_digest_is_bound_to_catalog_reuse(monkeypatch, online_astra63):
    evidence = {"cli_sha256": "a" * 64}
    online = catalog.reuse_contract("online", evidence)
    bundled = catalog.reuse_contract("bundled", evidence)
    monkeypatch.setitem(catalog._PINNED_ABSENT["online"], online_astra63["slug"], "b" * 64)
    assert catalog.reuse_contract("online", evidence) != online
    assert catalog.reuse_contract("bundled", evidence) == bundled


def test_version_source_and_schema_variations_fail_closed():
    raw = observed_catalog("online")
    patched, result = catalog.patch_catalog(raw, cli_version="codex-cli 0.162.0-alpha.17.2")
    assert patched is None and result["status"] == "CATALOG_PROFILE_UNKNOWN"

    value = json.loads(raw)
    del value["models"][0]["model_messages"]["instructions_template"]
    patched, result = catalog.patch_catalog(
        json.dumps(value).encode(), cli_version="codex-cli 0.162.0-alpha.17.2", source="online"
    )
    assert patched is None and result["status"] == "MODEL_TEMPLATE_UNSUPPORTED"

    patched, result = catalog.patch_catalog(b"{")
    assert patched is None and result["status"] == "CATALOG_JSON_UNSUPPORTED"
    patched, result = catalog.patch_catalog(b'{"models":[]}')
    assert patched is None and result["status"] == "CATALOG_SCHEMA_UNSUPPORTED"


def test_plan_preserves_state_on_unsupported_catalog_schema(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(catalog, "export_upstream", lambda *_args, **_kwargs: (
        b'{"models":[]}', {"kind": "online", "cli_version": "codex-cli 0.162.0-alpha.17.2"}
    ))
    record, result, changed = catalog.plan_install(home, {})
    assert record is None and changed is None
    assert result["status"] == "TEMPLATE_INCOMPATIBILITY_PRESERVED"
    assert result["template_compatibility"]["status"] == "CATALOG_SCHEMA_UNSUPPORTED"
    assert not (home / catalog.NAME).exists()


@pytest.mark.parametrize("slug,template,expected_status", [
    ("formerly-matched", "edited upstream wording", "TARGET_ABSENT_UNEXPECTED"),
    ("gpt-5.5", "before\n" + catalog.TARGET + "\nafter\n", "KNOWN_ABSENT_MODEL_CHANGED"),
    ("new-model", "new model without the pinned target", "TARGET_ABSENT_UNEXPECTED"),
])
def test_partial_or_new_model_absence_is_incompatible(slug, template, expected_status):
    value = json.loads(bundled_compatible_catalog())
    model = {"slug": slug, "model_messages": {"instructions_template": template}}
    if slug == "formerly-matched":
        value["models"][0] = model
    elif slug == "gpt-5.5":
        value["models"] = [model]
    else:
        value["models"].append(model)
    changed, result = catalog.patch_catalog(json.dumps(value).encode(), cli_version="codex-cli 0.162.0-alpha.17.2", source="bundled")
    assert changed is None and result["status"] == expected_status


def test_moved_known_target_requires_review():
    value = json.loads(bundled_compatible_catalog())
    model = next(m for m in value["models"] if m["slug"] == "gpt-6-astra")
    lines = model["model_messages"]["instructions_template"].splitlines()
    target_index = lines.index(catalog.TARGET)
    lines[target_index - 1], lines[target_index] = lines[target_index], lines[target_index - 1]
    model["model_messages"]["instructions_template"] = "\n".join(lines) + "\n"
    patched, result = catalog.patch_catalog(
        json.dumps(value).encode(), cli_version="codex-cli 0.162.0-alpha.17.2", source="bundled"
    )
    assert patched is None and result["status"] == "TARGET_LOCATION_CHANGED"


def test_removed_known_model_does_not_invalidate_remaining_catalog():
    original = json.loads(bundled_compatible_catalog())
    removed_slug = "gpt-6-astra"
    input_value = deepcopy(original)
    input_value["models"] = [model for model in input_value["models"] if model["slug"] != removed_slug]
    expected = deepcopy(input_value)
    for model in expected["models"]:
        if model["slug"] == "gpt-5.5":
            continue
        lines = model["model_messages"]["instructions_template"].splitlines(keepends=True)
        model["model_messages"]["instructions_template"] = "".join(
            line for line in lines if line.rstrip("\r\n") != catalog.TARGET
        )

    patched, result = catalog.patch_catalog(
        json.dumps(input_value).encode(),
        cli_version="codex-cli 0.162.0-alpha.17.2", source="bundled"
    )

    assert patched is not None and result["status"] == "COMPATIBLE"
    assert result["patched_templates"] == 9
    assert json.loads(patched) == expected


def test_present_known_model_still_requires_its_exact_target():
    value = json.loads(bundled_compatible_catalog())
    model = next(m for m in value["models"] if m["slug"] == "gpt-6-astra")
    model["model_messages"]["instructions_template"] = "known model without the target\n"
    patched, result = catalog.patch_catalog(
        json.dumps(value).encode(), cli_version="codex-cli 0.162.0-alpha.17.2", source="bundled"
    )
    assert patched is None and result["status"] == "TARGET_ABSENT_UNEXPECTED"


def test_new_exact_target_model_is_removed_but_new_absent_model_is_incompatible():
    raw = observed_catalog("online", extra=True)
    patched, result = catalog.patch_catalog(
        raw, cli_version="codex-cli 0.162.0-alpha.17.2", source="online"
    )
    assert result["status"] == "COMPATIBLE"
    new = next(m for m in json.loads(patched)["models"] if m["slug"] == "new-model")
    assert catalog.TARGET not in new["model_messages"]["instructions_template"]


@pytest.mark.parametrize("value", ["", "custom.json", False])
def test_user_leaf_and_catalog_not_read_or_claimed(tmp_path, monkeypatch, value):
    (tmp_path / "config.toml").write_text("model_catalog_json = " + json.dumps(value).replace("false", "false"))
    (tmp_path / catalog.NAME).write_bytes(b"user bytes")
    monkeypatch.setattr(catalog, "export_upstream", lambda _home: pytest.fail("user override must bypass export"))
    record, result, raw = catalog.plan_install(tmp_path, {})
    assert record is None and raw is None and result["status"] == "USER_CONFIG_PRESERVED"
    assert (tmp_path / catalog.NAME).read_bytes() == b"user bytes"


def test_install_update_nochange_uninstall(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    complete_supply(monkeypatch)
    result = adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))
    assert result["ok"], result
    assert result["native_model_catalog_compatibility"]["status"] == "MANAGED"
    assert catalog.KEY in (home / "config.toml").read_text()
    paths = [home / catalog.NAME, home / maintenance.RECEIPT_NAME, home / "config.toml"]
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths]
    monkeypatch.setattr(catalog, "export_upstream", lambda *_args, **_kwargs: pytest.fail("compatible reuse must bypass export"))
    result = adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))
    assert result["ok"] and not result["changed"], result
    assert before == [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths]
    assert result["catalog_goal_met"]
    assert result["native_model_catalog_compatibility"]["compatible_reuse"]
    assert result["native_model_catalog_compatibility"]["online_freshness"] == "UNKNOWN"
    complete_supply(monkeypatch, observed_catalog("online", extra=True))
    result = adapter.codex_install(maintenance_contract=refresh_intent(tmp_path, home, exe))
    assert result["ok"], result
    assert len(json.loads((home / catalog.NAME).read_bytes())["models"]) == 11
    result = adapter.codex_uninstall(maintenance_contract=intent(tmp_path, home, exe, "codex-uninstall"))
    assert result["ok"], result
    assert (home / catalog.NAME).exists()
    assert catalog.KEY not in (home / "config.toml").read_text()


def test_user_changed_catalog_preserved_across_upgrade_and_uninstall(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    supply(monkeypatch)
    assert adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))["ok"]
    (home / catalog.NAME).write_bytes(b"user modified catalog")
    result = adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))
    assert result["ok"] and result["native_model_catalog_compatibility"]["status"] == "USER_CHANGED_PRESERVED"
    assert (home / catalog.NAME).read_bytes() == b"user modified catalog"
    result = adapter.codex_uninstall(maintenance_contract=intent(tmp_path, home, exe, "codex-uninstall"))
    assert result["ok"], result
    assert (home / catalog.NAME).read_bytes() == b"user modified catalog"
    assert catalog.NAME in result["preserved_files"]


def test_failed_refresh_does_not_claim_stale_healthy(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    complete_supply(monkeypatch)
    assert adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))["ok"]
    paths = [home / catalog.NAME, home / "config.toml", home / maintenance.RECEIPT_NAME]
    before = [(path.read_bytes(), path.stat().st_mtime_ns) for path in paths]
    monkeypatch.setattr(catalog, "export_upstream", lambda _home, **_kwargs: (_ for _ in ()).throw(ValueError("offline")))
    result = adapter.codex_install(maintenance_contract=refresh_intent(tmp_path, home, exe))
    assert not result["ok"], result
    assert result["native_model_catalog_compatibility"]["status"] == "UPSTREAM_REFRESH_FAILED_PRESERVED"
    assert result["native_model_catalog_compatibility"]["online_freshness"] == "UNKNOWN"
    assert [(path.read_bytes(), path.stat().st_mtime_ns) for path in paths] == before


def test_old_record_install_incompatibility_fails_and_preserves_owned_state(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    supply(monkeypatch)
    first = adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))
    assert first["ok"], first
    paths = [home / catalog.NAME, home / "config.toml", home / maintenance.RECEIPT_NAME]
    before = [path.read_bytes() for path in paths]

    changed = json.loads(observed_catalog())
    changed["models"][0]["model_messages"]["instructions_template"] = "upstream wording changed\n"
    supply(monkeypatch, json.dumps(changed).encode())
    result = adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))
    assert not result["ok"], result
    compatibility = result["native_model_catalog_compatibility"]
    assert compatibility["status"] == "TEMPLATE_INCOMPATIBILITY_PRESERVED"
    assert compatibility["template_compatibility"]["status"] == "TARGET_ABSENT_UNEXPECTED"
    assert [path.read_bytes() for path in paths] == before
    assert not host_transition.pending(home)


def test_prepared_rollback_and_committed_recovery(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    supply(monkeypatch)
    path = intent(tmp_path, home, exe)
    original = adapter._install_host_hook_trust
    monkeypatch.setattr(adapter, "_install_host_hook_trust", lambda *_args: (_ for _ in ()).throw(ValueError("unavailable")))
    result = adapter.codex_install(maintenance_contract=path)
    assert not result["ok"] and host_transition.pending(home)
    monkeypatch.setattr(adapter, "_install_host_hook_trust", original)
    result = adapter.codex_install(maintenance_contract=path)
    assert result["ok"], result
    assert result["native_model_catalog_compatibility"]["status"] == "MANAGED"
    assert not host_transition.pending(home)


def test_user_changed_field_preserves_catalog_on_uninstall(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    supply(monkeypatch)
    assert adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))["ok"]
    path = home / "config.toml"
    path.write_text(path.read_text().replace(catalog.MARKER, "# user adopted catalog\n"))
    catalog_before = (home / catalog.NAME).read_bytes()
    result = adapter.codex_uninstall(maintenance_contract=intent(tmp_path, home, exe, "codex-uninstall"))
    assert result["ok"], result
    assert (home / catalog.NAME).read_bytes() == catalog_before
    assert b"# user adopted catalog" in path.read_bytes()
    assert catalog.KEY.encode() in path.read_bytes()


def test_field_crash_does_not_reacquire_after_user_delete(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    supply(monkeypatch)
    path = intent(tmp_path, home, exe)
    original = catalog.apply
    def interrupted(*args, **kwargs):
        raise RuntimeError("interrupted field write")
    monkeypatch.setattr(catalog, "apply", interrupted)
    result = adapter.codex_install(maintenance_contract=path)
    assert not result["ok"] and host_transition.pending(home)
    monkeypatch.setattr(catalog, "apply", original)
    result = adapter.codex_install(maintenance_contract=path)
    assert result["native_model_catalog_compatibility"]["status"] == "APPLY_OUTCOME_UNKNOWN_PRESERVED"
    assert catalog.KEY not in (home / "config.toml").read_text()


@pytest.mark.parametrize("source,fresh", [("online", True), ("online", False), ("bundled", False)])
@pytest.mark.parametrize("cli_version,cache_version", [
    ("codex-cli 0.162.0-alpha.17.2", "0.162.0"),
    ("codex-cli 0.162.0", "0.162.0"),
    ("codex-cli 0.162.1", "0.162.1"),
    ("codex-cli 0.163.0", "0.163.0"),
])
def test_export_preserves_provider_excludes_self_and_checks_whole_version_cache(
    tmp_path, monkeypatch, source, fresh, cli_version, cache_version,
):
    home = tmp_path / "home"
    home.mkdir()
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"verified CLI")
    monkeypatch.setattr(catalog.shutil, "which", lambda _name: str(exe))
    original = b'model_provider = "custom"\n[model_providers.custom]\nbase_url = "https://provider.test/v1"\n'
    (home / "config.toml").write_bytes(original)
    (home / "auth.json").write_bytes(b"private authentication fixture")
    (home / "models_cache.json").write_bytes(b"stale never copied")
    (home / catalog.NAME).write_bytes(b"self catalog never copied")
    seen = []
    def run(args, **kwargs):
        if args[-1] == "--version":
            return subprocess.CompletedProcess(args, 0, (cli_version + "\n").encode(), b"")
        isolated = catalog.Path(kwargs["env"]["CODEX_HOME"])
        seen.append(isolated)
        assert isolated != home and kwargs["cwd"] == isolated
        assert not (isolated / "models_cache.json").exists()
        assert not (isolated / catalog.NAME).exists()
        if source == "online":
            assert (isolated / "config.toml").read_bytes() == original
            assert (isolated / "auth.json").read_bytes() == b"private authentication fixture"
            if fresh:
                cache = {
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "identity": "provider-auth-opaque",
                    "client_version": cache_version,
                    "models": json.loads(upstream())["models"],
                }
                (isolated / "models_cache.json").write_text(json.dumps(cache))
        else:
            assert args[-1] == "--bundled"
            assert not (isolated / "config.toml").exists() and not (isolated / "auth.json").exists()
        return subprocess.CompletedProcess(args, 0, upstream(), b"")
    monkeypatch.setattr(catalog.subprocess, "run", run)
    if source == "online" and not fresh:
        with pytest.raises(ValueError, match="ONLINE_FRESHNESS_UNVERIFIED"):
            catalog.export_upstream(home, source=source)
    else:
        raw, evidence = catalog.export_upstream(home, source=source)
        assert raw == upstream()
        assert evidence["kind"] == source
        assert evidence["cli_version"] == cli_version
        assert evidence["online_freshness"] == ("VERIFIED" if fresh else "UNKNOWN")
    assert seen and not seen[0].exists()
    assert (home / "config.toml").read_bytes() == original
    assert (home / "auth.json").read_bytes() == b"private authentication fixture"


def test_export_rejects_cache_from_a_different_whole_cli_version(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"verified CLI")
    monkeypatch.setattr(catalog.shutil, "which", lambda _name: str(exe))

    def run(args, **kwargs):
        if args[-1] == "--version":
            return subprocess.CompletedProcess(args, 0, b"codex-cli 0.162.1\n", b"")
        isolated = catalog.Path(kwargs["env"]["CODEX_HOME"])
        cache = {
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "identity": "provider-auth-opaque",
            "client_version": "0.162.0",
            "models": json.loads(upstream())["models"],
        }
        (isolated / "models_cache.json").write_text(json.dumps(cache))
        return subprocess.CompletedProcess(args, 0, upstream(), b"")

    monkeypatch.setattr(catalog.subprocess, "run", run)
    with pytest.raises(ValueError, match="ONLINE_FRESHNESS_UNVERIFIED"):
        catalog.export_upstream(home, source="online")


def test_source_selection_and_content_based_version_boundary(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "export_upstream", lambda _home, **kwargs: (
        bundled_compatible_catalog(), {"kind": "bundled", "cli_version": "codex-cli 0.162.2"}
    ))
    record, result, raw = catalog.plan_install(tmp_path, {}, source="bundled")
    assert record and result["status"] == "PLANNED" and raw
    assert record["source"]["cli_version"] == "codex-cli 0.162.2"
    record["source"]["kind"] = "online"
    old = deepcopy(record)
    new, result, raw = catalog.plan_install(tmp_path, {catalog.RECORD_KEY: record}, source="bundled")
    assert new == old and raw is None and result["status"] == "SOURCE_DOWNGRADE_PRESERVED"


def test_plan_accepts_unknown_cli_version_only_when_catalog_content_matches(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(catalog, "export_upstream", lambda _home, **_kwargs: (
        upstream(), {"kind": "online", "cli_version": "codex-cli 0.162.0-alpha.17.3"}
    ))
    record, result, changed = catalog.plan_install(home, {})
    assert record and changed is not None
    assert result["status"] == "PLANNED"
    assert record["source"]["cli_version"] == "codex-cli 0.162.0-alpha.17.3"

    monkeypatch.setattr(catalog, "export_upstream", lambda _home, **_kwargs: (
        b'{"models":[{"slug":"test","model_messages":{"instructions_template":"changed wording"}}]}',
        {"kind": "online", "cli_version": "codex-cli 0.162.0-alpha.17.3"},
    ))
    rejected, result, changed = catalog.plan_install(home, {})
    assert rejected is None and changed is None
    assert result["status"] == "TEMPLATE_INCOMPATIBILITY_PRESERVED"
    assert result["template_compatibility"]["status"] == "TARGET_ABSENT_UNEXPECTED"


def test_user_change_during_export_never_overwrites(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    def changed(home, **kwargs):
        home.mkdir(exist_ok=True)
        (home / catalog.NAME).write_bytes(b"user created during export")
        return upstream(), {"kind": "online", "cli_version": "codex-cli 0.162.0-alpha.17.2"}
    monkeypatch.setattr(catalog, "export_upstream", changed)
    result = adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))
    assert not result["ok"]
    assert (home / catalog.NAME).read_bytes() == b"user created during export"
    assert not (home / maintenance.RECEIPT_NAME).exists()


@pytest.mark.parametrize("defect", ["bytes", "receipt", "source", "phase"])
def test_committed_journal_tamper_rejected(tmp_path, monkeypatch, pinned_test_thaliris, defect):
    import base64
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    supply(monkeypatch)
    path = intent(tmp_path, home, exe)
    trust = adapter._install_host_hook_trust
    monkeypatch.setattr(adapter, "_install_host_hook_trust", lambda *_: (_ for _ in ()).throw(ValueError("trust unavailable")))
    result = adapter.codex_install(maintenance_contract=path)
    assert not result["ok"] and host_transition.pending(home)
    journal = home / host_transition.NAME
    value = json.loads(journal.read_bytes())
    if defect == "bytes":
        value["after"][catalog.NAME] = base64.b64encode(b"not the planned catalog").decode()
    elif defect == "receipt":
        value["finish"]["model_catalog_record"]["catalog_sha256"] = "0" * 64
    elif defect == "source":
        receipt = json.loads(base64.b64decode(value["after"][maintenance.RECEIPT_NAME]))
        receipt[catalog.RECORD_KEY]["source"]["kind"] = "bundled"
        value["after"][maintenance.RECEIPT_NAME] = base64.b64encode(json.dumps(receipt).encode()).decode()
        value["finish"]["model_catalog_record"]["source"]["kind"] = "bundled"
    else:
        value["finish"]["model_catalog_phase"] = "invalid"
    journal.write_text(json.dumps(value))
    monkeypatch.setattr(adapter, "_install_host_hook_trust", trust)
    before = (home / catalog.NAME).read_bytes()
    result = adapter.codex_install(maintenance_contract=path)
    assert not result["ok"] and host_transition.pending(home)
    assert (home / catalog.NAME).read_bytes() == before


def test_prepared_catalog_generation_rolls_back_before_fresh_plan(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    supply(monkeypatch)
    path = intent(tmp_path, home, exe)
    real_apply = host_transition._apply
    def interrupted(home, values, **kwargs):
        real_apply(home, values, **kwargs)
        if not kwargs.get("rollback"):
            raise RuntimeError("interrupt before commit")
    monkeypatch.setattr(host_transition, "_apply", interrupted)
    result = adapter.codex_install(maintenance_contract=path)
    assert not result["ok"] and host_transition.pending(home)
    assert (home / catalog.NAME).exists()
    monkeypatch.setattr(host_transition, "_apply", real_apply)
    result = adapter.codex_install(maintenance_contract=path)
    assert result["ok"], result
    assert result["native_model_catalog_compatibility"]["status"] == "MANAGED"
    assert not host_transition.pending(home)


def test_observed_export_timeout_preserves_prior_catalog(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    supply(monkeypatch)
    assert adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))["ok"]
    before = (home / catalog.NAME).read_bytes()
    # Restore production exporter and supply a verified fake CLI identity.
    monkeypatch.setattr(catalog, "export_upstream", PRODUCTION_EXPORTER)
    # Full Host tests need their pinned runtime fixture, so verify the exporter
    # timeout directly and plan preserving behavior with its reported failure.
    fake = tmp_path / "codex.exe"
    fake.write_bytes(b"CLI fixture")
    monkeypatch.setattr(catalog.shutil, "which", lambda _: str(fake))
    def timeout(args, **kwargs):
        if args[-1] == "--version":
            return subprocess.CompletedProcess(args, 0, b"codex-cli 0.162.0-alpha.17.2", b"")
        raise subprocess.TimeoutExpired(args, 90)
    monkeypatch.setattr(catalog.subprocess, "run", timeout)
    receipt = json.loads((home / maintenance.RECEIPT_NAME).read_bytes())
    record, result, changed = catalog.plan_install(home, receipt)
    assert record == receipt[catalog.RECORD_KEY] and changed is None
    assert result["status"] == "UPSTREAM_REFRESH_FAILED_PRESERVED"
    assert (home / catalog.NAME).read_bytes() == before


def test_first_incompatible_catalog_is_not_claimed_or_written(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    config = home / "config.toml"
    config.write_bytes(b"# untouched\n")
    raw = observed_catalog().replace(catalog.TARGET.encode(), b"upstream replacement rule")
    supply(monkeypatch, raw)
    record, result, changed = catalog.plan_install(home, {})
    assert record is None and changed is None
    assert result["status"] == "TEMPLATE_INCOMPATIBILITY_PRESERVED"
    assert result["template_compatibility"]["status"] == "TARGET_ABSENT_UNEXPECTED"
    assert config.read_bytes() == b"# untouched\n"
    assert not (home / catalog.NAME).exists()


def test_old_record_partial_absence_is_preserved_by_plan(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    supply(monkeypatch)
    old_record, planned, catalog_bytes = catalog.plan_install(home, {})
    assert old_record and planned["status"] == "PLANNED" and catalog_bytes
    (home / catalog.NAME).write_bytes(catalog_bytes)
    (home / "config.toml").write_bytes(old_record["fragment"].encode())
    receipt = {catalog.RECORD_KEY: old_record}
    catalog_before = (home / catalog.NAME).read_bytes()
    config_before = (home / "config.toml").read_bytes()

    changed = json.loads(observed_catalog())
    changed["models"][0]["model_messages"]["instructions_template"] = "new upstream wording\n"
    raw = json.dumps(changed).encode()
    supply(monkeypatch, raw)
    planned_record, planned, changed_bytes = catalog.plan_install(home, receipt)
    assert planned_record == old_record and changed_bytes is None
    assert planned["status"] == "TEMPLATE_INCOMPATIBILITY_PRESERVED"
    assert planned["template_compatibility"]["status"] == "TARGET_ABSENT_UNEXPECTED"
    assert (home / catalog.NAME).read_bytes() == catalog_before
    assert (home / "config.toml").read_bytes() == config_before


def test_archive_proven_retained_catalog_can_be_reacquired_only_with_missing_field(tmp_path, monkeypatch):
    from thaliris_codex import catalog_recovery

    home = tmp_path / "home"
    home.mkdir()
    supply(monkeypatch)
    retained, planned, original_bytes = catalog.plan_install(home, {})
    assert retained and planned["status"] == "PLANNED" and original_bytes
    (home / catalog.NAME).write_bytes(original_bytes)
    before_config = b"# config has no catalog field\n"
    (home / "config.toml").write_bytes(before_config)
    monkeypatch.setattr(
        catalog_recovery, "retained_record",
        lambda _home, catalog_bytes=None: retained if catalog_bytes in (None, original_bytes) else None,
    )

    record, model_status, new_bytes = catalog.plan_install(home, {})
    assert record is not None and new_bytes == original_bytes
    assert model_status["status"] == "PLANNED"
    assert model_status["retained_backing_reclaimed"] is True
    finish = {"model_catalog_record": record, "model_catalog_status": model_status}
    before = {catalog.NAME: original_bytes, "config.toml": before_config}
    after = {catalog.NAME: new_bytes, "config.toml": before_config}
    catalog.validate_transition(finish, {}, record, before, after, home, install=True)


def test_retained_catalog_reclaim_refuses_changed_or_field_present_state(tmp_path, monkeypatch):
    from thaliris_codex import catalog_recovery

    home = tmp_path / "home"
    home.mkdir()
    supply(monkeypatch)
    retained, _, original_bytes = catalog.plan_install(home, {})
    (home / catalog.NAME).write_bytes(original_bytes + b"user edit")
    (home / "config.toml").write_bytes(b"# config has no catalog field\n")
    monkeypatch.setattr(catalog_recovery, "retained_record", lambda *_args, **_kwargs: retained)
    record, result, changed = catalog.plan_install(home, {})
    assert record is None and changed is None and result["status"] == "USER_CATALOG_PRESERVED"

    (home / catalog.NAME).write_bytes(original_bytes)
    (home / "config.toml").write_text("model_catalog_json = \"custom.json\"\n")
    record, result, changed = catalog.plan_install(home, {})
    assert record is None and changed is None and result["status"] == "USER_CONFIG_PRESERVED"


def test_restored_receipt_reacquires_missing_field_with_exact_helper_proof(tmp_path, monkeypatch):
    from thaliris_codex import catalog_recovery

    home = tmp_path / "home"
    home.mkdir()
    supply(monkeypatch)
    old_record, _, old_bytes = catalog.plan_install(home, {})
    (home / catalog.NAME).write_bytes(old_bytes)
    before_config = b"# restored catalog field is absent\n"
    (home / "config.toml").write_bytes(before_config)
    policy = {
        "format": catalog_recovery.POLICY_FORMAT,
        "project_root": str((tmp_path / "project").absolute()),
        "restored": True,
    }
    ownership = {catalog.RECORD_KEY: old_record, catalog_recovery.POLICY_KEY: policy}
    monkeypatch.setattr(
        catalog_recovery, "retained_record",
        lambda _home, catalog_bytes=None: old_record if catalog_bytes in (None, old_bytes) else None,
    )
    record, model_status, new_bytes = catalog.plan_install(home, ownership)
    assert record is not None and new_bytes == old_bytes
    assert model_status["status"] == "UPDATE_PLANNED"
    assert model_status["restored_field_reacquired"] is True
    finish = {"model_catalog_record": record, "model_catalog_status": model_status}
    before = {catalog.NAME: old_bytes, "config.toml": before_config}
    after = {catalog.NAME: new_bytes, "config.toml": before_config}
    catalog.validate_transition(finish, ownership, record, before, after, home, install=True)

    calls = []
    monkeypatch.setattr(catalog, "apply", lambda _home, _record, **kwargs: (calls.append(kwargs) or catalog.status("MANAGED")))
    monkeypatch.setattr(host_transition, "_write", lambda *_args, **_kwargs: None)
    result = catalog.finish_install(home, {"finish": finish})
    assert result["status"] == "MANAGED"
    assert calls == [{"allow_insert": True}]


def test_old_absent_target_journal_cannot_complete_as_managed(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    # Build a structurally valid historical record whose catalog bytes were the
    # old upstream pass-through after the target disappeared.
    source_bytes = upstream().replace(catalog.TARGET.encode(), b"upstream replacement rule")
    owned_record = {
        "path": str((home / "config.toml").absolute()),
        "catalog_path": str((home / catalog.NAME).absolute()),
        "prior": {"present": False},
        "fragment": catalog.fragment(home, "\n"),
        "catalog_sha256": catalog.digest(source_bytes),
        "source": {"kind": "online", "cli_version": "codex-cli 0.162.0-alpha.17.2",
                   "upstream_sha256": catalog.digest(source_bytes)},
    }
    finish = {
        "model_catalog_record": owned_record,
        "model_catalog_status": catalog.status(
            "MANAGED", template_compatibility=catalog.status("TARGET_ABSENT")
        ),
    }
    with pytest.raises(ValueError, match="incompatible model catalog template cannot be managed"):
        catalog.validate_transition(
            finish, {catalog.RECORD_KEY: owned_record}, owned_record,
            {catalog.NAME: source_bytes}, {catalog.NAME: source_bytes}, home, install=True,
        )


def owned_catalog(home, monkeypatch, *, source="online"):
    complete_supply(monkeypatch, source=source)
    record, planned, raw = catalog.plan_install(home, {}, source=source)
    (home / catalog.NAME).write_bytes(raw)
    assert catalog.apply(home, record, allow_insert=True)["status"] == "MANAGED"
    return record, raw


@pytest.mark.parametrize("change", ["binary", "version", "identity_unknown", "transformation", "roster", "source", "legacy", "future_schema", "source_unavailable"])
def test_reuse_contract_changes_require_real_export(tmp_path, monkeypatch, change):
    initial_source = "bundled" if change == "source" else "online"
    record, old_bytes = owned_catalog(tmp_path, monkeypatch, source=initial_source)
    if change == "binary":
        monkeypatch.setattr(catalog, "current_cli_identity", lambda: {"cli_version": "codex-cli 0.162.2", "cli_sha256": "b" * 64})
    elif change == "version":
        monkeypatch.setattr(catalog, "current_cli_identity", lambda: {"cli_version": "codex-cli 0.162.3", "cli_sha256": "a" * 64})
    elif change == "identity_unknown":
        monkeypatch.setattr(catalog, "current_cli_identity", lambda: None)
    elif change == "transformation":
        monkeypatch.setattr(catalog.inspect, "getsource", lambda _function: "new transformation implementation")
    elif change == "roster":
        monkeypatch.setitem(catalog._MODEL_PROFILES, "online", {
            "matched": catalog._MODEL_PROFILES["online"]["matched"] | {"future-roster-model"},
            "absent": catalog._MODEL_PROFILES["online"]["absent"]})
    elif change == "legacy":
        del record["reuse_contract"]
        del record["source"]["cli_sha256"]
    elif change == "future_schema":
        record["reuse_contract"] = {"format": "thaliris-catalog-reuse-v999", "new_field": True}
    elif change == "source_unavailable":
        def unavailable(_function):
            raise OSError("source not available")
        monkeypatch.setattr(catalog.inspect, "getsource", unavailable)
    calls = []
    def export(home, *, source, **_kwargs):
        calls.append(source)
        raise ValueError("offline")
    monkeypatch.setattr(catalog, "export_upstream", export)
    next_record, result, raw = catalog.plan_install(tmp_path, {catalog.RECORD_KEY: record}, source="online")
    assert calls == ["online"]
    assert next_record == record and raw is None
    assert result["status"] == "UPSTREAM_REFRESH_FAILED_PRESERVED"
    assert result["online_freshness"] == "UNKNOWN"
    assert (tmp_path / catalog.NAME).read_bytes() == old_bytes


@pytest.mark.parametrize("edit", ["catalog", "fragment", "field"])
def test_reuse_never_claims_user_changed_bytes(tmp_path, monkeypatch, edit):
    record, _ = owned_catalog(tmp_path, monkeypatch)
    if edit == "catalog":
        (tmp_path / catalog.NAME).write_bytes(b"user changed")
    else:
        path = tmp_path / "config.toml"
        contents = path.read_text()
        path.write_text(contents.replace(catalog.MARKER, "# user adopted\n") if edit == "fragment" else "")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.is_file()}
    monkeypatch.setattr(catalog, "export_upstream", lambda *_args, **_kwargs: pytest.fail("user bytes bypass export"))
    _, result, raw = catalog.plan_install(tmp_path, {catalog.RECORD_KEY: record})
    assert result["status"] == "USER_CHANGED_PRESERVED" and raw is None
    assert before == {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.is_file()}


@pytest.mark.parametrize("source", ["online", "bundled"])
def test_freshness_is_current_operation_evidence(tmp_path, monkeypatch, source):
    complete_supply(monkeypatch, source=source)
    record, selected, raw = catalog.plan_install(tmp_path, {}, source=source)
    assert selected["online_freshness"] == ("VERIFIED" if source == "online" else "UNKNOWN")
    (tmp_path / catalog.NAME).write_bytes(raw)
    assert catalog.apply(tmp_path, record, allow_insert=True)["online_freshness"] == "UNKNOWN"
    transition = {"finish": {"model_catalog_record": record, "model_catalog_status": selected}}
    # The field is already present; this path does not need a journal write.
    transition["finish"]["model_catalog_status"] = selected | {"status": "MANAGED"}
    assert catalog.finish_install(tmp_path, transition)["online_freshness"] == selected["online_freshness"]
    reused, selected, changed = catalog.plan_install(tmp_path, {catalog.RECORD_KEY: record}, source=source)
    assert reused == record and changed is None and selected["compatible_reuse"]
    assert selected["online_freshness"] == "UNKNOWN"
    transition["finish"]["model_catalog_status"] = selected
    assert catalog.finish_install(tmp_path, transition)["online_freshness"] == "UNKNOWN"


@pytest.mark.parametrize("defect", ["receipt", "bytes", "freshness", "transformation"])
def test_reuse_journal_requires_exact_compatible_generation(tmp_path, monkeypatch, defect):
    record, raw = owned_catalog(tmp_path, monkeypatch)
    _, selected, _ = catalog.plan_install(tmp_path, {catalog.RECORD_KEY: record})
    previous = {catalog.RECORD_KEY: deepcopy(record)}
    before = {catalog.NAME: raw}
    after = {catalog.NAME: raw}
    if defect == "receipt":
        record["source"]["upstream_sha256"] = "b" * 64
    elif defect == "bytes":
        before[catalog.NAME] = b"old different bytes"
    elif defect == "freshness":
        selected["online_freshness"] = "VERIFIED"
    elif defect == "transformation":
        monkeypatch.setattr(catalog.inspect, "getsource", lambda _fn: "changed")
    finish = {"model_catalog_record": record, "model_catalog_status": selected}
    with pytest.raises(ValueError, match="reuse lacks unchanged compatibility evidence"):
        catalog.validate_transition(finish, previous, record, before, after, tmp_path, install=True)


def test_cli_identity_requires_stable_binary_and_version(tmp_path, monkeypatch):
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"binary one")
    monkeypatch.setattr(catalog.shutil, "which", lambda _name: str(exe))
    def version(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, b"codex-cli 0.162.2\n", b"")
    monkeypatch.setattr(catalog.subprocess, "run", version)
    assert catalog.current_cli_identity() == {"cli_version": "codex-cli 0.162.2", "cli_sha256": catalog.digest(exe.read_bytes())}
    def replaced(args, **kwargs):
        exe.write_bytes(b"binary two")
        return version(args, **kwargs)
    monkeypatch.setattr(catalog.subprocess, "run", replaced)
    assert catalog.current_cli_identity() is None
    monkeypatch.setattr(catalog.shutil, "which", lambda _name: str(tmp_path / "codex.cmd"))
    assert catalog.current_cli_identity() is None
    script = tmp_path / "codex"
    script.write_bytes(b"#!/usr/bin/env node\nrequire('codex')\n")
    monkeypatch.setattr(catalog.shutil, "which", lambda _name: str(script))
    assert catalog.current_cli_identity() is None


@pytest.mark.parametrize("reported,returncode", [
    (b"codex 2.0 preview\n", 0), (b"", 0), (b"codex-cli 0.162.2\n", 3), (b"line one\nline two\n", 0),
])
def test_unparseable_version_is_provenance_unknown_not_a_block(tmp_path, monkeypatch, reported, returncode):
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"binary one")
    monkeypatch.delenv("THALIRIS_CODEX_EXECUTABLE", raising=False)
    monkeypatch.setattr(catalog.shutil, "which", lambda _name: str(exe))
    monkeypatch.setattr(catalog.subprocess, "run",
                        lambda args, **kwargs: subprocess.CompletedProcess(args, returncode, reported, b""))
    identity = catalog.current_cli_identity()
    expected = reported.decode().strip() if returncode == 0 and reported.strip() and b"\nline" not in reported else "UNKNOWN"
    assert identity == {"cli_version": expected, "cli_sha256": catalog.digest(b"binary one")}
    # Reuse stays bound to the binary bytes, never to the version line.
    assert catalog.reuse_contract("online", identity)["cli_sha256"] == catalog.digest(b"binary one")


def test_cli_identity_honors_the_adapter_executable_override(tmp_path, monkeypatch):
    selected = tmp_path / "selected" / "codex.exe"
    selected.parent.mkdir()
    selected.write_bytes(b"selected binary")
    monkeypatch.setattr(catalog.shutil, "which", lambda name: str(tmp_path / "other.exe") if name == "codex" else None)
    monkeypatch.setenv("THALIRIS_CODEX_EXECUTABLE", str(selected))
    monkeypatch.setattr(catalog.subprocess, "run",
                        lambda args, **kwargs: subprocess.CompletedProcess(args, 0, b"codex-cli 0.169.0\n", b""))
    assert catalog.current_cli_identity() == {"cli_version": "codex-cli 0.169.0",
                                              "cli_sha256": catalog.digest(b"selected binary")}


@pytest.mark.parametrize("cli_version,client_version,fresh", [
    ("codex 2.0 preview", "0.171.0", True),   # unparseable line: the cache's own key decides
    ("", "0.171.0", True),                    # missing line
    ("codex-cli 0.171.0-alpha.5", "0.171.0", True),
    ("codex-cli 0.171.0-alpha.5", "0.170.0", False),  # parsed version contradicts the cache
    ("codex 2.0 preview", "", False),         # the cache carries no key at all
    ("codex 2.0 preview", None, False),
])
def test_online_cache_key_comes_from_the_isolated_cache(tmp_path, monkeypatch, cli_version, client_version, fresh):
    home = tmp_path / "home"
    home.mkdir()
    exe = tmp_path / "codex.exe"
    exe.write_bytes(b"new CLI")
    monkeypatch.delenv("THALIRIS_CODEX_EXECUTABLE", raising=False)
    monkeypatch.setattr(catalog.shutil, "which", lambda _name: str(exe))

    def run(args, **kwargs):
        if args[-1] == "--version":
            return subprocess.CompletedProcess(args, 0, (cli_version + "\n").encode(), b"")
        isolated = catalog.Path(kwargs["env"]["CODEX_HOME"])
        cache = {"fetched_at": datetime.now(timezone.utc).isoformat(), "identity": "provider-auth-opaque",
                 "models": json.loads(upstream())["models"]}
        if client_version is not None:
            cache["client_version"] = client_version
        (isolated / "models_cache.json").write_text(json.dumps(cache))
        return subprocess.CompletedProcess(args, 0, upstream(), b"")

    monkeypatch.setattr(catalog.subprocess, "run", run)
    if not fresh:
        with pytest.raises(ValueError, match="ONLINE_FRESHNESS_UNVERIFIED"):
            catalog.export_upstream(home, source="online")
        return
    raw, evidence = catalog.export_upstream(home, source="online")
    assert raw == upstream()
    assert evidence["online_freshness"] == "VERIFIED"
    assert evidence["cli_version"] == (cli_version or "UNKNOWN")
    assert evidence["cli_sha256"] == catalog.digest(b"new CLI")


def test_committed_reuse_rechecks_cli_identity_on_replay(tmp_path, monkeypatch, pinned_test_thaliris):
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    complete_supply(monkeypatch)
    installed = adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))
    assert installed["ok"]
    # Hook-shape evidence is reported at install time; UNKNOWN never blocks
    # (conftest models no Host binary for this report).
    assert installed["host_hook_shape"]["status"] == "UNKNOWN"
    assert installed["host_hook_shape"]["runtime_refusal"] == "NEVER"
    # c-F5: the report names the probed binary and leaves other Host binaries UNKNOWN.
    assert installed["config_capability_probe"]["other_host_binaries"] == "UNKNOWN"
    before = (home / catalog.NAME).read_bytes()
    trust = adapter._install_host_hook_trust
    monkeypatch.setattr(adapter, "_install_host_hook_trust", lambda *_args: (_ for _ in ()).throw(ValueError("temporary trust failure")))
    path = intent(tmp_path, home, exe)
    result = adapter.codex_install(maintenance_contract=path)
    assert not result["ok"] and host_transition.pending(home)
    monkeypatch.setattr(catalog, "current_cli_identity", lambda: {"cli_version": "codex-cli 0.162.2", "cli_sha256": "b" * 64})
    monkeypatch.setattr(adapter, "_install_host_hook_trust", trust)
    result = adapter.codex_install(maintenance_contract=path)
    assert not result["ok"] and not result["catalog_goal_met"]
    assert result["native_model_catalog_compatibility"]["status"] == "VERSION_SUPPORT_UNKNOWN"
    assert result["native_model_catalog_compatibility"]["online_freshness"] == "UNKNOWN"
    assert (home / catalog.NAME).read_bytes() == before


def test_legacy_catalog_gains_reuse_evidence_only_after_real_export(tmp_path, monkeypatch):
    supply(monkeypatch)
    old, _, raw = catalog.plan_install(tmp_path, {})
    assert "reuse_contract" not in old
    (tmp_path / catalog.NAME).write_bytes(raw)
    assert catalog.apply(tmp_path, old, allow_insert=True)["status"] == "MANAGED"
    complete_supply(monkeypatch)
    exporter = catalog.export_upstream
    calls = []
    def export(*args, **kwargs):
        calls.append(True)
        return exporter(*args, **kwargs)
    monkeypatch.setattr(catalog, "export_upstream", export)
    new, selected, raw = catalog.plan_install(tmp_path, {catalog.RECORD_KEY: old})
    assert new["reuse_contract"] and calls == [True]
    assert selected["online_freshness"] == "VERIFIED"
    assert raw == (tmp_path / catalog.NAME).read_bytes()
    same, selected, raw = catalog.plan_install(tmp_path, {catalog.RECORD_KEY: new})
    assert same == new and raw is None and selected["compatible_reuse"]
    assert calls == [True]


def test_unrelated_runtime_update_reuses_catalog_while_offline(tmp_path, monkeypatch, pinned_test_thaliris):
    import shutil
    exe, _ = pinned_test_thaliris
    home = tmp_path / "home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    complete_supply(monkeypatch)
    assert adapter.codex_install(maintenance_contract=intent(tmp_path, home, exe))["ok"]
    path = home / catalog.NAME
    before = path.read_bytes(), path.stat().st_mtime_ns
    second_runtime = tmp_path / "second-runtime"
    shutil.copytree(exe.parent.parent, second_runtime)
    new_exe = second_runtime / "Scripts" / exe.name
    monkeypatch.setattr(adapter, "_host_install_executable", lambda *_args: (new_exe, catalog.digest(new_exe.read_bytes()), None))
    monkeypatch.setattr(catalog, "export_upstream", lambda *_args, **_kwargs: pytest.fail("offline update must reuse compatible catalog"))
    result = adapter.codex_install(maintenance_contract=intent(tmp_path, home, new_exe))
    assert result["ok"] and result["changed"] and result["catalog_goal_met"], result
    assert result["native_model_catalog_compatibility"]["compatible_reuse"]
    assert result["native_model_catalog_compatibility"]["online_freshness"] == "UNKNOWN"
    assert before == (path.read_bytes(), path.stat().st_mtime_ns)
