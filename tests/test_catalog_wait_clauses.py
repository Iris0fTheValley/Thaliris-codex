"""Exact official 0.170.0 paragraphs, including the independent user-input example."""
import json
from datetime import datetime, timezone
from pathlib import Path
import subprocess

import pytest

from thaliris_codex import model_catalog_config as catalog


TEXT = json.loads((Path(__file__).parent / "fixtures/catalog-wait-0170.json").read_bytes())
CADENCE = ", and should not be left without a commentary update for more than 60 seconds during ongoing work"
INTERVAL = " (generally 60 seconds by default)"


@pytest.mark.parametrize("variant,clause", [("old", CADENCE), ("new_online", INTERVAL), ("new_bundled", INTERVAL)])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_exact_policy_spans_preserve_every_other_json_byte(variant, clause, newline):
    prefix = "🌱 / héllo" + newline
    legal = TEXT["user_input"] + newline + "Keep timeout=60000, 60 s and 60 seconds." + newline
    # Exact official paragraph quoted outside its section, and near matches inside.
    neighbors = (TEXT[variant] + newline + "## Intermediate commentary" + newline
                 + "```text" + newline + TEXT[variant] + newline + "```" + newline
                 + "Quoted: " + TEXT[variant] + newline + TEXT[variant] + " (custom)" + newline)
    target = TEXT["blocking"] + newline
    before = prefix + legal + neighbors + TEXT[variant] + newline + target + "end"
    after = prefix + legal + neighbors + TEXT[variant].replace(clause, "") + newline + "end"

    def wire(selected):
        model = {"slug": "new-model", "base_instructions": selected, "metadata": {"base_instructions": before},
                 "model_messages": {"instructions_template": selected, "instructions_variables": {"quoted": before}}}
        raw = json.dumps({"models": [model], "other": before, "limit": 60000}, indent="\t")
        # Noncanonical escapes inside and outside the edited strings must survive.
        return (raw.replace("/", r"\/").replace("end", r"\u0065nd").replace("60", r"\u00360", 1)
                + "\r\n").encode()

    actual, result = catalog.patch_catalog(wire(before))
    assert result["removed_spans"] == 4
    assert (result["patched_templates"], result["patched_base_instructions"]) == (1, 1)
    assert actual == wire(after)


@pytest.mark.parametrize("base", [None, "", "A user-defined fallback with 60 seconds.", TEXT["user_input"]])
def test_absent_and_unrelated_base_text_preserved(base):
    value = {"models": [{"slug": "new-model", "base_instructions": base,
                         "model_messages": {"instructions_template": TEXT["blocking"]}}]}
    patched, result = catalog.patch_catalog(json.dumps(value).encode())
    assert result["patched_base_instructions"] == 0
    assert json.loads(patched)["models"][0]["base_instructions"] == base


def test_duplicate_commentary_refuses_whole_catalog():
    base = "## Intermediate commentary\n" + (TEXT["old"] + "\n") * 2
    model = {"slug": "test", "base_instructions": base, "model_messages": {"instructions_template": TEXT["blocking"]}}
    patched, result = catalog.patch_catalog(json.dumps({"models": [model]}).encode())
    assert patched is None
    assert (result["status"], result["field"]) == ("TARGET_MULTIPLE_MATCHES", "base_instructions")


@pytest.mark.parametrize("messages", [None, {}, {"instructions_template": None}])
def test_model_with_only_fallback_instructions(messages):
    base = "## Intermediate commentary\n" + TEXT["old"] + "\n" + TEXT["blocking"] + "\n"
    model = {"slug": "fallback", "base_instructions": base, "model_messages": messages}
    patched, result = catalog.patch_catalog(json.dumps({"models": [model]}).encode())
    assert result["patched_base_instructions"] == 1 and result["patched_templates"] == 0
    assert json.loads(patched)["models"] == [
        {**model, "base_instructions": "## Intermediate commentary\n" + TEXT["old"].replace(CADENCE, "") + "\n"}]


def test_legacy_receipt_reexports_fresh_source_for_both_fields(tmp_path, monkeypatch):
    model = {"slug": "new-model"}
    text = "## Intermediate commentary\n" + TEXT["new_online"] + "\n" + TEXT["blocking"] + "\n"
    model.update(base_instructions=text, model_messages={"instructions_template": text})
    raw = json.dumps({"models": [model]}).encode()
    identity = {"kind": "online", "cli_version": "codex-cli 0.170.0", "cli_sha256": "a" * 64}
    monkeypatch.setattr(catalog, "export_upstream", lambda *_args, **_kwargs: (raw, identity))
    monkeypatch.setattr(catalog, "current_cli_identity", lambda: identity)
    record, _, current = catalog.plan_install(tmp_path, {})
    model["model_messages"]["instructions_template"] = text.replace(TEXT["blocking"] + "\n", "")
    old = json.dumps({"models": [model]}).encode()
    record["catalog_sha256"] = catalog.digest(old)
    record["reuse_contract"]["transformation_sha256"] = "0" * 64
    (tmp_path / catalog.NAME).write_bytes(old)
    (tmp_path / "config.toml").write_text(record["fragment"], newline="")
    updated, status, planned = catalog.plan_install(tmp_path, {catalog.RECORD_KEY: record})
    assert status["status"] == "UPDATE_PLANNED" and planned == current
    assert status["template_compatibility"]["removed_spans"] == 4
    assert updated["reuse_contract"] != record["reuse_contract"]
    assert (tmp_path / catalog.NAME).read_bytes() == old


def test_export_rejects_disagreement_with_a_supplied_cache_base(tmp_path, monkeypatch):
    executable = tmp_path / "codex.exe"
    executable.write_bytes(b"test binary")
    monkeypatch.setattr(catalog, "_executable", lambda: str(executable))

    def export(args, **kwargs):
        if args[-1] == "--version":
            return subprocess.CompletedProcess(args, 0, b"codex-cli 0.170.0", b"")
        model = {"slug": "test", "base_instructions": "cached",
                 "model_messages": {"instructions_template": TEXT["blocking"]}}
        cache = {"models": [model], "identity": "isolated", "client_version": "0.170.0",
                 "fetched_at": datetime.now(timezone.utc).isoformat()}
        (Path(kwargs["env"]["CODEX_HOME"]) / "models_cache.json").write_text(json.dumps(cache))
        raw = json.dumps({"models": [dict(model, base_instructions="different")]}).encode()
        return subprocess.CompletedProcess(args, 0, raw, b"")

    monkeypatch.setattr(subprocess, "run", export)
    with pytest.raises(ValueError, match="ONLINE_CACHE_EXPORT_MISMATCH"):
        catalog.export_upstream(tmp_path, source="online")
