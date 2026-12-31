"""Native delivery, critique and exact receipt-less migration witnesses."""
import hashlib
import json
import tomllib

import pytest

from tests.support.history import historical_profile_modes, historical_profiles
from thaliris_codex import codex_adapter as adapter
from thaliris_codex import controller_instructions, dispatch, roles


def _assert_technical(profile):
    text = profile["developer_instructions"]
    assert "Technical work and evidence only. Return creative or aesthetic decisions to Controller." in text
    for field in ("description", "developer_instructions"):
        for cue in ("work=ideate", "work=creative", "work=critique", "original work", "original choices",
                    "audience", "intended pace", "judge aesthetic quality", "choice most worth changing"):
            assert cue not in profile[field]


@pytest.mark.parametrize("constraint", [None, "luna-only"])
def test_delivery_and_critique_stay_with_their_assigned_roles(constraint):
    for name, (model, effort, role) in roles.agent_profiles(constraint).items():
        raw = adapter._agent_profile(name[:-5], role, model, effort)
        profile = tomllib.loads(raw.decode())
        text = profile["developer_instructions"]
        if role in roles.EXTERNAL_RELAYS:
            assert "verbatim in FINAL" in text and "work=" not in text
            assert "runOwnedChecks" not in text and "runOwnedSteps" not in text and "Message the parent" not in text
            continue
        mission, output = text.split("### Output Contract")
        assert "execution-wait --tool-source" in mission
        if role in {"implementer", "focused-implementer", "investigator", "reviewer", "verifier"}:
            assert mission.index("execution-wait --tool-source") < mission.index("runOwnedChecks")
            assert "finite noninteractive work" in mission and "native loops" in mission
            assert "runOwnedSteps for branches" in mission
            assert "Stop on surprises" in mission and "inspect originals" in mission
            assert "Reuse valid results without losing coverage" in mission
        else:
            assert "runOwnedChecks" not in text and "runOwnedSteps" not in text
        assert "Keep raw material local and retrievable" in output
        assert "early only if a pending decision could change" in output
        assert "better option, conflict, blocker" in output
        assert "conflicts and gaps once in FINAL" in output
        assert "Skip progress pings and duplicate summaries" in output
        assert ("real inputs" in text and "end to end" in text) == (role in {"implementer", "focused-implementer"})
        if role in {"implementer", "focused-implementer"}:
            assert "proven local defaults" in mission and "better fit within scope" in mission
            assert "Test user paths" in mission and "fix local defects and verify the result" in mission
        if role in {"focused-implementer", "reviewer"}:
            if model is None or (model, effort) == ("gpt-6.3-astra", "xhigh"):
                works = ("creative",) if role == "focused-implementer" else ("ideate", "critique")
                for work in works:
                    cue = f"Only when the parent handoff selects work={work} (gpt-6.3-astra high+)"
                    assert text.index(cue) < text.index("For technical assignments only")
                    assert f"work={work}" in profile["description"]
                assert "Otherwise stay technical and return creative or aesthetic decisions to Controller." in text
                assert "intended pace" in text and "audience" in text
                assert "lead with the proposal, piece or critique" in text
                if role == "focused-implementer":
                    assert "original choices" in text and "check again" in text
                    assert "Respect reserved decisions" in text and "effect falls short" in text
                    assert "full goal beyond any prototype" in text
                    assert "premise" in text and "execution" in text and "within scope" in text
                else:
                    assert "distinct directions" in text and "tension in the brief" in text
                    assert "Give each a defining moment, risk and cheap test" not in text
                    assert "Leave selection and production open" in text
                    assert "serves or misses its intent" in text and "Cite what you experienced" in text
                    assert "Separate taste from technical defects" in text
                    assert "first impression" in text and "only audience material" in text
                    assert "Return your reading before seeking context" in text
            else:
                _assert_technical(profile)
            if role == "reviewer":
                assert "Read only" in text and "positive evidence" in text
            else:
                assert "transitions in motion" in text
        else:
            assert all(f"work={work}" not in text for work in ("ideate", "creative", "critique"))
            assert "intended pace" not in text
        if role == "implementer":
            assert "authorized workflow" in text and "observed final state" in text
        elif role == "investigator":
            assert "supplied rules only" in text and "leave taste judgments open" in text


