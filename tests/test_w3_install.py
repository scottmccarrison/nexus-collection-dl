"""W3 install-layer behavior: enable-state, script collisions, blob builds."""

from __future__ import annotations

from pathlib import Path

from nexus_collection_dl.w3_install import (
    deployed_but_disabled,
    deployed_mod_keys,
    ensure_mods_enabled,
    mod_settings_key,
    mods_settings_path,
    read_mods_settings,
    read_rsblob_build,
    rsblob_build_mismatch,
    save_buildid,
    script_collisions,
    script_relative_id,
    write_mods_settings,
)


def test_mod_settings_key_from_dest_and_folder():
    assert mod_settings_key("Mods/modGFP_Full/content/blob0.bundle") == "modgfp_full"
    assert mod_settings_key("modGFP_Full") == "modgfp_full"
    assert mod_settings_key("dlc/dlcGFP_Full/content/blob0.bundle") is None
    assert mod_settings_key("bin/x64_dx12/winmm.dll") is None
    # Deploy records store absolute dests (#239 miss: keys were all None).
    assert (
        mod_settings_key(
            "/mnt/games/SteamLibrary/steamapps/common/The Witcher 3/"
            "Mods/modGFP_Full/content/blob0.bundle"
        )
        == "modgfp_full"
    )
    assert (
        mod_settings_key(
            "/mnt/games/SteamLibrary/steamapps/common/The Witcher 3/"
            "dlc/dlcGFP_Full/content/blob0.bundle"
        )
        is None
    )


def test_deployed_mod_keys_collects_mods_folders():
    keys = deployed_mod_keys([
        "Mods/modGFP_Full/content/a",
        "Mods/modmvgs/content/b",
        "dlc/dlcGFP_Full/content/c",
        "bin/x64_dx12/GFP.asi",
    ])
    assert keys == {"modgfp_full", "modmvgs"}


def test_read_write_mods_settings_roundtrip(tmp_path: Path):
    p = tmp_path / "mods.settings"
    write_mods_settings(p, {"modgfp_full": True, "modmvgs": False})
    got = read_mods_settings(p)
    assert got == {"modgfp_full": True, "modmvgs": False}
    # CRLF like the game writes
    assert b"Enabled=true\r\n" in p.read_bytes()


def test_read_mods_settings_missing_and_defaults(tmp_path: Path):
    assert read_mods_settings(tmp_path / "nope") == {}
    p = tmp_path / "mods.settings"
    p.write_bytes(b"[modx]\r\n\r\n[modY]\r\nEnabled=false\r\n")
    got = read_mods_settings(p)
    assert got["modx"] is True  # section with no Enabled line is on
    assert got["mody"] is False


def test_ensure_mods_enabled_writes_only_changes(tmp_path: Path):
    p = tmp_path / "mods.settings"
    write_mods_settings(p, {"modgfp_full": True})
    enabled, left = ensure_mods_enabled(p, ["modgfp_full", "modmvgs"])
    assert enabled == ["modmvgs"]
    assert left == []
    got = read_mods_settings(p)
    assert got["modgfp_full"] is True
    assert got["modmvgs"] is True
    # second call is a no-op
    enabled2, left2 = ensure_mods_enabled(p, ["modgfp_full", "modmvgs"])
    assert enabled2 == []
    assert left2 == []


def test_ensure_mods_enabled_leaves_game_rejects_alone(tmp_path: Path):
    """Game wrote Enabled=false; deploy must not re-enable on every run.

    Reject-memory without a hardcoded list: the game is the oracle.
    """
    p = tmp_path / "mods.settings"
    write_mods_settings(p, {"modmvgs": False, "modgfp_full": True})
    enabled, left = ensure_mods_enabled(p, ["modmvgs", "modgfp_full", "modnew"])
    assert enabled == ["modnew"]
    assert left == ["modmvgs"]
    got = read_mods_settings(p)
    assert got["modmvgs"] is False  # left off
    assert got["modnew"] is True

    # explicit retry re-enables
    enabled2, left2 = ensure_mods_enabled(p, ["modmvgs"], force_keys=["modmvgs"])
    assert enabled2 == ["modmvgs"]
    assert left2 == []


def test_deployed_but_disabled(tmp_path: Path):
    settings = {"modgfp_full": False, "modmvgs": True}
    assert deployed_but_disabled(settings, ["modgfp_full", "modmvgs", "modother"]) == [
        "modgfp_full"
    ]


def test_mods_settings_path_under_prefix(tmp_path: Path):
    prefix = tmp_path / "pfx"
    docs = prefix / "drive_c" / "users" / "steamuser" / "Documents" / "The Witcher 3"
    docs.mkdir(parents=True)
    (docs / "mods.settings").write_text("[modx]\nEnabled=true\n")
    found = mods_settings_path(prefix=prefix)
    assert found == docs / "mods.settings"


