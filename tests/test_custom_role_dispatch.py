"""Custom roles follow the actual managed selection, including opaque handoffs."""
import json

import pytest

from thaliris_codex import lifecycle, work_prompts
from tests.test_dispatch_by_work import register, updated
from tests.test_dispatch_retry import attempt, _recover, _dispose_from_denial
from tests.test_evidence_continuity_adapter import _event, _identity, _register_requirement, evidence_task
from tests.test_work_prompts import correlate, read


def define(base, text="Check provenance"):
    path = base / ".thaliris/roles/archivist.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'work="facts"\ndescription="Find original sources"\ninstructions="{text}"', encoding="utf8")


@pytest.mark.parametrize("late", [True, False])
def test_scoped_role_binding(evidence_task, late):
    root, _ = evidence_task
    define(work_prompts._home(), "Global only")
    define(root)
    _register_requirement(root)
    result = register(root, {"custom_role": "archivist"})
    assert result["next_dispatch"]["expected_agent_type"] == "thaliris-investigator"
    assert "Check provenance" not in json.dumps(result)
    compact = lifecycle.handle_hook(root, "SessionStart", _event(source="compact", cwd=str(root)))
    assert "Find original sources" in compact and "Check provenance" not in compact
    request = attempt("original")
    assert updated(root, request)["model"] == "gpt-6.2-sol"
    child = _identity("investigator", "recipient")
    if late:
        assert not lifecycle.handle_hook(root, "SubagentStart", child)
        correlate(root, request)
        output = lifecycle.handle_hook(root, "PreToolUse", read(child))
    else:
        correlate(root, request)
        output = lifecycle.handle_hook(root, "SubagentStart", child)
    assert "Check provenance" in output and "Global only" not in output
    assert "Check provenance" not in lifecycle.handle_hook(root, "PreToolUse", read(child))
    assert all(b"Check provenance" not in p.read_bytes() for p in (root / ".context").rglob("*") if p.is_file())


def test_custom_role_retry(evidence_task):
    root, _ = evidence_task
    define(work_prompts._home())
    _register_requirement(root)
    with pytest.raises(ValueError, match="work"):
        register(root, {"custom_role": "archivist", "work": "implement"})
    register(root, {"custom_role": "archivist"})
    updated(root, attempt("original"))
    original, = _recover(root)
    retry = _dispose_from_denial(root, original["dispose_if_abandoned"], "duplicate task name")["retry_available"]
    assert retry["custom_role"] == "archivist"
    second = attempt("second", task_name=retry["task_name"])
    define(root, "Unexpected replacement")
    assert "Custom role changed" in lifecycle.handle_hook(root, "PreToolUse", second)
    (root / ".thaliris/roles/archivist.toml").unlink()
    assert updated(root, second)["model"] == "gpt-6.2-sol"
