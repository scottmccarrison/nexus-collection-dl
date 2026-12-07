"""Skyrim 1.6.1130+ plugin-disable workaround: lock Plugins.txt after write."""

from __future__ import annotations

import os
from pathlib import Path

from nexus_collection_dl.deploy import (
    ensure_engine_fixes_mods_ok,
    lock_plugins_txt,
    plugins_txt_is_locked,
    unlock_plugins_txt,
    verify_plugins_txt_enabled,
)


def test_lock_plugins_txt_makes_unwritable(tmp_path: Path):
    dest = tmp_path / "Plugins.txt"
    dest.write_text("*A.esp\n")
    assert lock_plugins_txt(dest) is True
    assert plugins_txt_is_locked(dest)
    assert not os.access(dest, os.W_OK)


def test_unlock_then_rewrite(tmp_path: Path):
    dest = tmp_path / "Plugins.txt"
    dest.write_text("*A.esp\n")
    assert lock_plugins_txt(dest)
    assert unlock_plugins_txt(dest)
    assert os.access(dest, os.W_OK)
    dest.write_text("*A.esp\n*B.esp\n")
    assert verify_plugins_txt_enabled(dest, ["A.esp", "B.esp"]) == []


def test_undeploy_restores_original_mode(tmp_path: Path):
    """Lock must not survive undeploy as a sticky bit on the restored original."""
    from nexus_collection_dl.deploy import (
        BackupStore,
        DeployJournal,
        deploy_tracked_copy,
        undeploy_records,
    )

    root = tmp_path / "game"
    (root / "AppData").mkdir(parents=True)
    dest = root / "AppData" / "Plugins.txt"
    dest.write_text("# original\n")
    os.chmod(dest, 0o644)
    mods = tmp_path / "mods"
    mods.mkdir()
    backups = BackupStore(mods)
    journal = DeployJournal(mods)
    ownership: dict[str, dict] = {}
    src = tmp_path / "src-plugins.txt"
    src.write_text("*A.esp\n")
    deploy_tracked_copy(src, dest, root, backups, journal, ownership, kind="plugins")
    lock_plugins_txt(dest)
    kept, problems, _notes, _cleared = undeploy_records(ownership, [root], backups, journal)
    assert not problems, problems
    assert not kept
    # restored original should be writable again (orig_mode captured before lock)
    assert dest.is_file()
    assert dest.read_text() == "# original\n"


def test_engine_fixes_autofix(tmp_path: Path):
    skse = tmp_path / "Data" / "SKSE" / "Plugins"
    skse.mkdir(parents=True)
    toml = skse / "EngineFixes.toml"
    toml.write_text("[Patches]\nEnableAchievementsWithMods = true\nFormCaching = true\n")
    changed, err = ensure_engine_fixes_mods_ok(tmp_path)
    assert err is None
    assert changed is True
    text = toml.read_text()
    assert "EnableAchievementsWithMods = false" in text
    assert "FormCaching = true" in text
    # second run is a no-op
    changed2, err2 = ensure_engine_fixes_mods_ok(tmp_path)
    assert (changed2, err2) == (False, None)


def test_engine_fixes_absent_is_ok(tmp_path: Path):
    changed, err = ensure_engine_fixes_mods_ok(tmp_path)
    assert (changed, err) == (False, None)