def test_mods_settings_path_compatdata_dir_without_pfx_suffix(tmp_path: Path):
    """State stores .../compatdata/<id>; the tree lives under that/pfx/."""
    compat = tmp_path / "compatdata" / "292030"
    docs = compat / "pfx" / "drive_c" / "users" / "steamuser" / "Documents" / "The Witcher 3"
    docs.mkdir(parents=True)
    (docs / "mods.settings").write_text("[modx]\nEnabled=true\n")
    found = mods_settings_path(prefix=compat)
    assert found == docs / "mods.settings"


def test_mods_settings_path_first_boot_directory_without_file(tmp_path: Path):
    prefix = tmp_path / "pfx"
    docs = prefix / "drive_c" / "users" / "gamer" / "Documents" / "The Witcher 3"
    docs.mkdir(parents=True)
    found = mods_settings_path(prefix=prefix)
    assert found == docs / "mods.settings"
    assert not found.is_file()


def test_script_relative_id():
    assert (
        script_relative_id("Mods/modA/content/scripts/game/player/r4Player.ws")
        == "game/player/r4Player.ws"
    )
    assert (
        script_relative_id("mods/modB/content/scripts/game/player/r4Player.ws")
        == "game/player/r4Player.ws"
    )
    assert script_relative_id("Mods/modA/content/blob0.bundle") is None
    assert script_relative_id("bin/x64_dx12/winmm.dll") is None


def test_script_collisions_across_mod_folders():
    """Same script under different mod folders is a merge conflict.

    File-overlap detection is blind to this: the deploy dests differ.
    """
    coll = script_collisions({
        "Gervant First Person": [
            "Mods/modGFP_Full/content/scripts/game/player/r4Player.ws",
            "Mods/modGFP_Full/content/scripts/custom/gfp.ws",
        ],
        "Better Torches Next-Gen": [
            "Mods/modBetterTorchesNextGen/content/scripts/game/player/r4Player.ws",
        ],
        "Alone": [
            "Mods/modAlone/content/scripts/game/player/other.ws",
        ],
    })
    assert coll == {
        "game/player/r4Player.ws": [
            "Better Torches Next-Gen",
            "Gervant First Person",
        ]
    }


def test_read_rsblob_build(tmp_path: Path):
    # Real MVGS header shape: u32, then 0x83+len "x64", 0x87+len "1090143".
    blob = tmp_path / "precompiled.rsblob"
    blob.write_bytes(b"\x01\x00\x00\x00\x83x64\x871090143" + b"\x00" * 8)
    assert read_rsblob_build(blob) == "1090143"


def test_read_rsblob_build_missing(tmp_path: Path):
    assert read_rsblob_build(tmp_path / "nope") is None
    assert read_rsblob_build(tmp_path / "empty") is None


def test_rsblob_build_mismatch():
    assert rsblob_build_mismatch("1090143", "1145604") is True
    assert rsblob_build_mismatch("1145604", "1145604") is False
    assert rsblob_build_mismatch(None, "1145604") is False
    assert rsblob_build_mismatch("1090143", None) is False


def test_save_buildid_from_metadata(tmp_path: Path):
    prefix = tmp_path / "pfx"
    docs = (
        prefix
        / "drive_c"
        / "users"
        / "steamuser"
        / "Documents"
        / "The Witcher 3"
        / "gamesaves"
    )
    docs.mkdir(parents=True)
    (docs / "CheckPoint_x.json").write_text(
        '{"saveMetadata": {"current buildID": "5.0.1145604  P4CL: 13996721"}}'
    )
    assert save_buildid(prefix=prefix) == "1145604"


def test_classify_keeps_dotnet_app_companions(tmp_path: Path):
    """#241: .runtimeconfig.json / .deps.json must deploy next to the exe.

    SKIP_EXTENSIONS treats .json as junk, which left WitcherScriptMerger
    without its runtime config and unable to start.
    """
    from nexus_collection_dl.deploy import classify_files

    (tmp_path / "WitcherScriptMerger.exe").write_bytes(b"mz")
    (tmp_path / "WitcherScriptMerger.dll").write_bytes(b"dll")
    (tmp_path / "WitcherScriptMerger.runtimeconfig.json").write_text("{}")
    (tmp_path / "WitcherScriptMerger.deps.json").write_text("{}")
    (tmp_path / "readme.txt").write_text("docs")

    plan = classify_files(tmp_path, "witcher3")
    dests = {d.as_posix() for _s, d in plan.game_root_files}
    assert "WitcherScriptMerger.runtimeconfig.json" in dests
    assert "WitcherScriptMerger.deps.json" in dests
    assert "WitcherScriptMerger.exe" in dests
    assert "WitcherScriptMerger.dll" in dests
    assert "readme.txt" not in dests


