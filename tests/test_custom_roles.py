"""Exercise project and personal role files through the public catalog API."""
import os

import pytest

from thaliris_codex import custom_roles, dispatch, work_prompts


VALID = '''work = "facts"
description = "Find sources 雪"
instructions = """
Private guidance.
Keep citations.
"""
'''


def write(base, name, text=VALID):
    path = base / ".thaliris" / "roles" / (name + ".toml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_empty_catalog_does_not_create_directories(tmp_path):
    assert not custom_roles.catalog(tmp_path)
    assert custom_roles.notice(tmp_path) == ""
    with pytest.raises(ValueError, match="source-check.toml"):
        custom_roles.lookup(tmp_path, "source-check")
    assert not (tmp_path / ".thaliris").exists()
    assert not (work_prompts._home() / ".thaliris").exists()


def test_project_overrides_and_removal_restores_global(tmp_path):
    home = work_prompts._home()
    write(home, "source-check")
    write(home, "other_2")
    project = write(tmp_path, "source-check", VALID.replace("facts", "verify").replace("雪", "雪山"))
    assert custom_roles.lookup(tmp_path, "source-check") == {
        "work": "verify", "description": "Find sources 雪山",
        "instructions": "Private guidance.\nKeep citations.\n", "source": "project",
    }
    assert custom_roles.catalog(tmp_path)["other_2"]["source"] == "global"
    notice = custom_roles.notice(tmp_path)
    assert "next_dispatch.custom_role" in notice
    assert notice.count("source-check") == 1 and "Find sources 雪山" in notice
    assert "Private guidance" not in notice
    project.unlink()
    assert custom_roles.lookup(tmp_path, "source-check")["work"] == "facts"


@pytest.mark.parametrize("text,issue", [
    ('instructions = "Private guidance"', "specify exactly"),
    (VALID + 'model = "override"', "specify exactly"),
    (VALID + "repo_write_allowed = true", "specify exactly"),
    (VALID.replace('"facts"', '"investigator"'), "work must"),
    (VALID.replace('"facts"', "[]"), "work must"),
    (VALID.replace("Find sources 雪", "  "), "description must"),
    (VALID.replace("Keep citations.", r"\u0000"), "instructions must"),
    (VALID + 'instructions = "Private guidance"', "UTF-8 TOML"),
    (VALID + "#" * 32768, "32 KiB"),
])
def test_invalid_project_file_blocks_only_its_own_name(tmp_path, text, issue):
    write(work_prompts._home(), "broken")
    write(work_prompts._home(), "personal")
    write(tmp_path, "broken", text)
    write(tmp_path, "healthy")
    assert set(custom_roles.catalog(tmp_path)) == {"personal", "healthy"}
    with pytest.raises(ValueError, match=issue):
        custom_roles.lookup(tmp_path, "broken")
    notice = custom_roles.notice(tmp_path)
    assert "project" in notice and "broken.toml" in notice and issue in notice
    assert "Private guidance" not in notice


def test_all_work_types_and_compact_descriptions(tmp_path):
    for work in dispatch.WORK_ROLES:
        write(tmp_path, "my-" + work, VALID.replace("facts", work).replace("雪", "雪" * 500))
    entries = custom_roles.catalog(tmp_path)
    assert {item["work"] for item in entries.values()} == set(dispatch.WORK_ROLES)
    assert "雪" * 500 not in custom_roles.notice(tmp_path)


def test_malformed_global_bytes_do_not_leak_or_hide_valid_project(tmp_path):
    write(work_prompts._home(), "bad").write_bytes(b'work = "facts"\n# Private guidance\xff')
    write(tmp_path, "healthy")
    assert set(custom_roles.catalog(tmp_path)) == {"healthy"}
    notice = custom_roles.notice(tmp_path)
    assert "bad.toml" in notice and "UTF-8 TOML" in notice and "Private guidance" not in notice


@pytest.mark.parametrize("name", ["../other", "my/role", r"..\other", "C:other", ".", "", None, [], "A", "a" * 65])
def test_lookup_rejects_non_slug_selectors(tmp_path, name):
    with pytest.raises(ValueError, match="next_dispatch.custom_role"):
        custom_roles.lookup(tmp_path, name)


@pytest.mark.parametrize("name", ["facts", "controller", "reviewer", "thaliris-focused-implementer-astra-medium"])
def test_reserved_names(tmp_path, name):
    write(tmp_path, name)
    assert not custom_roles.catalog(tmp_path)
    with pytest.raises(ValueError, match="reserved"):
        custom_roles.lookup(tmp_path, name)


def test_linked_file_cannot_import_external_guidance(tmp_path):
    write(work_prompts._home(), "linked")
    external = tmp_path / "outside.toml"
    external.write_text(VALID, encoding="utf-8")
    directory = write(tmp_path, "healthy").parent
    (directory / "linked.toml").hardlink_to(external)
    assert set(custom_roles.catalog(tmp_path)) == {"healthy"}
    with pytest.raises(ValueError, match="links"):
        custom_roles.lookup(tmp_path, "linked")


def test_unusable_project_directory_cannot_expose_global_fallback(tmp_path):
    write(work_prompts._home(), "personal")
    directory = tmp_path / ".thaliris"
    directory.mkdir()
    (directory / "roles").write_text("obstructed", encoding="utf-8")
    assert not custom_roles.catalog(tmp_path)
    with pytest.raises(ValueError, match="project .thaliris/roles"):
        custom_roles.lookup(tmp_path, "personal")


def test_linked_project_directory_cannot_import_or_fall_back(tmp_path):
    external = write(tmp_path / "elsewhere", "outside").parent
    write(work_prompts._home(), "personal")
    directory = tmp_path / ".thaliris"
    directory.mkdir()
    if os.name == "nt":
        # Junctions need no symlink privilege and exercise Windows reparse checks.
        import _winapi
        _winapi.CreateJunction(str(external), str(directory / "roles"))
    else:
        (directory / "roles").symlink_to(external, target_is_directory=True)
    assert not custom_roles.catalog(tmp_path)
    assert "links" in custom_roles.notice(tmp_path)
