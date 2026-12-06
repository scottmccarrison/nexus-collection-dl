"""Manual groups and launch configs (0.7.0)."""

from __future__ import annotations

import pytest

# ---------------------------------------------------------------------------
# Manual groups
# ---------------------------------------------------------------------------


def test_create_group(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.manual_groups import create_group, list_groups

    gid = create_group("body-mods", game="skyrimspecialedition",
                       collections_root=tmp_path / "collections")
    assert gid == 1
    groups = list_groups()
    assert len(groups) == 1
    assert groups[0]["name"] == "body-mods"


def test_create_group_duplicate_name_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.manual_groups import GroupError, create_group

    create_group("g1", game="skyrimspecialedition",
                 collections_root=tmp_path / "collections")
    with pytest.raises(GroupError):
        create_group("g1", game="skyrimspecialedition",
                     collections_root=tmp_path / "collections")


def test_resolve_group_by_id_and_name(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.manual_groups import create_group, resolve_group

    create_group("body-mods", game="skyrimspecialedition",
                 collections_root=tmp_path / "collections")
    assert resolve_group(1) == "body-mods"
    assert resolve_group("body-mods") == "body-mods"


def test_delete_group(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.manual_groups import (
        create_group,
        delete_group,
        list_groups,
    )

    create_group("g1", game="skyrimspecialedition",
                 collections_root=tmp_path / "collections")
    delete_group("g1")
    assert list_groups() == []


# ---------------------------------------------------------------------------
# detect_ref with groups
# ---------------------------------------------------------------------------


def test_detect_ref_group_prefix(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import detect_ref

    kind, ref = detect_ref("group:body-mods")
    assert kind == "group"
    assert ref == "body-mods"


def test_detect_ref_collection_prefix(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import detect_ref

    kind, ref = detect_ref("collection:My Collection")
    assert kind == "collection"
    assert ref == "My Collection"


def test_detect_ref_bare_group_name(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.manual_groups import create_group
    from nexus_collection_dl.profiles import detect_ref

    create_group("body-mods", game="skyrimspecialedition",
                 collections_root=tmp_path / "collections")
    kind, ref = detect_ref("body-mods")
    assert kind == "group"
    assert ref == "body-mods"


# ---------------------------------------------------------------------------
# Profile add/remove with groups
# ---------------------------------------------------------------------------


def test_add_group_to_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.profiles import (
        add_to_profile,
        create_profile,
        get_profile,
        remove_from_profile,
    )

    pid = create_profile("t", game="skyrimspecialedition")
    assert add_to_profile(pid, "group", "body-mods") == "added"
    p = get_profile(pid)
    assert "body-mods" in p.get("manual_groups", [])
    assert remove_from_profile(pid, "group", "body-mods") == "removed"
    assert remove_from_profile(pid, "group", "body-mods") == "not_present"


# ---------------------------------------------------------------------------
# Launch configs
# ---------------------------------------------------------------------------


def test_add_launch_config(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.launch import add_launch_config
    from nexus_collection_dl.profiles import create_profile, get_profile

    pid = create_profile("t", game="skyrimspecialedition")
    lc_id = add_launch_config(pid, "skse", "skse", loader="skse64_loader.exe")
    assert lc_id == 1
    p = get_profile(pid)
    assert p["launch_configs"][0]["name"] == "skse"


def test_add_launch_config_duplicate_name_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    import pytest

    from nexus_collection_dl.launch import LaunchError, add_launch_config
    from nexus_collection_dl.profiles import create_profile

    pid = create_profile("t", game="skyrimspecialedition")
    add_launch_config(pid, "a", "steam")
    with pytest.raises(LaunchError):
        add_launch_config(pid, "a", "steam")


def test_set_default_launch(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.launch import add_launch_config, set_default_launch
    from nexus_collection_dl.profiles import create_profile, get_profile

    pid = create_profile("t", game="skyrimspecialedition")
    add_launch_config(pid, "skse", "skse")
    add_launch_config(pid, "steam", "steam")
    set_default_launch(pid, "skse")
    p = get_profile(pid)
    assert p["default_launch"] == "skse"


def test_remove_launch_config_clears_default(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.launch import (
        add_launch_config,
        remove_launch_config,
        set_default_launch,
    )
    from nexus_collection_dl.profiles import create_profile, get_profile

    pid = create_profile("t", game="skyrimspecialedition")
    add_launch_config(pid, "skse", "skse")
    set_default_launch(pid, "skse")
    assert remove_launch_config(pid, "skse") == "removed"
    p = get_profile(pid)
    assert p["default_launch"] is None


# ---------------------------------------------------------------------------
# Duplicate with launch configs and groups
# ---------------------------------------------------------------------------


def test_duplicate_copies_groups_and_reids_launch(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.launch import add_launch_config, set_default_launch
    from nexus_collection_dl.profiles import (
        add_to_profile,
        create_profile,
        duplicate_profile,
        get_profile,
    )

    pid = create_profile("t", game="skyrimspecialedition")
    add_to_profile(pid, "group", "body-mods")
    add_launch_config(pid, "skse", "skse")
    add_launch_config(pid, "steam", "steam")
    set_default_launch(pid, "skse")

    new_id = duplicate_profile(pid, "copy")
    p = get_profile(new_id)
    assert "body-mods" in p["manual_groups"]
    assert len(p["launch_configs"]) == 2
    assert p["launch_configs"][0]["id"] == 1
    assert p["launch_configs"][1]["id"] == 2
    assert p["default_launch"] == "skse"


def test_steam_launch_config_records_app_id(tmp_path, monkeypatch):
    """VALUE for a steam config is the app id and must be recorded.

    launch resolves the Steam app id from the config first; without it
    the built-in table has to know the game. W3 dogfood hit both gaps.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.launch import add_launch_config
    from nexus_collection_dl.profiles import create_profile, get_profile

    pid = create_profile("t", game="witcher3")
    lc_id = add_launch_config(pid, "steam", "steam", loader="292030")
    assert lc_id == 1
    lc = get_profile(pid)["launch_configs"][0]
    assert lc["kind"] == "steam"
    assert lc["app_id"] == "292030"


def test_steam_app_ids_knows_witcher3():
    """Witcher 3 is a supported game: app id lookup must not come up empty.

    An empty lookup is not just a launch failure: proton-prefix detection
    keys off the same table, so deploy cannot find its Wine prefix either.
    """
    from nexus_collection_dl.launch import _steam_app_id_for
    from nexus_collection_dl.steam import STEAM_APP_IDS

    assert STEAM_APP_IDS.get("witcher3") == "292030"
    assert _steam_app_id_for("witcher3") == 292030
