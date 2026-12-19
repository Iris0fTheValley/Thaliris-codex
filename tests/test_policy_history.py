"""Keep lazy policy refresh safe across releases, even without Git at runtime."""
from hashlib import sha256
import json

from thaliris_codex import codex_adapter, controller_instructions, profile_history
from thaliris_codex.policy_history import HISTORY


def test_pre_receipt_ownership_and_constraint_evidence_match_62e583e():
    # Fingerprints of the effective filename index and the two narrower
    # installation indexes from an independent archive of 62e583e. New
    # installs carry receipts and need no changes to these fallback sets.
    profiles = {name: sorted(entries) for name, entries in profile_history.WITNESSES.items()}
    assert sha256(json.dumps(profiles, sort_keys=True).encode()).hexdigest() == (
        "16a9b24d1bc0aeeec2fd8729a4e1d08e856c280cfee36c02a3c8815744244a97"
    )
    modes = {
        mode: {name: [h for h in hashes if profile_history.installation_modes(name, h)[index]]
               for name, hashes in profiles.items()}
        for index, mode in enumerate(("default", "luna-only"))
    }
    assert sha256(json.dumps(modes, sort_keys=True).encode()).hexdigest() == (
        "f39a8dd38553241c84816a44b308a7499ccdddc64a6ecc375e31b0c80065e48e"
    )


def test_every_current_render_is_pinned_for_the_next_upgrade():
    outputs = {
        "controller": controller_instructions.render().encode("utf-8"),
        "registry": codex_adapter._role_registry_document(),
        "packs": codex_adapter.render_role_packs().encode("utf-8"),
    }
    for key, data in outputs.items():
        assert sha256(data).hexdigest() in HISTORY[key], key

    for newline in ("\n", "\r\n"):
        document = codex_adapter._managed_agents("project text" + newline)
        start, end = codex_adapter._managed_span(document, "AGENTS.md")
        span = document[start:end]
        assert span == codex_adapter.render_managed().removesuffix("\n").replace("\n", newline)
        assert sha256(span.encode("utf-8")).hexdigest() in HISTORY["agents"]


def test_historical_outputs_stay_scoped_to_their_own_artifact():
    # Independent renders of commit 35a421f8a6e21973d8bd96abd67385970a9207ef.
    historical = {
        "controller": "3061698dfd5cc214ac0139894f3a04eab66706702d8304102e48eaeb53ebb210",
        "registry": "ef8c5d98dcb8e18b759818702dd7f2efe6d3a4f2b1addccc42ebb97bd03e527b",
        "packs": "384d0c4e1eea4c5a5e271e4e6b478960510a3ad7d982d92fba426295ad715cad",
        "agents": "af0649f69f8b80c8e08cdcdbbb1aa4ea09955d450a6532e84a28786cef17013b",
    }
    assert HISTORY.keys() == historical.keys()
    for key, digest in historical.items():
        assert digest in HISTORY[key]
        for other in HISTORY.keys() - {key}:
            assert HISTORY[key].isdisjoint(HISTORY[other])

    # 981bf6d's tracked AGENTS span was not its generated output.
    assert "78995c51c3ecc284a67a624770a8e2c049d1779160633c459ada7f5541208c45" not in HISTORY["agents"]
