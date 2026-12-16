"""Native delivery, critique and exact receipt-less migration witnesses."""
import hashlib
import json
import tomllib

import pytest

from thaliris_codex import codex_adapter as adapter
from thaliris_codex import dispatch, roles


def _assert_technical(profile):
    text = profile["developer_instructions"]
    assert "Technical work and evidence only. Return creative or aesthetic decisions to Controller." in text
    for field in ("description", "developer_instructions"):
        for cue in ("work=creative", "work=critique", "original work", "original choices",
                    "audience", "intended pace", "judge aesthetic quality", "choice most worth changing"):
            assert cue not in profile[field]


@pytest.mark.parametrize("constraint", [None, "luna-only"])
def test_delivery_and_critique_stay_with_their_assigned_roles(constraint):
    for name, (model, effort, role) in roles.agent_profiles(constraint).items():
        raw = adapter._agent_profile(name[:-5], role, model, effort)
        profile = tomllib.loads(raw.decode())
        text = profile["developer_instructions"]
        assert "Keep raw material local" in text
        assert "conflicts and gaps" in text
        assert ("real inputs" in text and "end to end" in text) == (role in {"implementer", "focused-implementer"})
        if role in {"focused-implementer", "reviewer"}:
            work = "creative" if role == "focused-implementer" else "critique"
            if model is None or (model, effort) == ("gpt-6.3-astra", "xhigh"):
                assert f"Only when the parent handoff selects work={work} (gpt-6.3-astra high+)" in text
                assert "Otherwise stay technical and return creative or aesthetic decisions to Controller." in text
                assert "intended pace" in text and "audience" in text
                if work == "creative":
                    assert "original choices" in text and "check again" in text
                else:
                    assert "Separate taste from technical defects" in text
            else:
                _assert_technical(profile)
            if role == "reviewer":
                assert "Read only" in text and "positive evidence" in text
            else:
                assert "transitions in motion" in text
        else:
            assert "work=creative" not in text and "work=critique" not in text
            assert "intended pace" not in text
        if role == "implementer":
            assert "authorized workflow" in text and "observed final state" in text
        elif role == "investigator":
            assert "supplied rules only" in text and "leave taste judgments open" in text


@pytest.mark.parametrize("work", ["creative", "critique"])
@pytest.mark.parametrize("model,effort", [
    ("gpt-6.3-astra", "medium"), ("gpt-6.3-astra", None), ("gpt-6.4-astra", "high"),
    ("gpt-6.2-sol", "xhigh"), ("gpt-6-luna", "xhigh"), (None, "high"),
])
def test_fixed_ineligible_route_never_invites_taste_work(work, model, effort):
    role = dispatch.WORK_ROLES[work]
    assert dispatch.route_conflict(work, model, effort)
    raw = adapter._agent_profile(f"thaliris-{role}", role, model, effort)
    _assert_technical(tomllib.loads(raw.decode()))


def test_delivery_predecessor_ownership_is_filename_bound():
    # bdbafe5f9447abc41df77de00fc7e6b9fac96041, Git blobs e0b89417 (roles)
    # and 17668cef (adapter). SHA-256 of both independently rendered tables,
    # default bytes also checked against the eleven committed TOMLs.
    profiles = adapter._DELIVERY_PREDECESSOR_PROFILE_HASHES
    assert hashlib.sha256(json.dumps(profiles, sort_keys=True).encode()).hexdigest() == (
        "353cada540fd2f8edea65905ea3061a670b637da528ec66f5835ebb2ce3c19ca"
    )
    for table in profiles.values():
        for name, digest in table.items():
            assert {key for key, hashes in adapter._KNOWN_GENERATED_AGENT_PROFILE_HASHES.items()
                    if digest in hashes} == {name}
    # Committed docs/thaliris-role-packs.md (Git blob 64d1628b).
    assert "2f3197324e2cfbca6b6db34f823e5a352ff48ee68d4096f1db6fbc737228c6f5" in adapter._KNOWN_GENERATED_ROLE_PACK_HASHES