def test_detailed_procedures_preserve_failure_evidence_and_native_fallback():
    procedures = roles.demand_role_procedures()
    for cue in ("candidate, inputs and relevant conditions", "skipped cases or warnings",
                "original tool observations", "expected output", "no decision intervenes",
                "helper is unavailable", "Never relaunch", "source the parent can reopen"):
        assert cue in procedures
    for detail in (procedures, controller_instructions.render(section="completion")):
        for cue in ("native loop", "runOwnedChecks", "runOwnedSteps", "complete exit-zero output",
                    "Stop on surprises", "load(evidence_key)[i]", "evidence[i]"):
            assert cue in detail
    assert "runOwnedSteps" not in controller_instructions.resident("runner")


@pytest.mark.parametrize("work", ["ideate", "creative", "critique"])
@pytest.mark.parametrize("model,effort", [
    ("gpt-6.3-astra", "medium"), ("gpt-6.3-astra", None), ("gpt-6.4-astra", "high"),
    ("gpt-6.2-sol", "xhigh"), ("gpt-6-luna", "xhigh"), (None, "high"),
])
def test_fixed_ineligible_route_never_invites_taste_work(work, model, effort):
    role = dispatch.WORK_ROLES[work]
    assert dispatch.route_conflict(work, model, effort)
    raw = adapter._agent_profile(f"thaliris-{role}", role, model, effort)
    _assert_technical(tomllib.loads(raw.decode()))


def test_creative_predecessor_ownership_is_filename_bound():
    # Independent render of archive a8f48f8bb5, changed outputs only.
    profiles = historical_profiles("a8f48f8")
    assert hashlib.sha256(json.dumps(profiles, sort_keys=True).encode()).hexdigest() == (
        "c81c58497aa80b25a48b74d7c1e0808d22d8a40394429c8df669eec9b4d03427"
    )
    for name, digest in profiles.items():
        assert {key for key, hashes in adapter.profile_history.WITNESSES.items()
                if digest in hashes} == {name}


def test_lean_predecessor_ownership_is_filename_bound():
    # Independent render of archive 538c38f04c3f9e48e14571ea02ea94398bb0df6e.
    # Default bytes also verified against all eleven committed native TOMLs.
    profiles = historical_profile_modes("538c38f")
    assert hashlib.sha256(json.dumps(profiles, sort_keys=True).encode()).hexdigest() == (
        "e2fdef4d9a253a9176b28ac1dcaabbc280ee93461d3d22178cccac816920343b"
    )
    for table in profiles.values():
        for name, digest in table.items():
            assert {key for key, hashes in adapter.profile_history.WITNESSES.items()
                    if digest in hashes} == {name}
    assert "29d609a7040190a99070c0218203488be92625e5e6330ab86b965611acae9705" in adapter.HISTORY["packs"]


def test_delivery_predecessor_ownership_is_filename_bound():
    # bdbafe5f9447abc41df77de00fc7e6b9fac96041, Git blobs e0b89417 (roles)
    # and 17668cef (adapter). SHA-256 of both independently rendered tables,
    # default bytes also checked against the eleven committed TOMLs.
    profiles = historical_profile_modes("bdbafe5f")
    assert hashlib.sha256(json.dumps(profiles, sort_keys=True).encode()).hexdigest() == (
        "353cada540fd2f8edea65905ea3061a670b637da528ec66f5835ebb2ce3c19ca"
    )
    for table in profiles.values():
        for name, digest in table.items():
            assert {key for key, hashes in adapter.profile_history.WITNESSES.items()
                    if digest in hashes} == {name}
    # Committed docs/thaliris-role-packs.md (Git blob 64d1628b).
    assert "2f3197324e2cfbca6b6db34f823e5a352ff48ee68d4096f1db6fbc737228c6f5" in adapter.HISTORY["packs"]
