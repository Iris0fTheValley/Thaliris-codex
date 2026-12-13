import json
import sys

import pytest

from tests.test_model_catalog_config import owned_catalog


@pytest.fixture
def spawn(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    from scripts import verify_native_spawn_runtime
    return verify_native_spawn_runtime


def test_bundled_needs_no_host_receipt(tmp_path, spawn):
    raw = json.dumps({"models": [{"slug": spawn.EXPECTED_MODEL}]}).encode()
    assert spawn._catalog_for_role(raw, tmp_path) == (raw, "bundled")


@pytest.mark.parametrize("models", [None, [], [None], [{"slug": "other"}], [{"slug": "target", "visibility": "hide"}]])
def test_missing_model_is_unknown(tmp_path, spawn, monkeypatch, models):
    monkeypatch.setattr(spawn, "EXPECTED_MODEL", "target")
    with pytest.raises(spawn.native.RuntimeUnknownError, match="target"):
        spawn._catalog_for_role(json.dumps({"models": models}).encode(), tmp_path)


@pytest.mark.parametrize("change", [None, "cli", "catalog", "config", "pending", "role"])
def test_managed_catalog_requires_matching_proof(tmp_path, spawn, monkeypatch, change):
    catalog = spawn.catalog
    record, raw = owned_catalog(tmp_path, monkeypatch)
    monkeypatch.setattr(spawn, "EXPECTED_MODEL", "missing" if change == "role" else "gpt-6-astra")
    (tmp_path / spawn.runtime_identity.MANIFEST_NAME).write_bytes(b"fixture")
    monkeypatch.setattr(spawn.native.host_maintenance, "ownership", lambda *_: {catalog.RECORD_KEY: record})
    if change == "cli":
        monkeypatch.setattr(catalog, "current_cli_identity", lambda: {
            "cli_version": "codex-cli 0.162.2", "cli_sha256": "b" * 64})
    elif change == "catalog":
        (tmp_path / catalog.NAME).write_bytes(raw + b" ")
    elif change == "config":
        (tmp_path / "config.toml").write_bytes(b"")
    elif change == "pending":
        (tmp_path / spawn.native.host_transition.NAME).touch()
    if change is None:
        assert spawn._catalog_for_role(b'{"models":[]}', tmp_path) == (raw, "managed")
    else:
        with pytest.raises(spawn.native.RuntimeUnknownError):
            spawn._catalog_for_role(b'{"models":[]}', tmp_path)


def test_bundle_requires_independent_digest(tmp_path, spawn):
    with pytest.raises(ValueError, match="Supply both"):
        spawn.verify(bundle=tmp_path)
    with pytest.raises(ValueError, match="Supply both"):
        spawn.verify(manifest_sha256="a" * 64)
    (tmp_path / "release.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        spawn._bundle_candidate(tmp_path, tmp_path, "a" * 64)
    assert not (tmp_path / "cache").exists()
