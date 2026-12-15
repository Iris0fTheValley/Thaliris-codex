"""Project entry migration from the exact pre-dispatch Git blob."""
import pytest

from thaliris_codex import codex_adapter as adapter
from tests.support.history import historical_blob


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("edited", [False, True], ids=["official", "user-edit"])
def test_project_init_migrates_only_the_known_project_entry(tmp_path, monkeypatch, newline, edited):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    project = tmp_path / "project"
    project.mkdir()
    entry = project / "AGENTS.md"
    old = historical_blob("ad0432a:AGENTS.md", text=True)
    if edited:
        old = old.replace("## Thaliris shared boundaries", "## My project rules")
    prefix, suffix = "# 用户说明  " + newline, newline + "User footer without newline"
    original = prefix + old.replace("\n", newline) + suffix
    entry.write_bytes(original.encode())
    assert adapter._managed_agents_state(original) == ("user" if edited else "legacy")

    result = adapter.init(project)
    if edited:
        assert "AGENTS.md" in result["manual_action_required"]
        assert entry.read_bytes() == original.encode()
    else:
        assert "AGENTS.md" in result["files"]
        expected = prefix + adapter.render_managed().replace("\n", newline) + suffix
        assert entry.read_bytes() == expected.encode()
        assert "AGENTS.md" not in adapter.init(project)["files"]
        assert entry.read_bytes() == expected.encode()
