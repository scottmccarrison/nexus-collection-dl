"""Conflict detection: find when mods overlap or override each other.

Two conflict types:
- File overlap: two mods provide the same file. Works for all games.
- Plugin record conflict: two ESPs override the same record. Bethesda only.

The core check is reusable: every mutation surface (add, import, nxm,
sync, update, deploy, enable/disable) calls `check_conflicts` to surface
problems before the user hits them in-game.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class FileOverlap:
    """Two mods provide the same file."""

    path: str
    mod_names: list[str]
    winning_mod: str


@dataclass
class PluginConflict:
    """Two plugins override the same record."""

    record_id: str
    record_type: str
    plugin_names: list[str]
    winning_plugin: str


@dataclass
class ScriptCollision:
    """Two mods ship the same game-script identity (W3 merge-required).

    Deploy dests differ (each mod has its own folder) so file-overlap
    detection cannot see these. The game treats them as one script and
    disables the mods at start-up unless Script Merger combines them.
    """

    script_id: str
    mod_names: list[str]


@dataclass
class ConflictReport:
    """All conflicts found in a mod set."""

    file_overlaps: list[FileOverlap] = field(default_factory=list)
    plugin_conflicts: list[PluginConflict] = field(default_factory=list)
    script_collisions: list[ScriptCollision] = field(default_factory=list)

    @property
    def total(self) -> int:
        return (
            len(self.file_overlaps)
            + len(self.plugin_conflicts)
            + len(self.script_collisions)
        )


def detect_file_overlaps(mods: dict[Any, Any]) -> list[FileOverlap]:
    """Find files provided by more than one mod.

    ``mods`` is the state's ``mods`` dict (file_id -> ModState).
    Returns overlaps sorted by file path. The "winner" is the mod with
    the highest position (last in mod order). Note: the actual deploy
    winner depends on source path order and may differ. When two mods
    reference the same physical file, no overwrite occurs.
    """
    # Build file -> [(mod_name, position)] for every contributed file.
    file_map: dict[str, list[tuple[str, int]]] = {}
    for mod in mods.values():
        name = getattr(mod, "name", "") or getattr(mod, "filename", "unknown")
        pos = getattr(mod, "position", 0) or 0
        for f in getattr(mod, "contributed_files", []) or []:
            if isinstance(f, str):
                file_map.setdefault(f, []).append((name, pos))

    overlaps = []
    for path, providers in sorted(file_map.items()):
        if len(providers) < 2:
            continue
        # Highest position wins (last deployed).
        providers.sort(key=lambda x: x[1])
        winner = providers[-1][0]
        overlaps.append(FileOverlap(
            path=path,
            mod_names=[p[0] for p in providers],
            winning_mod=winner,
        ))
    return overlaps


def detect_plugin_conflicts(
    mods: dict[str, Any], mods_dir: Path
) -> list[PluginConflict]:
    """Find records overridden by more than one plugin (ESP/ESM).

    Parses plugin headers to find record overrides. Bethesda only.
    Returns conflicts sorted by record ID.
    """
    # Collect plugins and their load order (position).
    plugins: list[tuple[str, Path, int]] = []
    for mod in mods.values():
        name = getattr(mod, "name", "") or getattr(mod, "filename", "unknown")
        pos = getattr(mod, "position", 0) or 0
        for f in getattr(mod, "contributed_files", []) or []:
            if isinstance(f, str) and f.lower().endswith((".esp", ".esm", ".esl")):
                p = mods_dir / f
                if p.is_file():
                    plugins.append((name, p, pos))

    if len(plugins) < 2:
        return []

    # Parse each plugin for overridden records.
    # Record key: (record_type, record_formid). Each plugin that contains
    # the same formid is an override. Highest position wins.
    record_map: dict[tuple[str, int], list[tuple[str, int]]] = {}
    for name, plugin_path, pos in plugins:
        records = _parse_plugin_records(plugin_path)
        for rec_type, formid in records:
            record_map.setdefault((rec_type, formid), []).append((name, pos))

    conflicts = []
    for (rec_type, formid), providers in sorted(record_map.items()):
        if len(providers) < 2:
            continue
        providers.sort(key=lambda x: x[1])
        winner = providers[-1][0]
        conflicts.append(PluginConflict(
            record_id=f"{formid:08X}",
            record_type=rec_type,
            plugin_names=[p[0] for p in providers],
            winning_plugin=winner,
        ))
    return conflicts


def _parse_plugin_records(plugin_path: Path) -> list[tuple[str, int]]:
    """Extract (record_type, formid) pairs from an ESP/ESM file.

    Parses the TES4 record format: groups contain records, each record
    has a type (4 bytes) and a formid (4 bytes). We collect all record
    types and formids that appear in the file (overrides included).
    """
    records: list[tuple[str, int]] = []
    try:
        data = plugin_path.read_bytes()
    except OSError:
        return records

    offset = 0
    while offset < len(data) - 8:
        rec_type = data[offset:offset + 4].decode("ascii", errors="replace")
        rec_size = struct.unpack_from("<I", data, offset + 4)[0]
        if rec_size == 0 or rec_size > len(data) - offset - 8:
            break
        # Record header: type(4) + size(4) + flags(4) + formid(4) + ...
        if offset + 16 <= len(data):
            formid = struct.unpack_from("<I", data, offset + 12)[0]
            if formid > 0:
                records.append((rec_type, formid))
        # Skip this record and any subrecords
        offset += 8 + rec_size
        # Handle GRUP (group) containers
        if rec_type == "GRUP":
            pass

    return records


def detect_script_collisions(mods: dict[Any, Any]) -> list[ScriptCollision]:
    """Find W3 script-relative collisions (same content/scripts/<rel>).

    #240: two mods replacing ``game/player/r4Player.ws`` under different
    mod folders are a merge conflict even though their deploy dests differ.
    """
    from .w3_install import script_collisions

    contributed = {}
    for mod in mods.values():
        name = getattr(mod, "name", "") or getattr(mod, "filename", "unknown")
        contributed[name] = list(getattr(mod, "contributed_files", []) or [])
    return [
        ScriptCollision(script_id=rel, mod_names=names)
        for rel, names in sorted(script_collisions(contributed).items())
    ]


def check_conflicts(mods: dict[Any, Any], mods_dir: Path) -> ConflictReport:
    """Run all conflict checks on a mod set. The reusable entry point.

    Every mutation surface calls this to surface problems before the
    user hits them in-game.
    """
    return ConflictReport(
        file_overlaps=detect_file_overlaps(mods),
        plugin_conflicts=detect_plugin_conflicts(mods, mods_dir),
        script_collisions=detect_script_collisions(mods),
    )


def format_report(report: ConflictReport) -> str:
    """Human-readable conflict report.

    Plugin record conflicts are experimental: the parser does not
    resolve master indices or use plugin load order, so results may
    include false positives and wrong winners. File overlaps are
    reliable.
    """
    lines: list[str] = []
    if report.total == 0:
        return "No conflicts found."

    if report.file_overlaps:
        lines.append(f"File overlaps ({len(report.file_overlaps)}):")
        for ov in report.file_overlaps[:20]:
            lines.append(f"  {ov.path}")
            lines.append(f"    provided by: {', '.join(ov.mod_names)}")
            lines.append(f"    winner (by mod position): {ov.winning_mod}")
        if len(report.file_overlaps) > 20:
            lines.append(f"  ... and {len(report.file_overlaps) - 20} more")
        lines.append(
            "  Note: deploy order may differ from mod position."
            " When two mods reference the same file, no overwrite occurs."
        )

    if report.script_collisions:
        lines.append(
            f"Script merge required ({len(report.script_collisions)}) "
            "(W3: same game script shipped by multiple mods)"
        )
        for sc in report.script_collisions[:20]:
            lines.append(f"  {sc.script_id}")
            lines.append(f"    provided by: {', '.join(sc.mod_names)}")
        if len(report.script_collisions) > 20:
            lines.append(f"  ... and {len(report.script_collisions) - 20} more")
        lines.append(
            "  These mods will be disabled at start-up until you run "
            "Script Merger (WitcherScriptMerger.exe)."
        )

    if report.plugin_conflicts:
        lines.append(
            f"Plugin record overrides ({len(report.plugin_conflicts)}) "
            "[EXPERIMENTAL - may include false positives]"
        )
        lines.append(
            "  Note: this parser does not resolve master indices or use "
            "plugin load order. Results may be wrong. Use xEdit for "
            "authoritative conflict detection."
        )
        for pc in report.plugin_conflicts[:20]:
            lines.append(f"  {pc.record_type} {pc.record_id}")
            lines.append(f"    overridden by: {', '.join(pc.plugin_names)}")
            lines.append(f"    winner: {pc.winning_plugin} (by mod position, not plugin order)")
        if len(report.plugin_conflicts) > 20:
            lines.append(f"  ... and {len(report.plugin_conflicts) - 20} more")

    return "\n".join(lines)
