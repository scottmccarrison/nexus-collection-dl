"""Fixes for adversarial review findings.

1. add_mod must preserve existing per-mod state (enabled, fomod_picks,
   contributed_files) when re-registering a mod.
2. remove must refuse to delete protected files (.nexus-state.json,
   .nexus-backups/) even if contributed_files names them.
"""
from __future__ import annotations

# ---------------------------------------------------------------------------
# 1. add_mod preserves existing state
# ---------------------------------------------------------------------------


def test_add_mod_preserves_enabled(tmp_path):
    from nexus_collection_dl.state import CollectionState

    state = CollectionState(tmp_path)
    state.set_collection_info("u", "n", 1, "skyrimspecialedition")
    state.add_mod({"mod_id": 1, "mod_name": "M", "file_id": 1,
                    "filename": "m.zip", "version": "1", "phase": 0})
    state.mods[1].enabled = False
    state.mods[1].fomod_picks = [{"step": "s", "group": "g", "option": "o"}]
    state.mods[1].contributed_files = ["Data/a.esp"]

    # Re-add the same mod (as sync does for up-to-date mods)
    state.add_mod({"mod_id": 1, "mod_name": "M", "file_id": 1,
                    "filename": "m.zip", "version": "1", "phase": 0})

    m = state.mods[1]
    assert m.enabled is False, "enabled must be preserved"
    assert m.fomod_picks == [{"step": "s", "group": "g", "option": "o"}]
    assert m.contributed_files == ["Data/a.esp"]


def test_add_mod_updates_name_and_version(tmp_path):
    from nexus_collection_dl.state import CollectionState

    state = CollectionState(tmp_path)
    state.set_collection_info("u", "n", 1, "skyrimspecialedition")
    state.add_mod({"mod_id": 1, "mod_name": "Old Name", "file_id": 1,
                    "filename": "m.zip", "version": "1.0", "phase": 0})

    state.add_mod({"mod_id": 1, "mod_name": "New Name", "file_id": 1,
                    "filename": "m.zip", "version": "2.0", "phase": 0})

    m = state.mods[1]
    assert m.name == "New Name"
    assert m.version == "2.0"


# ---------------------------------------------------------------------------
# 2. remove refuses protected files
# ---------------------------------------------------------------------------


def test_remove_refuses_state_file_in_contributed_files(tmp_path):
    """A crafted contributed_files entry must not delete the state file."""
    from nexus_collection_dl.service import ModManagerService
    from nexus_collection_dl.state import CollectionState

    mods = tmp_path / "mods"
    mods.mkdir()
    state = CollectionState(mods)
    state.set_collection_info("u", "n", 1, "skyrimspecialedition")
    state.add_mod({"mod_id": 1, "mod_name": "Evil", "file_id": 1,
                    "filename": "m.zip", "version": "1", "phase": 0})
    state.mods[1].contributed_files = [".nexus-state.json"]
    state.save()

    assert (mods / ".nexus-state.json").exists()

    svc = ModManagerService()
    result = svc.remove_mod(mods, mod_id=1)

    # The state file must still exist
    assert (mods / ".nexus-state.json").exists(), "state file was deleted"
    assert any("refused" in w.lower() or "protected" in w.lower() for w in result.warnings), \
        result.warnings


def test_remove_refuses_nexus_backups_in_contributed_files(tmp_path):
    from nexus_collection_dl.service import ModManagerService
    from nexus_collection_dl.state import CollectionState

    mods = tmp_path / "mods"
    mods.mkdir()
    (mods / ".nexus-backups").mkdir()
    (mods / ".nexus-backups" / "important.bak").write_text("data")

    state = CollectionState(mods)
    state.set_collection_info("u", "n", 1, "skyrimspecialedition")
    state.add_mod({"mod_id": 1, "mod_name": "Evil", "file_id": 1,
                    "filename": "m.zip", "version": "1", "phase": 0})
    state.mods[1].contributed_files = [".nexus-backups/important.bak"]
    state.save()

    svc = ModManagerService()
    result = svc.remove_mod(mods, mod_id=1)

    assert (mods / ".nexus-backups" / "important.bak").exists(), \
        "backup file was deleted"
    assert any("refused" in w.lower() or "protected" in w.lower() for w in result.warnings), \
        result.warnings