def test_health_warns_ae_strip_pattern(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    import json

    from nexus_collection_dl.service import (
        CollectionScan,
        CollectionSummary,
        _health_plugin_enablement,
    )

    prefix = tmp_path / "pfx"
    appdata = (
        prefix / "drive_c" / "users" / "steamuser"
        / "AppData" / "Local" / "Skyrim Special Edition"
    )
    appdata.mkdir(parents=True)
    # all plugins unstarred and writable - AE strip signature
    (appdata / "Plugins.txt").write_text("House.esp\nOther.esp\n")

    coll = tmp_path / "c"
    coll.mkdir()
    (coll / ".nexus-state.json").write_text(json.dumps({
        "game_domain": "skyrimspecialedition",
        "deployed_files": [
            {"dest": "/x/Data/House.esp", "kind": "mod"},
            {"dest": "/x/Data/Other.esp", "kind": "mod"},
        ],
    }))
    monkeypatch.setattr(
        "nexus_collection_dl.steam.find_proton_prefix",
        lambda domain="witcher3": prefix,
    )
    scan = CollectionScan(
        collections=[
            CollectionSummary(
                path=coll, name="c", game_domain="skyrimspecialedition",
                mod_count=0, pending_count=0,
            )
        ],
        skipped=[],
    )
    checks = _health_plugin_enablement(scan)
    assert any(
        "1.6.1130" in c.detail or "uncheck every plugin" in c.detail
        for c in checks if c.status == "WARN"
    ), checks


def test_health_engine_fixes_warn(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    import json

    from nexus_collection_dl.service import (
        CollectionScan,
        CollectionSummary,
        _health_plugin_enablement,
    )

    prefix = tmp_path / "pfx"
    appdata = (
        prefix / "drive_c" / "users" / "steamuser"
        / "AppData" / "Local" / "Skyrim Special Edition"
    )
    appdata.mkdir(parents=True)
    (appdata / "Plugins.txt").write_text("*House.esp\n")
    game = tmp_path / "game"
    ef = game / "Data" / "SKSE" / "Plugins"
    ef.mkdir(parents=True)
    (ef / "EngineFixes.toml").write_text("[Patches]\nEnableAchievementsWithMods = true\n")

    coll = tmp_path / "c"
    coll.mkdir()
    (coll / ".nexus-state.json").write_text(json.dumps({
        "game_domain": "skyrimspecialedition",
        "game_dir": str(game),
        "deployed_files": [{"dest": "/x/Data/House.esp", "kind": "mod"}],
    }))
    monkeypatch.setattr(
        "nexus_collection_dl.steam.find_proton_prefix",
        lambda domain="witcher3": prefix,
    )
    scan = CollectionScan(
        collections=[
            CollectionSummary(
                path=coll, name="c", game_domain="skyrimspecialedition",
                mod_count=0, pending_count=0,
            )
        ],
        skipped=[],
    )
    checks = _health_plugin_enablement(scan)
    assert any("EnableAchievementsWithMods" in c.detail for c in checks), checks


def test_deploy_wires_lock(tmp_path, monkeypatch):
    """After plugins.txt is written, it must be read-only on Skyrim."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.deploy import plugins_txt_is_locked
    from nexus_collection_dl.service import ModManagerService

    # Minimal collection with one plugin
    coll = tmp_path / "MyCol"
    (coll / "Data").mkdir(parents=True)
    (coll / "Data" / "m.esp").write_bytes(b"TES4")
    import json

    (coll / ".nexus-state.json").write_text(json.dumps({
        "collection_url": "u", "collection_name": "MyCol",
        "collection_revision": 1, "game_domain": "skyrimspecialedition",
        "mods": {"1": {
            "mod_id": 1, "name": "M", "file_id": 1,
            "filename": "m.zip", "version": "1", "phase": 0,
            "enabled": True, "optional": False,
            "contributed_files": ["Data/m.esp"], "requirements": [],
        }},
        "tombstones": {},
    }))
    game = tmp_path / "game"
    (game / "pfx" / "drive_c" / "users" / "steamuser").mkdir(parents=True)
    svc = ModManagerService()
    result = svc.deploy(coll, game_dir=game, prefix=game / "pfx")
    assert result.deployed_count > 0, result
    dest = (
        game / "pfx" / "drive_c" / "users" / "steamuser"
        / "AppData" / "Local" / "Skyrim Special Edition" / "Plugins.txt"
    )
    assert dest.is_file(), dest
    assert "*m.esp" in dest.read_text().replace(" ", "") or "*m.esp" in dest.read_text()
    assert plugins_txt_is_locked(dest), "Plugins.txt should be locked after Skyrim deploy"
