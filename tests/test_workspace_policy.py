"""Exercise installed bootstrap policy synchronization without touching a live Host."""
from contextlib import contextmanager
from pathlib import Path

import pytest

from thaliris import core
from thaliris_codex import codex_adapter as adapter, codex_bootstrap as bootstrap
from thaliris_codex import controller_instructions, workspace_policy
from tests.support.history import historical_blob


CONTROLLER = "docs/thaliris-controller.md"
PACKS = "docs/thaliris-role-packs.md"
REGISTRY = "docs/thaliris-role-registry.md"
FIXTURES = Path(__file__).parent / "fixtures" / "prompt-contract-before"


@pytest.fixture
def project(tmp_path, monkeypatch, managed_role_profile_home, simulated_codex_cli):
    root = tmp_path / "existing"
    root.mkdir()
    adapter.init(root)
    monkeypatch.setattr(bootstrap, "_trusted_executable", lambda: ["synthetic-installed-runtime"])

    def invoke(_executable, workspace, command):
        assert command == "bootstrap-check"  # never a full init on this path
        return adapter.bootstrap_check(workspace)

    monkeypatch.setattr(bootstrap, "_invoke", invoke)
    return root


def test_ready_refresh_uses_installed_renderers_and_preserves_neighbors(project, monkeypatch):
    # Simulate the next release changing the Controller renderer. Its predecessor
    # is the actual currently shipped output, pinned at release time.
    render = controller_instructions.render
    monkeypatch.setattr(controller_instructions, "render", lambda *a, **kw: render(*a, **kw) + "\nNew release\n")
    (project / PACKS).write_bytes((FIXTURES / "role-packs.md").read_bytes())
    (project / REGISTRY).write_bytes((FIXTURES / "role-registry.md").read_bytes())
    profile = project / ".codex" / "agents" / next(iter(adapter._agent_profiles()))
    profile.parent.mkdir()
    profile.write_bytes(b"project-local profile")
    (project / ".gitignore").write_bytes(b"custom\r\n")
    (project / ".codex/hooks.json").write_bytes(b"user hooks, do not parse during policy refresh")
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    facts = adapter.bootstrap_check(project)
    assert facts["project_definition_present"] == "YES"
    assert all(p.read_bytes() == data for p, data in before.items())

    result = bootstrap.bootstrap(project)
    assert result["status"] == "READY" and not result["init_invoked"]
    assert result["task_start_receipt"] == facts["controller_bridge_sha256"]
    assert result["workspace_policy"]["potential_profile_shadow"] == ".codex/agents"
    assert result["workspace_policy"]["updated"] == [CONTROLLER, PACKS, REGISTRY]
    assert (project / CONTROLLER).read_bytes() == controller_instructions.render().encode()
    assert (project / PACKS).read_bytes() == adapter.render_role_packs().encode()
    assert (project / REGISTRY).read_bytes() == adapter._role_registry_document()
    for path, data in before.items():
        if path.relative_to(project).as_posix() not in {CONTROLLER, PACKS, REGISTRY}:
            assert path.read_bytes() == data
    after = {p: p.stat().st_mtime_ns for p in project.rglob("*") if p.is_file()}
    assert bootstrap.bootstrap(project)["workspace_policy"]["updated"] == []
    assert after == {p: p.stat().st_mtime_ns for p in project.rglob("*") if p.is_file()}
    assert core.rollback(project, result["workspace_policy"]["backup"])["rolled_back"]
    assert all(p.read_bytes() == data for p, data in before.items())


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_exact_legacy_span_only_with_override(project, newline):
    old = historical_blob("ad0432a:AGENTS.md").removesuffix(b"\n").replace(b"\n", newline)
    prefix, suffix = b"\xef\xbb\xbfprivate", "备注".encode()
    entry = project / "AGENTS.override.md"
    entry.write_bytes(prefix + old + suffix)
    shadowed = (project / "AGENTS.md").read_bytes()
    result = bootstrap.bootstrap(project)
    assert result["status"] == "READY" and not result["init_invoked"]
    assert result["workspace_policy"]["updated"] == [entry.name]
    assert "previously loaded" in result["workspace_policy"]["guidance"]
    assert entry.read_bytes() == prefix + adapter.render_managed().encode().rstrip(b"\n").replace(b"\n", newline) + suffix
    assert (project / "AGENTS.md").read_bytes() == shadowed


