"""Doctor reports observed identity coverage, never an active event subscription."""
from thaliris_codex import codex_adapter, doctor, lifecycle
from tests.test_native_returns import THREAD, TURN, _event, _history, indexed


def test_doctor_distinguishes_exact_mixed_and_conflicted_turns(indexed, monkeypatch):
    root, task, path, meta, done = indexed

    def report():
        result = codex_adapter.doctor(root)["lifecycle_reconciliation"]
        assert result["managed_child_turn_notification_ingress"] == "UNKNOWN"
        return result["native_terminal_reconciliation"], result["native_status_identity_scope"]

    assert report()[1] == "UNKNOWN"
    _history(path, meta, done)
    lifecycle.handle_hook(root, "PostToolUse", _event(
        session_id=THREAD, turn_id=TURN, tool_name="Bash", tool_response="ok"))
    assert report() == ("PASS", "exact_turn")
    ledger = lifecycle._load_lifecycle(lifecycle._lifecycle_path(root, task), task)
    monkeypatch.setattr(doctor, "lifecycle_documents", lambda _: [(ledger, True)])
    child, = ledger["children"]
    ledger["children"].append({**child, "native_terminal_source": "list_agents",
                               "native_status_identity_scope": "legacy_thread_snapshot"})
    assert report() == ("PASS", "mixed")
    ledger["children"].pop()
    child["native_status_conflict"] = True
    status, scope = report()
    assert status != "PASS" and scope == "UNKNOWN"
