"""Conflict detection (0.7.0)."""

from __future__ import annotations

from pathlib import Path


class _FakeMod:
    def __init__(self, name, contributed, position=0):
        self.name = name
        self.filename = name
        self.contributed_files = contributed
        self.position = position


def test_file_overlap_detected():
    from nexus_collection_dl.conflicts import detect_file_overlaps

    mods = {
        "1": _FakeMod("Mod A", ["Data/meshes/armor.nif", "Data/unique.esp"], position=0),
        "2": _FakeMod("Mod B", ["Data/meshes/armor.nif", "Data/other.esp"], position=1),
    }
    overlaps = detect_file_overlaps(mods)
    assert len(overlaps) == 1
    assert overlaps[0].path == "Data/meshes/armor.nif"
    assert set(overlaps[0].mod_names) == {"Mod A", "Mod B"}
    assert overlaps[0].winning_mod == "Mod B"  # higher position wins


def test_no_overlap_when_files_differ():
    from nexus_collection_dl.conflicts import detect_file_overlaps

    mods = {
        "1": _FakeMod("Mod A", ["Data/a.esp"], position=0),
        "2": _FakeMod("Mod B", ["Data/b.esp"], position=1),
    }
    assert detect_file_overlaps(mods) == []


def test_file_overlap_three_mods():
    from nexus_collection_dl.conflicts import detect_file_overlaps

    mods = {
        "1": _FakeMod("A", ["f.nif"], position=0),
        "2": _FakeMod("B", ["f.nif"], position=1),
        "3": _FakeMod("C", ["f.nif"], position=2),
    }
    overlaps = detect_file_overlaps(mods)
    assert len(overlaps) == 1
    assert overlaps[0].winning_mod == "C"


def test_check_conflicts_returns_report():
    from nexus_collection_dl.conflicts import check_conflicts

    mods = {
        "1": _FakeMod("A", ["shared.nif"], position=0),
        "2": _FakeMod("B", ["shared.nif"], position=1),
    }
    report = check_conflicts(mods, Path("/tmp"))
    assert report.total == 1
    assert len(report.file_overlaps) == 1


def test_format_report_empty():
    from nexus_collection_dl.conflicts import ConflictReport, format_report

    assert format_report(ConflictReport()) == "No conflicts found."


def test_format_report_with_overlaps():
    from nexus_collection_dl.conflicts import (
        ConflictReport,
        FileOverlap,
        format_report,
    )

    report = ConflictReport(file_overlaps=[
        FileOverlap(path="f.nif", mod_names=["A", "B"], winning_mod="B"),
    ])
    out = format_report(report)
    assert "f.nif" in out
    assert "winner (by mod position): B" in out


def test_plugin_conflicts_need_two_plugins(tmp_path):
    from nexus_collection_dl.conflicts import detect_plugin_conflicts

    mods = {
        "1": _FakeMod("A", ["Data/a.esp"], position=0),
    }
    assert detect_plugin_conflicts(mods, tmp_path) == []


def test_empty_contributed_files_no_overlap():
    from nexus_collection_dl.conflicts import detect_file_overlaps

    mods = {
        "1": _FakeMod("A", [], position=0),
        "2": _FakeMod("B", [], position=1),
    }
    assert detect_file_overlaps(mods) == []


def test_plugin_record_conflicts_detected(tmp_path):
    """Two plugins overriding the same record conflict. Higher position wins."""
    import struct

    from nexus_collection_dl.conflicts import detect_plugin_conflicts

    def make_esp(records):
        data = b""
        for rec_type, formid, body in records:
            rec_bytes = rec_type.encode("ascii")[:4].ljust(4, b"\x00")
            rec_size = 4 + 4 + len(body)
            data += rec_bytes + struct.pack("<I", rec_size)
            data += struct.pack("<I", 0)  # flags
            data += struct.pack("<I", formid)
            data += body
        return data

    (tmp_path / "a.esp").write_bytes(make_esp([
        ("TES4", 0, b""),
        ("NPC_", 0x12345, b"override A"),
    ]))
    (tmp_path / "b.esp").write_bytes(make_esp([
        ("TES4", 0, b""),
        ("NPC_", 0x12345, b"override B"),
    ]))

    mods = {
        "1": _FakeMod("Plugin A", ["a.esp"], position=0),
        "2": _FakeMod("Plugin B", ["b.esp"], position=1),
    }
    conflicts = detect_plugin_conflicts(mods, tmp_path)
    assert len(conflicts) == 1
    assert conflicts[0].record_id == "00012345"
    assert conflicts[0].winning_plugin == "Plugin B"
    assert set(conflicts[0].plugin_names) == {"Plugin A", "Plugin B"}


def test_no_plugin_conflict_when_records_differ(tmp_path):
    import struct

    from nexus_collection_dl.conflicts import detect_plugin_conflicts

    def make_esp(records):
        data = b""
        for rec_type, formid, body in records:
            rec_bytes = rec_type.encode("ascii")[:4].ljust(4, b"\x00")
            rec_size = 4 + 4 + len(body)
            data += rec_bytes + struct.pack("<I", rec_size)
            data += struct.pack("<I", 0)
            data += struct.pack("<I", formid)
            data += body
        return data

    (tmp_path / "a.esp").write_bytes(make_esp([("NPC_", 0x1, b"x")]))
    (tmp_path / "b.esp").write_bytes(make_esp([("WEAP", 0x2, b"y")]))

    mods = {
        "1": _FakeMod("A", ["a.esp"], position=0),
        "2": _FakeMod("B", ["b.esp"], position=1),
    }
    assert detect_plugin_conflicts(mods, tmp_path) == []
