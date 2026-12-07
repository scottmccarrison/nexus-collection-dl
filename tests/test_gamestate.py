"""#115: installer conditions can see the game they are installing into.

`fileDependency` and `gameDependency` were undecidable at deploy time,
so multi-game installers like NVAC (which picks SKSE/FOSE/NVSE/OBSE
from the game version and the load order) fell back to the folder
heuristic with a per-mod warning. The warning made the gap visible; this
closes it.

The load order is read from the game's own plugins.txt in the Proton
prefix. That is what the game will see, so it is what the installer
should see.
"""

from __future__ import annotations

import json
from pathlib import Path

from nexus_collection_dl.fomod_plan import (
    load_module_config_text,
    resolve_install_plan,
)

FILE_DEPENDENCY_CONFIG = """
<config>
  <moduleName>T</moduleName>
  <conditionalFileInstalls>
    <patterns>
      <pattern>
        <dependencies>
          <fileDependency file="Master.esm" state="Active"/>
        </dependencies>
        <files><file source="skse/thing.esp" destination="thing.esp"/></files>
      </pattern>
      <pattern>
        <dependencies>
          <fileDependency file="Master.esm" state="Missing"/>
        </dependencies>
        <files><file source="other/thing.esp" destination="thing.esp"/></files>
      </pattern>
    </patterns>
  </conditionalFileInstalls>
</config>
"""


def _write_plugins_txt(prefix: Path, game_domain: str, lines: list[str]) -> Path:
    from nexus_collection_dl.deploy import get_plugins_txt_dest

    dest = get_plugins_txt_dest(prefix, game_domain)
    assert dest is not None, game_domain
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("\n".join(lines) + "\n")
    return dest


def test_read_game_state_sees_active_plugins(tmp_path):
    """The load order the game will see is the one the installer sees."""
    from nexus_collection_dl.game_state import read_game_state

    _write_plugins_txt(
        tmp_path, "skyrimspecialedition", ["*Master.esm", "*Companion.esm"]
    )
    game = read_game_state(tmp_path, "skyrimspecialedition")
    assert game.plugin_states is not None
    assert game.plugin_state("Master.esm") == "Active"
    assert game.plugin_state("Companion.esm") == "Active"


def test_read_game_state_sees_inactive_plugins(tmp_path):
    """Listed but not starred: present and off. Not missing.

    A fileDependency on state="Inactive" is a real question and the
    answer is not "Missing".
    """
    from nexus_collection_dl.game_state import read_game_state

    _write_plugins_txt(tmp_path, "skyrimspecialedition", ["*Master.esm", "Off.esm"])
    game = read_game_state(tmp_path, "skyrimspecialedition")
    assert game.plugin_state("Off.esm") == "Inactive"


def test_read_game_state_reports_missing_plugins(tmp_path):
    """Not listed at all is Missing, which is what the condition means."""
    from nexus_collection_dl.game_state import read_game_state

    _write_plugins_txt(tmp_path, "skyrimspecialedition", ["*Master.esm"])
    game = read_game_state(tmp_path, "skyrimspecialedition")
    assert game.plugin_state("Nowhere.esm") == "Missing"


def test_no_plugins_txt_is_unknown_not_empty(tmp_path):
    """Absent load order means we do not know, not that nothing is active.

    Refusing to guess is what keeps a wrong branch from being picked.
    """
    from nexus_collection_dl.game_state import read_game_state

    game = read_game_state(tmp_path, "skyrimspecialedition")
    assert game.plugin_states is None
    assert game.plugin_state("Anything.esm") is None


def test_file_dependency_resolves_with_a_real_game_state(tmp_path):
    """The point: the condition decides instead of falling back."""
    _write_plugins_txt(tmp_path, "skyrimspecialedition", ["*Master.esm"])
    from nexus_collection_dl.game_state import read_game_state

    game = read_game_state(tmp_path, "skyrimspecialedition")
    config = load_module_config_text(FILE_DEPENDENCY_CONFIG)
    resolved = resolve_install_plan(config, {}, game=game)
    assert not resolved.indeterminate, resolved.notes
    sources = {e.source for e in resolved.entries}
    assert "skse/thing.esp" in sources, sources


