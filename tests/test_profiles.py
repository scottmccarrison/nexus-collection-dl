"""Profile switching: data model and CRUD (0.6.0).

A profile is a named set of collections and mods for one game.
Switching undeploys the current set and deploys the new one.
"""
from __future__ import annotations

import json

import pytest

# ---------------------------------------------------------------------------
# Detection: what kind of thing did the user pass?
# ---------------------------------------------------------------------------


def test_detect_collection_url():
    from nexus_collection_dl.profiles import detect_ref
    kind, ref = detect_ref("https://next.nexusmods.com/skyrimspecialedition/collections/i9gfac")
    assert kind == "collection"
    assert ref == "i9gfac"


def test_detect_mod_url():
    from nexus_collection_dl.profiles import detect_ref
    kind, ref = detect_ref("https://www.nexusmods.com/skyrimspecialedition/mods/12345")
    assert kind == "mod"
    assert ref == 12345


def test_detect_nxm_url():
    from nexus_collection_dl.profiles import detect_ref
    kind, ref = detect_ref("nxm://skyrimspecialedition/mods/12345/files/67890")
    assert kind == "mod"
    assert ref == 12345


def test_detect_bare_number_is_mod_id():
    from nexus_collection_dl.profiles import detect_ref
    kind, ref = detect_ref("12345")
    assert kind == "mod"
    assert ref == 12345


def test_detect_name_is_collection():
    from nexus_collection_dl.profiles import detect_ref
    kind, ref = detect_ref("HS Player Homes")
    assert kind == "collection"
    assert ref == "HS Player Homes"


# ---------------------------------------------------------------------------
# Profile CRUD
# ---------------------------------------------------------------------------


def test_create_empty_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import create_profile, list_profiles
    pid = create_profile("vanilla-plus", game="skyrimspecialedition")
    assert pid == 1
    profiles = list_profiles()
    assert len(profiles) == 1
    assert profiles[0]["name"] == "vanilla-plus"
    assert profiles[0]["collections"] == []
    assert profiles[0]["mods"] == []