def test_no_ownership_inferred_from_markers_or_edited_docs(project):
    old = historical_blob("ad0432a:AGENTS.md")
    altered = old.replace(b"\n", b"\r\n", 1)  # mixed internal endings never generated
    (project / "AGENTS.md").write_bytes(altered)
    for name in (CONTROLLER, REGISTRY, PACKS):
        path = project / name
        path.write_bytes(path.read_bytes() + b"\x00user notes\r\n")
    original = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    result = bootstrap.bootstrap(project)
    assert result["status"] == "MANUAL_ACTION_REQUIRED" and result["manual_action_required"] == ["AGENTS.md"]
    assert "task_start_receipt" not in result
    assert result["preserved_manual_followup"] == [CONTROLLER, PACKS, REGISTRY]
    assert "installed Controller guidance" in result["workspace_policy"]["guidance"]
    assert original == {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    (project / "AGENTS.md").write_bytes(adapter.render_managed().encode())
    result = bootstrap.bootstrap(project)
    assert result["status"] == "READY" and result["workspace_policy"]["updated"] == []
    assert result["preserved_manual_followup"] == [CONTROLLER, PACKS, REGISTRY]


def test_missing_docs_are_seeded_and_linked_documents_preserved(project):
    path = project / CONTROLLER
    path.unlink()
    linked = project / PACKS
    linked.unlink()
    other = project / "other.md"
    other.write_bytes((FIXTURES / "role-packs.md").read_bytes())
    linked.hardlink_to(other)
    result = bootstrap.bootstrap(project)
    assert result["workspace_policy"]["updated"] == [CONTROLLER]
    assert result["preserved_manual_followup"] == [PACKS]
    assert path.read_bytes() == controller_instructions.render().encode()
    assert linked.samefile(other) and linked.read_bytes() == (FIXTURES / "role-packs.md").read_bytes()


@pytest.mark.parametrize("when", ["backup", "publish", "rollback"])
def test_late_editor_save_wins_and_uncontested_files_roll_back(project, monkeypatch, when):
    packs = project / PACKS
    registry = project / REGISTRY
    prior = (FIXTURES / "role-packs.md").read_bytes()
    packs.write_bytes(prior)
    registry.write_bytes((FIXTURES / "role-registry.md").read_bytes())
    stage = adapter._staged_host_write

    @contextmanager
    def intercept(path, content):
        with stage(path, content) as temporary:
            if when == "backup" and path.parent.name == "backups":
                registry.write_bytes(b"editor save")
            if when != "backup" and path == registry:
                registry.write_bytes(b"editor save")
                if when == "rollback":
                    packs.write_bytes(b"second editor save")
            yield temporary

    monkeypatch.setattr(adapter, "_staged_host_write", intercept)
    result = bootstrap.bootstrap(project)
    assert result["status"] == "BOOTSTRAP_UNAVAILABLE" and not result["init_invoked"]
    assert registry.read_bytes() == b"editor save"
    assert packs.read_bytes() == (b"second editor save" if when == "rollback" else prior)
    assert not list(project.rglob("*.thaliris-install-tmp"))


def test_no_refresh_if_task_becomes_active_during_probe(project, monkeypatch):
    (project / CONTROLLER).unlink()
    results = iter([{"status": "NO_TASK"}, {"status": "ACTIVE"}])
    monkeypatch.setattr(bootstrap, "_task_preflight", lambda _root: next(results))
    monkeypatch.setattr(workspace_policy, "apply", lambda *_args: pytest.fail("unexpected write"))
    assert bootstrap.bootstrap(project)["status"] == "ACTIVE"
    assert not (project / CONTROLLER).exists()


@pytest.mark.parametrize("reason", ["host", "damaged", "linked", "changed"])
def test_unsafe_or_changed_project_definition_never_reaches_publication(project, monkeypatch, reason):
    entry = project / "AGENTS.md"
    if reason == "host":
        monkeypatch.setenv("CODEX_HOME", str(project))
    elif reason == "damaged":
        entry.write_bytes(entry.read_bytes() + adapter.MANAGED_END.encode())
    elif reason == "linked":
        (project / "another.md").hardlink_to(entry)
    else:
        entry.write_bytes(adapter.render_managed().replace("shared", "user").encode())
        stale = adapter.bootstrap_check(project)
        entry.write_bytes(entry.read_bytes().replace(b"user", b"edited"))
        monkeypatch.setattr(bootstrap, "_invoke", lambda *_args: stale)
    (project / REGISTRY).unlink()
    before = entry.read_bytes()
    result = bootstrap.bootstrap(project)
    assert result["status"] == "BOOTSTRAP_UNAVAILABLE" and not result["init_invoked"]
    assert entry.read_bytes() == before and not (project / REGISTRY).exists()