def test_file_dependency_picks_the_other_branch_without_the_plugin(tmp_path):
    """The branch is chosen by what is actually installed."""
    _write_plugins_txt(tmp_path, "skyrimspecialedition", ["*Unrelated.esm"])
    from nexus_collection_dl.game_state import read_game_state

    game = read_game_state(tmp_path, "skyrimspecialedition")
    config = load_module_config_text(FILE_DEPENDENCY_CONFIG)
    resolved = resolve_install_plan(config, {}, game=game)
    assert not resolved.indeterminate, resolved.notes
    sources = {e.source for e in resolved.entries}
    assert "other/thing.esp" in sources, sources


def test_without_a_game_state_the_condition_is_still_indeterminate():
    """The gap this closes: no game state, no decision."""
    config = load_module_config_text(FILE_DEPENDENCY_CONFIG)
    resolved = resolve_install_plan(config, {})
    assert resolved.indeterminate, resolved


def test_health_flags_inactive_plugins(tmp_path, monkeypatch):
    """A plugin listed without * is deployed but not enabled."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    from nexus_collection_dl.service import (
        CollectionScan,
        CollectionSummary,
        _health_plugin_enablement,
    )

    prefix = tmp_path / "pfx"
    appdata = prefix / "drive_c" / "users" / "steamuser" / "AppData" / "Local" / "Skyrim Special Edition"
    appdata.mkdir(parents=True)
    (appdata / "Plugins.txt").write_text("*Good.esp\nBad.esp\n")

    coll = tmp_path / "c"
    coll.mkdir()
    (coll / ".nexus-state.json").write_text(json.dumps({
        "collection_url": "u", "collection_name": "c",
        "collection_revision": 1, "game_domain": "skyrimspecialedition",
        "mods": {},
        "deployed_files": [
            {"dest": str(coll / "Data" / "Good.esp"), "kind": "mod"},
            {"dest": str(coll / "Data" / "Bad.esp"), "kind": "mod"},
        ],
    }))

    entry = CollectionSummary(
        path=coll, name="c", game_domain="skyrimspecialedition",
        mod_count=0, pending_count=0,
    )
    # find_proton_prefix is patched in conftest to None; point it at our prefix
    monkeypatch.setattr(
        "nexus_collection_dl.steam.find_proton_prefix",
        lambda domain="witcher3": prefix,
    )
    scan = CollectionScan(collections=[entry], skipped=[])
    checks = _health_plugin_enablement(scan)
    assert any(c.status == "WARN" and "Bad.esp" in c.detail for c in checks), checks
    assert not any("Good.esp" in c.detail and "inactive" in c.detail for c in checks), checks


def test_verify_plugins_txt_enabled(tmp_path):
    from nexus_collection_dl.deploy import verify_plugins_txt_enabled

    dest = tmp_path / "Plugins.txt"
    dest.write_text("*Good.esp\nBad.esp\n")
    missing = verify_plugins_txt_enabled(dest, ["Good.esp", "Bad.esp", "Gone.esp"])
    assert missing == ["Bad.esp", "Gone.esp"]


def test_launch_warns_on_inactive_deployed_plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    import json

    from nexus_collection_dl.launch import _plugin_enable_warnings

    prefix = tmp_path / "pfx"
    appdata = (
        prefix / "drive_c" / "users" / "steamuser"
        / "AppData" / "Local" / "Skyrim Special Edition"
    )
    appdata.mkdir(parents=True)
    (appdata / "Plugins.txt").write_text("House.esp\n")

    coll = tmp_path / "c"
    coll.mkdir()
    (coll / ".nexus-state.json").write_text(json.dumps({
        "game_domain": "skyrimspecialedition",
        "deployed_files": [{"dest": "/x/Data/House.esp", "kind": "mod"}],
    }))
    monkeypatch.setattr(
        "nexus_collection_dl.steam.find_proton_prefix",
        lambda domain="witcher3": prefix,
    )
    monkeypatch.setattr(
        "nexus_collection_dl.config.UserConfig.load",
        lambda *a, **k: type("C", (), {"collections_root": tmp_path})(),
    )
    warns = _plugin_enable_warnings({"game": "skyrimspecialedition", "name": "p"})
    assert any("House.esp" in w for w in warns), warns