def test_profile_ids_increment(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import create_profile
    p1 = create_profile("first", game="skyrimspecialedition")
    p2 = create_profile("second", game="skyrimspecialedition")
    assert p1 == 1
    assert p2 == 2


def test_add_collection_to_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import add_to_profile, create_profile, get_profile
    pid = create_profile("test", game="skyrimspecialedition")
    add_to_profile(pid, "collection", "HS Player Homes")
    p = get_profile(pid)
    assert p["collections"] == ["HS Player Homes"]


def test_add_mod_to_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import add_to_profile, create_profile, get_profile
    pid = create_profile("test", game="skyrimspecialedition")
    add_to_profile(pid, "mod", 12345)
    p = get_profile(pid)
    assert p["mods"] == [12345]


def test_remove_from_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import (
        add_to_profile,
        create_profile,
        get_profile,
        remove_from_profile,
    )
    pid = create_profile("test", game="skyrimspecialedition")
    add_to_profile(pid, "collection", "HS Player Homes")
    add_to_profile(pid, "mod", 12345)
    remove_from_profile(pid, "collection", "HS Player Homes")
    p = get_profile(pid)
    assert p["collections"] == []
    assert p["mods"] == [12345]


def test_duplicate_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import (
        add_to_profile,
        create_profile,
        duplicate_profile,
        get_profile,
    )
    pid = create_profile("original", game="skyrimspecialedition")
    add_to_profile(pid, "collection", "HS Player Homes")
    add_to_profile(pid, "mod", 12345)
    new_id = duplicate_profile(pid, "copy")
    p = get_profile(new_id)
    assert p["name"] == "copy"
    assert p["collections"] == ["HS Player Homes"]
    assert p["mods"] == [12345]
    # Original unchanged
    orig = get_profile(pid)
    assert orig["name"] == "original"


def test_delete_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import (
        create_profile,
        delete_profile,
        list_profiles,
    )
    pid = create_profile("doomed", game="skyrimspecialedition")
    assert len(list_profiles()) == 1
    delete_profile(pid)
    assert len(list_profiles()) == 0


def test_resolve_profile_by_name(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import create_profile, resolve_profile
    pid = create_profile("my-profile", game="skyrimspecialedition")
    assert resolve_profile("my-profile") == pid
    assert resolve_profile(str(pid)) == pid
    assert resolve_profile(pid) == pid


def test_resolve_profile_unknown_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import ProfileError, resolve_profile
    with pytest.raises(ProfileError):
        resolve_profile("nope")


def test_add_duplicate_collection_is_noop(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import add_to_profile, create_profile, get_profile
    pid = create_profile("test", game="skyrimspecialedition")
    add_to_profile(pid, "collection", "A")
    add_to_profile(pid, "collection", "A")
    p = get_profile(pid)
    assert p["collections"] == ["A"]


# ---------------------------------------------------------------------------
# Profile deploy integration
# ---------------------------------------------------------------------------


def test_use_profile_deploys_collections(tmp_path, monkeypatch):
    """Switching to a profile deploys its collections."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import (
        add_to_profile,
        create_profile,
        use_profile,
    )

    # Set up a collection with content
    root = tmp_path / "collections"
    root.mkdir()
    coll = root / "My Collection"
    coll.mkdir()
    (coll / "Data").mkdir()
    (coll / "Data" / "m.esp").write_text("x")
    state_file = coll / ".nexus-state.json"
    state_file.write_text(json.dumps({
        "collection_url": "u", "collection_name": "My Collection",
        "collection_revision": 1, "game_domain": "skyrimspecialedition",
        "mods": {"1": {"mod_id": 1, "name": "M", "file_id": 1,
                        "filename": "m.zip", "version": "1", "phase": 0,
                        "enabled": True, "optional": False,
                        "contributed_files": ["Data/m.esp"], "requirements": []}},
        "tombstones": {},
    }))

    game = tmp_path / "game"
    game.mkdir()
    (game / "pfx" / "drive_c" / "users" / "steamuser").mkdir(parents=True)

    pid = create_profile("test", game="skyrimspecialedition", game_dir=str(game))
    add_to_profile(pid, "collection", "My Collection")

    result = use_profile(pid, collections_root=root, game_dir=game)
    assert result["deployed"] > 0, result
    assert (game / "Data" / "m.esp").exists()


def test_use_profile_undeploys_previous_set(tmp_path, monkeypatch):
    """Switching profiles undeploys what the previous profile deployed."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import (
        add_to_profile,
        create_profile,
        use_profile,
    )

    root = tmp_path / "collections"
    root.mkdir()
    coll = root / "My Collection"
    coll.mkdir()
    (coll / "Data").mkdir()
    (coll / "Data" / "m.esp").write_text("x")
    (coll / ".nexus-state.json").write_text(json.dumps({
        "collection_url": "u", "collection_name": "My Collection",
        "collection_revision": 1, "game_domain": "skyrimspecialedition",
        "mods": {"1": {"mod_id": 1, "name": "M", "file_id": 1,
                        "filename": "m.zip", "version": "1", "phase": 0,
                        "enabled": True, "optional": False,
                        "contributed_files": ["Data/m.esp"], "requirements": []}},
        "tombstones": {},
    }))

    game = tmp_path / "game"
    game.mkdir()
    (game / "pfx" / "drive_c" / "users" / "steamuser").mkdir(parents=True)

    # Deploy the collection via profile 1.
    p1 = create_profile("with-mod", game="skyrimspecialedition", game_dir=str(game))
    add_to_profile(p1, "collection", "My Collection")
    r1 = use_profile(p1, collections_root=root, game_dir=game)
    assert r1["deployed"] > 0, r1
    assert (game / "Data" / "m.esp").exists()

    # Switch to an empty profile: the old set must be undeployed.
    p2 = create_profile("empty", game="skyrimspecialedition", game_dir=str(game))
    r2 = use_profile(p2, collections_root=root, game_dir=game)
    assert r2["undeployed"] > 0, r2
    assert not (game / "Data" / "m.esp").exists()


def test_use_profile_undeploys_collection_named_differently_from_dir(
    tmp_path, monkeypatch
):
    """Undeploy finds the collection even when its state name != dir name."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import (
        add_to_profile,
        create_profile,
        use_profile,
    )

    root = tmp_path / "collections"
    root.mkdir()
    # Directory name is "hs-player-homes" but the state says "HS Player Homes".
    coll = root / "hs-player-homes"
    coll.mkdir()
    (coll / "Data").mkdir()
    (coll / "Data" / "m.esp").write_text("x")
    (coll / ".nexus-state.json").write_text(json.dumps({
        "collection_url": "u", "collection_name": "HS Player Homes",
        "collection_revision": 1, "game_domain": "skyrimspecialedition",
        "mods": {"1": {"mod_id": 1, "name": "M", "file_id": 1,
                        "filename": "m.zip", "version": "1", "phase": 0,
                        "enabled": True, "optional": False,
                        "contributed_files": ["Data/m.esp"], "requirements": []}},
        "tombstones": {},
    }))

    game = tmp_path / "game"
    game.mkdir()
    (game / "pfx" / "drive_c" / "users" / "steamuser").mkdir(parents=True)

    p1 = create_profile("with-mod", game="skyrimspecialedition", game_dir=str(game))
    add_to_profile(p1, "collection", "hs-player-homes")
    r1 = use_profile(p1, collections_root=root, game_dir=game)
    assert r1["deployed"] > 0, r1

    p2 = create_profile("empty", game="skyrimspecialedition", game_dir=str(game))
    r2 = use_profile(p2, collections_root=root, game_dir=game)
    assert r2["undeployed"] > 0, r2
    assert not (game / "Data" / "m.esp").exists()


# ---------------------------------------------------------------------------
# CLI commands
# ---------------------------------------------------------------------------


def test_cli_profiles_list_create_delete(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    r = CliRunner().invoke(cli_module.main, ["profiles", "list"])
    assert r.exit_code == 0
    assert "No profiles" in r.output

    r = CliRunner().invoke(cli_module.main, ["profiles", "create", "my-profile", "--game", "skyrimspecialedition"])
    assert r.exit_code == 0
    assert "created" in r.output.lower()

    r = CliRunner().invoke(cli_module.main, ["profiles", "list"])
    assert r.exit_code == 0
    assert "my-profile" in r.output

    r = CliRunner().invoke(cli_module.main, ["profiles", "delete", "1"])
    assert r.exit_code == 0
    assert "deleted" in r.output.lower()


def test_cli_profiles_add_remove(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    CliRunner().invoke(cli_module.main, ["profiles", "create", "test", "--game", "skyrimspecialedition"])

    r = CliRunner().invoke(cli_module.main, ["profiles", "add", "1", "12345"])
    assert r.exit_code == 0
    assert "Added mod" in r.output

    r = CliRunner().invoke(cli_module.main, ["profiles", "add", "1", "My Collection"])
    assert r.exit_code == 0
    assert "Added collection" in r.output

    r = CliRunner().invoke(cli_module.main, ["profiles", "remove", "1", "12345"])
    assert r.exit_code == 0
    assert "Removed mod" in r.output


def test_cli_profiles_duplicate(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    CliRunner().invoke(cli_module.main, ["profiles", "create", "original", "--game", "skyrimspecialedition"])
    CliRunner().invoke(cli_module.main, ["profiles", "add", "1", "12345"])

    r = CliRunner().invoke(cli_module.main, ["profiles", "duplicate", "1", "my-copy"])
    assert r.exit_code == 0
    assert "created" in r.output.lower()


def test_cli_profiles_json(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    CliRunner().invoke(cli_module.main, ["profiles", "create", "json-test", "--game", "skyrimspecialedition"])

    r = CliRunner().invoke(cli_module.main, ["--json", "profiles", "list"])
    assert r.exit_code == 0
    import json
    data = json.loads(r.output)
    assert data["ok"] is True
    assert len(data["result"]["profiles"]) == 1


# ---------------------------------------------------------------------------
# UX fixes: error summarization, false success, --json on subcommands
# ---------------------------------------------------------------------------


def test_use_profile_summarizes_long_undeploy_errors(tmp_path, monkeypatch):
    """use_profile errors must not dump hundreds of identical file lines."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import _summarize_error

    # A realistic UndeployError message: one summary line + hundreds of file lines.
    long_msg = "\n".join(
        ["Undeploy incomplete: removed 0 file(s).", "Failed (663):"]
        + [f"  - /fake/file_{i}.esp: the backup of the original file is missing"
           for i in range(663)]
        + ["State was kept for the remaining entries."]
    )
    summary = _summarize_error(long_msg)
    assert len(summary) < 500, f"not summarized: {len(summary)} chars"
    assert summary.startswith("Undeploy incomplete: removed 0 file(s).")
    assert "more lines" in summary

    # Short messages pass through unchanged.
    assert _summarize_error("simple error") == "simple error"


def test_add_duplicate_collection_says_already_present(tmp_path, monkeypatch):
    """Adding something already in the profile must not say 'Added'."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    CliRunner().invoke(cli_module.main, ["profiles", "create", "t", "--game", "skyrimspecialedition"])
    CliRunner().invoke(cli_module.main, ["profiles", "add", "1", "My Collection"])
    r = CliRunner().invoke(cli_module.main, ["profiles", "add", "1", "My Collection"])
    assert r.exit_code == 0
    assert "already" in r.output.lower(), r.output
    assert "added" not in r.output.lower().replace("already", ""), (
        f"should not say 'added' for duplicate: {r.output}"
    )


def test_remove_absent_mod_says_not_present(tmp_path, monkeypatch):
    """Removing something not in the profile must not say 'Removed'."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    CliRunner().invoke(cli_module.main, ["profiles", "create", "t", "--game", "skyrimspecialedition"])
    r = CliRunner().invoke(cli_module.main, ["profiles", "remove", "1", "99999"])
    assert r.exit_code == 0
    assert "not in" in r.output.lower() or "no change" in r.output.lower(), r.output
    assert "removed" not in r.output.lower().replace("not in", "").replace("no change", ""), (
        f"should not say 'removed' for absent item: {r.output}"
    )


def test_profiles_list_json_subcommand_flag(tmp_path, monkeypatch):
    """profiles list --json should work (not just global --json)."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    CliRunner().invoke(cli_module.main, ["profiles", "create", "j", "--game", "skyrimspecialedition"])
    r = CliRunner().invoke(cli_module.main, ["profiles", "list", "--json"])
    assert r.exit_code == 0, r.output
    # Strip any non-JSON prefix (update notice, etc.) before the envelope.
    output = r.output
    json_start = output.index("{")
    data = json.loads(output[json_start:])
    assert data["ok"] is True
    assert len(data["result"]["profiles"]) == 1


def test_create_without_game_errors(tmp_path, monkeypatch):
    """Creating a profile without --game should error, not warn."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    r = CliRunner().invoke(cli_module.main, ["profiles", "create", "testprofile"])
    assert r.exit_code != 0, f"should fail without --game: {r.output}"
    assert "game" in r.output.lower(), f"should mention game: {r.output}"


def test_shell_add_duplicate_says_already_present(tmp_path, monkeypatch):
    """Shell /profile add for a duplicate must say 'already in profile'."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import add_to_profile, create_profile
    from nexus_collection_dl.shell import _ShellSession

    pid = create_profile("t", game="skyrimspecialedition")
    add_to_profile(pid, "collection", "My Collection")

    shell = _ShellSession.__new__(_ShellSession)
    import io

    from rich.console import Console
    shell.console = Console(file=io.StringIO(), force_terminal=False, width=80)
    shell._cmd_profile(f"add {pid} My Collection")
    output = shell.console.file.getvalue()
    assert "already" in output.lower(), output
    assert "added" not in output.lower().replace("already", ""), (
        f"should not say 'added' for duplicate: {output}"
    )


def test_shell_remove_absent_says_not_present(tmp_path, monkeypatch):
    """Shell /profile remove for an absent item must say 'not in profile'."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import create_profile
    from nexus_collection_dl.shell import _ShellSession

    pid = create_profile("t", game="skyrimspecialedition")

    shell = _ShellSession.__new__(_ShellSession)
    import io

    from rich.console import Console
    shell.console = Console(file=io.StringIO(), force_terminal=False, width=80)
    shell._cmd_profile(f"remove {pid} 99999")
    output = shell.console.file.getvalue()
    assert "not in" in output.lower() or "no change" in output.lower(), output
    assert "removed" not in output.lower().replace("not in", "").replace("no change", ""), (
        f"should not say 'removed' for absent item: {output}"
    )


def test_shell_create_requires_game(tmp_path, monkeypatch):
    """Shell /profile create without a game should error, not create."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.shell import _ShellSession

    shell = _ShellSession.__new__(_ShellSession)
    import io

    from rich.console import Console
    shell.console = Console(file=io.StringIO(), force_terminal=False, width=80)
    shell._cmd_profile("create no-game")
    output = shell.console.file.getvalue()
    assert "game" in output.lower(), f"should require game: {output}"

    from nexus_collection_dl.profiles import list_profiles
    assert list_profiles() == [], "should not have created a profile"


# ---------------------------------------------------------------------------
# Banner removal, game IDs, auto-populate game_dir
# ---------------------------------------------------------------------------


def test_no_version_banner_on_every_command(tmp_path, monkeypatch):
    """The version banner should not appear on every command output."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    import re

    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    r = CliRunner().invoke(cli_module.main, ["profiles", "list"])
    assert r.exit_code == 0
    # The banner is a standalone line like "nexus-dl v0.5.0".
    # An update notice ("nexus-dl v0.5.0 - update available...") is fine.
    banner_lines = [
        line for line in r.output.splitlines()
        if re.match(r"^nexus-dl v[\d.]+\s*$", line.strip())
    ]
    assert not banner_lines, f"banner leaked: {banner_lines}"


def test_game_id_resolves_from_config(tmp_path, monkeypatch):
    """--game accepts a numeric game ID from the config."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl.config import UserConfig

    cfg = UserConfig()
    cfg.games = [
        {"domain": "skyrimspecialedition", "game_dir": "/games/skyrim", "prefix": ""},
        {"domain": "fallout4", "game_dir": "/games/fo4", "prefix": ""},
    ]
    cfg.save()

    from nexus_collection_dl import cli as cli_module

    r = CliRunner().invoke(
        cli_module.main,
        ["profiles", "create", "p1", "--game", "1"],
    )
    assert r.exit_code == 0, r.output

    from nexus_collection_dl.profiles import get_profile
    p = get_profile("p1")
    assert p["game"] == "skyrimspecialedition", p
    assert p["game_dir"] == "/games/skyrim", p


def test_game_domain_resolves_from_config(tmp_path, monkeypatch):
    """--game accepts a domain string and auto-populates game_dir."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl.config import UserConfig

    cfg = UserConfig()
    cfg.games = [
        {"domain": "skyrimspecialedition", "game_dir": "/games/skyrim", "prefix": ""},
    ]
    cfg.save()

    from nexus_collection_dl import cli as cli_module

    r = CliRunner().invoke(
        cli_module.main,
        ["profiles", "create", "p1", "--game", "skyrimspecialedition"],
    )
    assert r.exit_code == 0, r.output

    from nexus_collection_dl.profiles import get_profile
    p = get_profile("p1")
    assert p["game"] == "skyrimspecialedition", p
    assert p["game_dir"] == "/games/skyrim", p


def test_game_ref_unknown_errors(tmp_path, monkeypatch):
    """--game with an unknown numeric ID errors; unknown domain is accepted."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl.config import UserConfig

    cfg = UserConfig()
    cfg.games = [
        {"domain": "skyrimspecialedition", "game_dir": "/games/skyrim", "prefix": ""},
    ]
    cfg.save()

    from nexus_collection_dl import cli as cli_module

    r = CliRunner().invoke(
        cli_module.main,
        ["profiles", "create", "p1", "--game", "99"],
    )
    assert r.exit_code != 0, f"should fail for unknown game ID: {r.output}"

    # Unknown domain is accepted as-is (no game_dir to auto-populate).
    r = CliRunner().invoke(
        cli_module.main,
        ["profiles", "create", "p2", "--game", "nonexistent"],
    )
    assert r.exit_code == 0, f"should accept unknown domain: {r.output}"


# ---------------------------------------------------------------------------
# #200: profiles set-game-dir
# ---------------------------------------------------------------------------


def test_set_game_dir_updates_profile(tmp_path, monkeypatch):
    """set-game-dir changes the profile's game_dir in place."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module
    from nexus_collection_dl.profiles import get_profile

    CliRunner().invoke(
        cli_module.main,
        ["profiles", "create", "t", "--game", "skyrimspecialedition"],
    )
    r = CliRunner().invoke(
        cli_module.main,
        ["profiles", "set-game-dir", "1", "/new/game/path"],
    )
    assert r.exit_code == 0, r.output
    p = get_profile("1")
    assert p["game_dir"] == "/new/game/path", p


def test_set_game_dir_unknown_profile_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    r = CliRunner().invoke(
        cli_module.main,
        ["profiles", "set-game-dir", "99", "/some/path"],
    )
    assert r.exit_code != 0


def test_set_game_dir_shell(tmp_path, monkeypatch):
    """Shell /profile set-game-dir works the same."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import create_profile
    from nexus_collection_dl.shell import _ShellSession

    pid = create_profile("t", game="skyrimspecialedition")
    shell = _ShellSession.__new__(_ShellSession)
    import io

    from rich.console import Console
    shell.console = Console(file=io.StringIO(), force_terminal=False, width=80)
    shell._cmd_profile(f"set-game-dir {pid} /new/path")
    output = shell.console.file.getvalue()
    assert "/new/path" in output, output

    from nexus_collection_dl.profiles import get_profile
    p = get_profile(pid)
    assert p["game_dir"] == "/new/path", p


# ---------------------------------------------------------------------------
# #105: bug-report diagnostic collector
# ---------------------------------------------------------------------------


def test_bug_report_collects_diagnostics(tmp_path, monkeypatch):
    """bug-report outputs version, config summary, and system info."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    r = CliRunner().invoke(cli_module.main, ["bug-report"])
    assert r.exit_code == 0, r.output
    assert "version" in r.output.lower(), r.output
    assert "config" in r.output.lower() or "collections" in r.output.lower(), r.output
    assert "python" in r.output.lower() or "platform" in r.output.lower(), r.output


def test_bug_report_json(tmp_path, monkeypatch):
    """bug-report --json outputs a machine-readable envelope."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    import json as json_mod

    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    r = CliRunner().invoke(cli_module.main, ["--json", "bug-report"])
    assert r.exit_code == 0, r.output
    output = r.output
    json_start = output.index("{")
    data = json_mod.loads(output[json_start:])
    assert data["ok"] is True
    assert "version" in data["result"]


def test_bug_command_builds_url(tmp_path, monkeypatch):
    """bug <title> <description> builds a GitHub issue URL and opens it."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    import shutil

    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
    monkeypatch.setattr("webbrowser.get", lambda *a, **kw: object())
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/xdg-open")
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    r = CliRunner().invoke(
        cli_module.main,
        ["bug", "My bug title", "Something broke"],
    )
    assert r.exit_code == 0, r.output
    assert len(opened) == 1, f"should open exactly one URL: {opened}"
    url = opened[0]
    assert "issues/new" in url
    assert "title=" in url
    assert "body=" in url
    assert "My+bug+title" in url or "My%20bug%20title" in url


def test_shell_bug_builds_url(tmp_path, monkeypatch):
    """Shell /bug <title> <description> opens a browser to file."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    import shutil

    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url))
    monkeypatch.setattr("webbrowser.get", lambda *a, **kw: object())
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/xdg-open")
    from nexus_collection_dl.shell import _ShellSession

    shell = _ShellSession.__new__(_ShellSession)
    import io

    from rich.console import Console
    shell.console = Console(file=io.StringIO(), force_terminal=False, width=80)
    shell._cmd_bug("My title Something went wrong")
    assert len(opened) == 1, f"should open exactly one URL: {opened}"
    assert "issues/new" in opened[0]


def test_shell_bug_report_parity(tmp_path, monkeypatch):
    """Shell /bug-report prints diagnostics like the CLI does."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.shell import _ShellSession

    shell = _ShellSession.__new__(_ShellSession)
    import io

    from rich.console import Console
    shell.console = Console(file=io.StringIO(), force_terminal=False, width=80)
    shell._cmd_bug_report("")
    output = shell.console.file.getvalue()
    assert "version" in output.lower(), output


def test_bug_no_browser_shows_url(tmp_path, monkeypatch):
    """When no browser is available, bug prints the URL instead of failing silently."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    import webbrowser

    def fake_get(*a, **kw):
        raise webbrowser.Error("no browser")

    monkeypatch.setattr(webbrowser, "get", fake_get)
    from click.testing import CliRunner

    from nexus_collection_dl import cli as cli_module

    r = CliRunner().invoke(cli_module.main, ["bug", "Title", "Desc"])
    assert r.exit_code == 0, r.output
    assert "https://github.com" in r.output, r.output
    assert "browser" in r.output.lower() or "open" in r.output.lower(), r.output


def test_shell_bug_no_browser_shows_url(tmp_path, monkeypatch):
    """Shell /bug falls back to printing the URL when no browser exists."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    import webbrowser

    def fake_get(*a, **kw):
        raise webbrowser.Error("no browser")

    monkeypatch.setattr(webbrowser, "get", fake_get)
    from nexus_collection_dl.shell import _ShellSession

    shell = _ShellSession.__new__(_ShellSession)
    import io

    from rich.console import Console
    shell.console = Console(file=io.StringIO(), force_terminal=False, width=80)
    shell._cmd_bug("Title Desc here")
    output = shell.console.file.getvalue()
    assert "https://github.com" in output, output


def test_use_profile_leaves_other_games_deployed(tmp_path, monkeypatch):
    """Switching Skyrim profiles must not undeploy a Witcher 3 playthrough."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import (
        create_profile,
        use_profile,
    )

    root = tmp_path / "collections"
    root.mkdir()

    skyrim = root / "Skyrim Mod"
    skyrim.mkdir()
    (skyrim / "Data").mkdir()
    (skyrim / "Data" / "m.esp").write_text("x")
    (skyrim / ".nexus-state.json").write_text(json.dumps({
        "collection_url": "s", "collection_name": "Skyrim Mod",
        "collection_revision": 1, "game_domain": "skyrimspecialedition",
        "mods": {"1": {"mod_id": 1, "name": "M", "file_id": 1,
                        "filename": "m.zip", "version": "1", "phase": 0,
                        "enabled": True, "optional": False,
                        "contributed_files": ["Data/m.esp"], "requirements": []}},
        "tombstones": {},
    }))

    w3 = root / "W3 Playthrough"
    w3.mkdir()
    (w3 / "Mods").mkdir()
    (w3 / "Mods" / "modX").mkdir()
    (w3 / "Mods" / "modX" / "a.ws").write_text("x")
    (w3 / ".nexus-state.json").write_text(json.dumps({
        "collection_url": "w", "collection_name": "W3 Playthrough",
        "collection_revision": 1, "game_domain": "witcher3",
        "mods": {"1": {"mod_id": 1, "name": "M", "file_id": 1,
                        "filename": "m.zip", "version": "1", "phase": 0,
                        "enabled": True, "optional": False,
                        "contributed_files": ["Mods/modX/a.ws"], "requirements": []}},
        "tombstones": {},
    }))

    skyrim_game = tmp_path / "skyrim"
    w3_game = tmp_path / "w3"
    for g in (skyrim_game, w3_game):
        g.mkdir()
        (g / "pfx" / "drive_c" / "users" / "steamuser").mkdir(parents=True)

    # Deploy the W3 playthrough first.
    w3_prof = create_profile("w3", game="witcher3", game_dir=str(w3_game))
    # use_profile deploys by collection name; point it at W3 Playthrough
    from nexus_collection_dl.profiles import add_to_profile
    add_to_profile(w3_prof, "collection", "W3 Playthrough")
    r0 = use_profile(w3_prof, collections_root=root, game_dir=w3_game)
    assert r0["deployed"] > 0, r0
    assert (w3_game / "Mods" / "modX" / "a.ws").exists()

    # Switch to a Skyrim profile: W3 files must stay.
    sky_prof = create_profile("sky", game="skyrimspecialedition", game_dir=str(skyrim_game))
    add_to_profile(sky_prof, "collection", "Skyrim Mod")
    r1 = use_profile(sky_prof, collections_root=root, game_dir=skyrim_game)
    assert (w3_game / "Mods" / "modX" / "a.ws").exists(), (
        "Skyrim profile switch removed a W3 playthrough file"
    )
    assert (skyrim_game / "Data" / "m.esp").exists(), r1
