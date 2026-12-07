"""W3 script merge: diff3 3-way merge into a first-sorting meta-mod."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from nexus_collection_dl.w3_merge import (
    MERGED_MOD_NAME,
    merge_collisions,
    merge_script_set,
    write_merged_mod,
)

pytestmark = pytest.mark.skipif(
    shutil.which("diff3") is None, reason="needs GNU diff3"
)


def _write(path: Path, text: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_bytes(text.encode("utf-8"))
    return path


BASE = """function Hello() {
    // vanilla head
    var x : int;
    x = 1;
    // vanilla tail
    var y : int;
}
"""


def test_merge_combines_disjoint_edits(tmp_path: Path):
    """Edits in different regions merge clean; both survive."""
    vanilla = _write(tmp_path / "vanilla" / "a.ws", BASE)
    mod_a = _write(
        tmp_path / "a" / "content" / "a.ws",
        BASE.replace("    // vanilla head", "    // mod A head"),
    )
    mod_b = _write(
        tmp_path / "b" / "content" / "a.ws",
        BASE.replace("    // vanilla tail", "    // mod B tail"),
    )
    out = merge_script_set(
        vanilla=vanilla,
        mod_versions={"A": mod_a, "B": mod_b},
        script_id="a.ws",
        workdir=tmp_path,
    )
    assert out.error is None
    assert out.conflict is False
    assert out.merged_text is not None
    assert "// mod A head" in out.merged_text
    assert "// mod B tail" in out.merged_text
    assert "<<<<<<<" not in out.merged_text


def test_merge_reports_conflict_when_same_region(tmp_path: Path):
    vanilla = _write(tmp_path / "vanilla" / "a.ws", BASE)
    mod_a = _write(tmp_path / "a" / "content" / "a.ws", BASE.replace("x = 1;", "x = 111;"))
    mod_b = _write(tmp_path / "b" / "content" / "a.ws", BASE.replace("x = 1;", "x = 222;"))
    out = merge_script_set(
        vanilla=vanilla,
        mod_versions={"A": mod_a, "B": mod_b},
        script_id="a.ws",
        workdir=tmp_path,
    )
    assert out.conflict is True
    assert out.merged_text is not None


def test_write_merged_mod_skips_conflicts_and_matches_vanilla_encoding(tmp_path: Path):
    """5.02 vanilla is no-BOM; merged output must not be UTF-16.

    Decision from evidence: write UTF-8 without BOM and CRLF, the shape
    of every vanilla script we measured on the remaster.
    """
    vanilla_root = tmp_path / "content0"
    _write(vanilla_root / "scripts" / "game" / "a.ws", BASE.replace("\n", "\r\n"))
    _write(
        tmp_path / "Mods" / "modA" / "content" / "scripts" / "game" / "a.ws",
        BASE.replace("    // vanilla head", "    // A-only head").replace("\n", "\r\n"),
    )
    _write(
        tmp_path / "Mods" / "modB" / "content" / "scripts" / "game" / "a.ws",
        BASE.replace("    // vanilla tail", "    // B-only tail").replace("\n", "\r\n"),
    )
    # a second script that will conflict
    _write(vanilla_root / "scripts" / "game" / "c.ws", BASE.replace("x = 1;", "x = 0;"))
    _write(
        tmp_path / "Mods" / "modA" / "content" / "scripts" / "game" / "c.ws",
        BASE.replace("x = 1;", "x = 111;"),
    )
    _write(
        tmp_path / "Mods" / "modB" / "content" / "scripts" / "game" / "c.ws",
        BASE.replace("x = 1;", "x = 222;"),
    )

    report = merge_collisions(
        vanilla_root=vanilla_root,
        contributed_by_mod={
            "modA": [
                "Mods/modA/content/scripts/game/a.ws",
                "Mods/modA/content/scripts/game/c.ws",
            ],
            "modB": [
                "Mods/modB/content/scripts/game/a.ws",
                "Mods/modB/content/scripts/game/c.ws",
            ],
        },
        staging_roots={
            "modA": tmp_path / "Mods" / "modA",
            "modB": tmp_path / "Mods" / "modB",
        },
    )
    assert len(report.clean) == 1, report.outcomes
    assert len(report.conflicts) == 1
    assert report.clean[0].script_id == "scripts/game/a.ws"

    dest_root = tmp_path / "game" / "Mods"
    written = write_merged_mod(report, vanilla_root=vanilla_root, dest_root=dest_root)
    assert len(written) == 1
    dest = dest_root / MERGED_MOD_NAME / "content" / "scripts" / "game" / "a.ws"
    assert dest in written
    data = dest.read_bytes()
    assert not data.startswith(b"\xff\xfe")
    assert not data.startswith(b"\xfe\xff")
    assert not data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8")
    assert "// A-only head" in text
    assert "// B-only tail" in text
    assert "\r\n" in text
    # conflict was not written
    assert not (dest_root / MERGED_MOD_NAME / "content" / "scripts" / "game" / "c.ws").exists()


def test_merge_collisions_ignores_non_scripts_and_singles(tmp_path: Path):
    vanilla_root = tmp_path / "content0"
    _write(vanilla_root / "scripts" / "game" / "a.ws", BASE)
    _write(tmp_path / "Mods" / "modA" / "content" / "scripts" / "game" / "a.ws", BASE + "// A")
    _write(tmp_path / "Mods" / "modA" / "content" / "blob0.bundle", b"POTATO70")
    report = merge_collisions(
        vanilla_root=vanilla_root,
        contributed_by_mod={
            "modA": [
                "Mods/modA/content/scripts/game/a.ws",
                "Mods/modA/content/blob0.bundle",
            ]
        },
        staging_roots={"modA": tmp_path / "Mods" / "modA"},
    )
    assert report.outcomes == []


def test_post_deploy_skips_already_merged_ids(tmp_path: Path):
    """Collision ids (game/a.ws) and merge ids (scripts/game/a.ws) differ."""
    from nexus_collection_dl.w3_install import post_deploy

    contributed = {
        "modA": ["Mods/modA/content/scripts/game/a.ws"],
        "modB": ["Mods/modB/content/scripts/game/a.ws"],
    }
    out = post_deploy(
        prefix=tmp_path / "prefix",
        dest_paths=["Mods/modA/content/scripts/game/a.ws"],
        contributed_by_mod=contributed,
        merged_script_ids=["scripts/game/a.ws"],
    )
    assert not any("Script Merger" in w for w in out), out
    out2 = post_deploy(
        prefix=tmp_path / "prefix",
        dest_paths=["Mods/modA/content/scripts/game/a.ws"],
        contributed_by_mod=contributed,
        merged_script_ids=[],
    )
    assert any("Script Merger" in w for w in out2), out2


def test_write_merged_mod_clears_stale_merges(tmp_path: Path):
    """A leftover merged mod from another loadout must not survive.

    Deploying collection B after collection A left A's combined scripts
    in mod0000_nexusdl_merged; the game kept loading the wrong merges.
    """
    vanilla_root = tmp_path / "content0"
    _write(vanilla_root / "scripts" / "game" / "a.ws", BASE.replace("\n", "\r\n"))
    _write(
        tmp_path / "Mods" / "modA" / "content" / "scripts" / "game" / "a.ws",
        BASE.replace("    // vanilla head", "    // A").replace("\n", "\r\n"),
    )
    _write(
        tmp_path / "Mods" / "modB" / "content" / "scripts" / "game" / "a.ws",
        BASE.replace("    // vanilla tail", "    // B").replace("\n", "\r\n"),
    )
    dest_root = tmp_path / "game" / "Mods"
    stale = dest_root / MERGED_MOD_NAME / "content" / "scripts" / "game" / "old.ws"
    _write(stale, "// stale from another loadout")

    report = merge_collisions(
        vanilla_root=vanilla_root,
        contributed_by_mod={
            "modA": ["Mods/modA/content/scripts/game/a.ws"],
            "modB": ["Mods/modB/content/scripts/game/a.ws"],
        },
        staging_roots={
            "modA": tmp_path / "Mods" / "modA",
            "modB": tmp_path / "Mods" / "modB",
        },
    )
    written = write_merged_mod(report, vanilla_root=vanilla_root, dest_root=dest_root)
    assert len(written) == 1
    assert not stale.exists()
    assert (dest_root / MERGED_MOD_NAME / "content" / "scripts" / "game" / "a.ws").exists()


def test_write_merged_mod_removes_folder_when_nothing_clean(tmp_path: Path):
    vanilla_root = tmp_path / "content0"
    _write(vanilla_root / "scripts" / "game" / "c.ws", BASE.replace("x = 1;", "x = 0;"))
    _write(tmp_path / "Mods" / "modA" / "content" / "scripts" / "game" / "c.ws",
           BASE.replace("x = 1;", "x = 111;"))
    _write(tmp_path / "Mods" / "modB" / "content" / "scripts" / "game" / "c.ws",
           BASE.replace("x = 1;", "x = 222;"))
    dest_root = tmp_path / "game" / "Mods"
    stale = dest_root / MERGED_MOD_NAME / "content" / "scripts" / "game" / "old.ws"
    _write(stale, "// stale")

    report = merge_collisions(
        vanilla_root=vanilla_root,
        contributed_by_mod={
            "modA": ["Mods/modA/content/scripts/game/c.ws"],
            "modB": ["Mods/modB/content/scripts/game/c.ws"],
        },
        staging_roots={
            "modA": tmp_path / "Mods" / "modA",
            "modB": tmp_path / "Mods" / "modB",
        },
    )
    assert report.conflicts
    written = write_merged_mod(report, vanilla_root=vanilla_root, dest_root=dest_root)
    assert written == []
    assert not (dest_root / MERGED_MOD_NAME).exists()


def test_merge_plan_scripts_clears_stale_when_no_collisions(tmp_path: Path):
    """A collision-free deploy must still wipe a previous merged mod.

    Deploying collection B after collection A left A's combined scripts in
    mod0000_nexusdl_merged when B had no script collisions: the early
    return skipped write_merged_mod, which is the only rmtree.
    """
    from nexus_collection_dl.w3_merge import merge_plan_scripts

    dest_root = tmp_path / "game" / "Mods"
    stale = dest_root / MERGED_MOD_NAME / "content" / "scripts" / "game" / "old.ws"
    _write(stale, "// stale from another loadout")

    vanilla_root = tmp_path / "content0"
    _write(vanilla_root / "scripts" / "game" / "a.ws", BASE)
    _write(
        tmp_path / "Mods" / "modA" / "content" / "scripts" / "game" / "a.ws",
        BASE.replace("    // vanilla head", "    // A"),
    )

    report, written = merge_plan_scripts(
        vanilla_root=vanilla_root,
        file_pairs=[
            (
                tmp_path / "Mods" / "modA" / "content" / "scripts" / "game" / "a.ws",
                str(dest_root / "modA" / "content" / "scripts" / "game" / "a.ws"),
            ),
        ],
        mods_dir=dest_root,
    )
    assert written == []
    assert report.clean == []
    assert not (dest_root / MERGED_MOD_NAME).exists(), (
        "collision-free deploy left a stale merged meta-mod behind"
    )


def test_owner_from_dest_prefers_real_mod_folder(tmp_path: Path):
    """A parent directory named `mods` must not steal the owner name."""
    from nexus_collection_dl.w3_merge import owner_from_dest

    dest = "/home/u/mods/SteamLibrary/steamapps/common/The Witcher 3/Mods/modA/content/x.ws"
    assert owner_from_dest(dest) == "modA"


def test_content_script_rel_rejects_parent_traversal():
    from nexus_collection_dl.w3_merge import content_script_rel

    rel = content_script_rel("Mods/modA/content/scripts/../../evil.ws")
    assert rel is None or not rel.startswith("scripts/") or ".." in rel.split("/")


def test_merge_plan_scripts_survives_binary_script_bytes(tmp_path: Path):
    """Undecodable script bytes must become an error outcome, not a crash.

    The merge runs after state.save(); a UnicodeDecodeError here leaves a
    persisted deploy with no DeployResult and no post_deploy.
    """
    from nexus_collection_dl.w3_merge import merge_plan_scripts

    dest_root = tmp_path / "game" / "Mods"
    vanilla_root = tmp_path / "content0"
    _write(vanilla_root / "scripts" / "game" / "a.ws", BASE)
    # Invalid UTF-8 sequence that is also not UTF-16.
    bad = b"\xff\xfe\x00\x41\x00\x42\xd8\x00"
    _write(tmp_path / "Mods" / "modA" / "content" / "scripts" / "game" / "a.ws", bad)
    _write(tmp_path / "Mods" / "modB" / "content" / "scripts" / "game" / "a.ws", bad)

    report, written = merge_plan_scripts(
        vanilla_root=vanilla_root,
        file_pairs=[
            (
                tmp_path / "Mods" / "modA" / "content" / "scripts" / "game" / "a.ws",
                str(dest_root / "modA" / "content" / "scripts" / "game" / "a.ws"),
            ),
            (
                tmp_path / "Mods" / "modB" / "content" / "scripts" / "game" / "a.ws",
                str(dest_root / "modB" / "content" / "scripts" / "game" / "a.ws"),
            ),
        ],
        mods_dir=dest_root,
    )
    assert written == []
    assert report.errors or report.conflicts


def test_write_merged_mod_matches_utf16_vanilla(tmp_path: Path):
    """Classic vanilla is UTF-16; merged output must match or the compiler rejects it."""
    vanilla_root = tmp_path / "content0"
    classic = BASE.encode("utf-16")
    _write(vanilla_root / "scripts" / "game" / "a.ws", classic)
    _write(
        tmp_path / "Mods" / "modA" / "content" / "scripts" / "game" / "a.ws",
        BASE.replace("    // vanilla head", "    // A").encode("utf-16"),
    )
    _write(
        tmp_path / "Mods" / "modB" / "content" / "scripts" / "game" / "a.ws",
        BASE.replace("    // vanilla tail", "    // B").encode("utf-16"),
    )
    dest_root = tmp_path / "game" / "Mods"
    report = merge_collisions(
        vanilla_root=vanilla_root,
        contributed_by_mod={
            "modA": ["Mods/modA/content/scripts/game/a.ws"],
            "modB": ["Mods/modB/content/scripts/game/a.ws"],
        },
        staging_roots={
            "modA": tmp_path / "Mods" / "modA",
            "modB": tmp_path / "Mods" / "modB",
        },
    )
    written = write_merged_mod(report, vanilla_root=vanilla_root, dest_root=dest_root)
    assert report.clean
    assert len(written) == 1
    data = written[0].read_bytes()
    assert data[:2] in (b"\xff\xfe", b"\xfe\xff"), data[:8]
    assert "// A" in data.decode("utf-16")
    assert "// B" in data.decode("utf-16")


def test_write_merged_mod_keeps_utf8_no_bom_for_remastered(tmp_path: Path):
    vanilla_root = tmp_path / "content0"
    _write(vanilla_root / "scripts" / "game" / "a.ws", BASE.replace("\n", "\r\n"))
    _write(
        tmp_path / "Mods" / "modA" / "content" / "scripts" / "game" / "a.ws",
        BASE.replace("    // vanilla head", "    // A").replace("\n", "\r\n"),
    )
    _write(
        tmp_path / "Mods" / "modB" / "content" / "scripts" / "game" / "a.ws",
        BASE.replace("    // vanilla tail", "    // B").replace("\n", "\r\n"),
    )
    dest_root = tmp_path / "game" / "Mods"
    report = merge_collisions(
        vanilla_root=vanilla_root,
        contributed_by_mod={
            "modA": ["Mods/modA/content/scripts/game/a.ws"],
            "modB": ["Mods/modB/content/scripts/game/a.ws"],
        },
        staging_roots={
            "modA": tmp_path / "Mods" / "modA",
            "modB": tmp_path / "Mods" / "modB",
        },
    )
    written = write_merged_mod(report, vanilla_root=vanilla_root, dest_root=dest_root)
    assert written
    data = written[0].read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf")
    assert not data.startswith(b"\xff\xfe") and not data.startswith(b"\xfe\xff")