def test_health_reports_merged_scripts_as_ok(tmp_path: Path):
    """Do not tell the user to run Script Merger for files we already merged."""
    from nexus_collection_dl.w3_install import health_findings

    game_dir = tmp_path / "game"
    merged = (
        game_dir
        / "Mods"
        / "mod0000_nexusdl_merged"
        / "content"
        / "scripts"
        / "game"
        / "player"
        / "r4Player.ws"
    )
    merged.parent.mkdir(parents=True)
    merged.write_text("// merged")

    dest_by_mod = {
        "modA": ["Mods/modA/content/scripts/game/player/r4Player.ws"],
        "modB": ["Mods/modB/content/scripts/game/player/r4Player.ws"],
    }
    findings = health_findings(
        prefix=None,
        dest_by_mod=dest_by_mod,
        game_dir=game_dir,
    )
    merged_f = [f for f in findings if f[1] == "W3 script conflict merged"]
    warn_f = [f for f in findings if f[1] == "W3 script conflict"]
    assert len(merged_f) == 1
    assert merged_f[0][0] == "OK"
    assert warn_f == []


def test_health_warns_unmerged_script_conflicts(tmp_path: Path):
    from nexus_collection_dl.w3_install import health_findings

    dest_by_mod = {
        "modA": ["Mods/modA/content/scripts/game/player/r4Player.ws"],
        "modB": ["Mods/modB/content/scripts/game/player/r4Player.ws"],
    }
    findings = health_findings(
        prefix=tmp_path / "prefix", dest_by_mod=dest_by_mod, game_dir=tmp_path / "game"
    )
    assert any(
        f[0] == "WARN" and "not merged" in f[2] for f in findings
    ), findings


def test_health_does_not_flag_rsblob_build_tokens(tmp_path: Path):
    """Three blob tokens load on one install; token != predictive."""
    from nexus_collection_dl.w3_install import health_findings

    findings = health_findings(prefix=tmp_path / "prefix", dest_by_mod={}, staging_by_mod={})
    assert not any("precompiled" in f[1].lower() for f in findings)
    assert not any("build" in f[2].lower() and "compiled" in f[2].lower() for f in findings)


def test_detect_asi_loader_signature():
    from nexus_collection_dl.w3_install import detect_asi_loader

    dests = [
        "bin/x64_dx12/winmm.dll",
        "bin/x64_dx12/GFP.asi",
        "bin/x64_dx12/settings_updater.asi",
        "Mods/modX/content/a.b",
    ]
    assert detect_asi_loader(dests) == "winmm.dll"
    assert detect_asi_loader(["Mods/modX/content/a.b"]) is None
    assert detect_asi_loader(["bin/x64_dx12/winmm.dll"]) is None
    assert detect_asi_loader(
        ["bin/version.dll", "bin/helper.asi"]
    ) == "version.dll"


def test_asi_override_reports_missing_prefix():
    from nexus_collection_dl.w3_install import ensure_asi_override

    changed, err = ensure_asi_override(prefix=None, dll_name="winmm", game_domain="not-a-game")
    assert changed is False
    assert err


def test_detect_asi_loader_requires_sibling_asi():
    """A proxy DLL in bin/ without a sibling .asi is not an ASI loader."""
    from nexus_collection_dl.w3_install import detect_asi_loader

    assert detect_asi_loader(
        ["bin/x64_dx12/winmm.dll", "bin/x64_dx12/GFP.asi"]
    ) == "winmm.dll"
    # .asi lives elsewhere; do not treat bin/winmm.dll as the loader
    assert detect_asi_loader(
        ["bin/x64_dx12/winmm.dll", "Mods/modX/content/helper.asi"]
    ) is None


def test_write_mods_settings_skips_forged_section_keys(tmp_path: Path):
    from nexus_collection_dl.w3_install import read_mods_settings, write_mods_settings

    path = tmp_path / "mods.settings"
    write_mods_settings(
        path,
        {
            "moda": True,
            "evil]\n[modb": False,
            "mod with space": True,
        },
    )
    text = path.read_text(encoding="utf-8")
    assert "[moda]" in text
    assert "modb" not in text
    assert "mod with space" not in text
    data = read_mods_settings(path)
    assert data == {"moda": True}


def test_asi_override_returns_error_when_no_prefix(monkeypatch):
    from nexus_collection_dl import w3_install

    monkeypatch.setattr(w3_install, "find_proton_prefix", lambda d="witcher3": None)
    changed, err = w3_install.ensure_asi_override(None, dll_name="winmm")
    assert changed is False
    assert err
