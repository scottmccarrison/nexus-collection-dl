"""Witcher 3 script merge: combine mods that override the same game script.

W3 loads one copy of a script identity (``scripts/game/player/r4Player.ws``).
If two mods ship it, the game keeps one and disables the rest at start-up.
The fix is a 3-way merge (vanilla + each mod) into a meta-mod that sorts
first and supplies the combined file.

Algorithm and tmpdir/encoding approach adapted from apocalyptech's
w3scriptmerge (BSD-3-Clause, Copyright 2021 Christopher J. Kucera).
Heavy lifting is GNU ``diff3``.

Output encoding decision (Remastered 5.x): write merged scripts using the
vanilla file's encoding and CRLF newlines. Classic W3 used UTF-16; 5.02
vanilla is no-BOM and the game compiles that. Matching vanilla is the
only encoding supported by evidence on this install.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .errmsg import exception_reason
from .w3_install import script_relative_id  # noqa: F401  (re-export for callers)

# Sorts before any real modX name so the game uses these copies first.
MERGED_MOD_NAME = "mod0000_nexusdl_merged"


@dataclass
class MergeOutcome:
    """Result of merging one script identity."""

    script_id: str
    merged_text: str | None
    conflict: bool
    mod_names: list[str]
    error: str | None = None


@dataclass
class MergeReport:
    """All merges for a deploy."""

    outcomes: list[MergeOutcome] = field(default_factory=list)

    @property
    def clean(self) -> list[MergeOutcome]:
        return [o for o in self.outcomes if o.merged_text and not o.conflict and not o.error]

    @property
    def conflicts(self) -> list[MergeOutcome]:
        return [o for o in self.outcomes if o.conflict]

    @property
    def errors(self) -> list[MergeOutcome]:
        return [o for o in self.outcomes if o.error]


def _decode_script(data: bytes) -> str:
    """Decode a .ws file to text. Never raises.

    UTF-16 BOM, UTF-8 BOM, else utf-8 with a latin1 fallback. A deploy
    runs this after state.save(); an uncaught decode error would leave a
    persisted deploy with no result and no post_deploy.
    """
    try:
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return data.decode("utf-16")
        if data[:3] == b"\xef\xbb\xbf":
            return data[3:].decode("utf-8")
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin1", errors="replace")


def _vanilla_encoding(data: bytes) -> str:
    """Codec name matching how vanilla stores this script.

    Classic W3 shipped UTF-16 (often with BOM). Remastered 5.02 vanilla
    is UTF-8 with no BOM. Merged output must match or the game's script
    compiler can reject the file.
    """
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "utf-16"
    if data[:3] == b"\xef\xbb\xbf":
        return "utf-8-sig"
    return "utf-8"


def _write_vanilla_style(text: str, dest: Path, vanilla: Path) -> None:
    """Write merged text the way vanilla is stored.

    Matches vanilla's encoding (UTF-8, UTF-8 BOM, or UTF-16) and newline
    style. Classic-era scripts are UTF-16; 5.02 vanilla is UTF-8 no BOM
    with CRLF.
    """
    data = vanilla.read_bytes()
    uses_crlf = b"\r\n" in data
    encoding = _vanilla_encoding(data)
    out = text.replace("\r\n", "\n")
    if uses_crlf:
        out = out.replace("\n", "\r\n")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(out.encode(encoding))


def _diff3_merge(base: str, mine: str, theirs: str, workdir: Path, label: str) -> tuple[str, bool]:
    """3-way merge mine (accumulated) + theirs against base. Returns (text, conflict)."""
    def _put(name: str, text: str) -> Path:
        p = workdir / f"{label}.{name}"
        p.write_text(text.replace("\r\n", "\n"), encoding="utf-8")
        return p

    p_mine = _put("mine", mine)
    p_base = _put("base", base)
    p_theirs = _put("theirs", theirs)
    try:
        proc = subprocess.run(
            ["diff3", "-m", str(p_mine), str(p_base), str(p_theirs)],
            capture_output=True,
            check=False,
            encoding="utf-8",
        )
    except FileNotFoundError:
        return (
            "diff3 is not installed; install GNU diff3 to merge W3 script collisions",
            True,
        )
    except OSError as e:
        return (exception_reason(e), True)
    # diff3 exits 0 on clean merge, 1 on conflicts, >1 on trouble.
    out = proc.stdout if proc.stdout is not None else ""
    if proc.returncode > 1:
        return (proc.stderr or "diff3 failed"), True
    conflict = proc.returncode == 1 or "<<<<<<<" in out
    return out, conflict


def merge_script_set(
    *,
    vanilla: Path,
    mod_versions: Mapping[str, Path],
    script_id: str,
    workdir: Path,
) -> MergeOutcome:
    """Merge every mod's copy of one script against vanilla.

    ``mod_versions`` maps display name -> on-disk file. Order is the
    caller's (deploy position); first mod is the starting point, the rest
    fold in against vanilla.
    """
    names = list(mod_versions)
    if not names:
        return MergeOutcome(script_id, None, False, [], error="no mod versions")

    try:
        base = _decode_script(vanilla.read_bytes())
    except OSError as e:
        return MergeOutcome(script_id, None, False, names,
            error="vanilla: " + exception_reason(e))

    try:
        acc = _decode_script(mod_versions[names[0]].read_bytes())
    except OSError as e:
        return MergeOutcome(script_id, None, False, names,
            error=f"{names[0]}: {exception_reason(e)}")

    conflict = False
    for name in names[1:]:
        try:
            theirs = _decode_script(mod_versions[name].read_bytes())
        except OSError as e:
            return MergeOutcome(script_id, None, False, names,
            error=f"{name}: {exception_reason(e)}")
        acc, hit = _diff3_merge(base, acc, theirs, workdir, name.replace("/", "_"))
        conflict = conflict or hit

    return MergeOutcome(script_id, acc, conflict, names)


def content_script_rel(dest: str) -> str | None:
    """Path of a script under ``content/``, including ``scripts/``.

    ``Mods/modA/content/scripts/game/a.ws`` -> ``scripts/game/a.ws``.
    That is the path vanilla uses under ``content/content0/`` and where
    the merged meta-mod must place its copy.

    Returns None for paths that escape ``content/`` or are not under
    ``scripts/``. Callers write this string as a relative path; it must
    never contain ``..`` or an absolute prefix.
    """
    d = dest.replace("\\", "/")
    marker = "/content/scripts/"
    if marker in d:
        rest = d.split(marker, 1)[1]
        rel = "scripts/" + rest
    elif d.startswith("content/scripts/"):
        rel = d[len("content/") :]
    else:
        marker = "/content/"
        if marker in d:
            rest = d.split(marker, 1)[1]
            rel = rest or ""
        elif d.startswith("content/"):
            rel = d[len("content/") :]
        else:
            return None
    if not rel:
        return None
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    normalized = "/".join(parts)
    if not normalized.startswith("scripts/"):
        return None
    return normalized or None


def merge_collisions(
    *,
    vanilla_root: Path,
    contributed_by_mod: Mapping[str, Iterable[str]],
    staging_roots: Mapping[str, Path],
) -> MergeReport:
    """Merge every script-relative collision in the loadout.

    ``vanilla_root`` is the game's ``content/content0`` (scripts live under
    ``scripts/...``). ``contributed_by_mod`` is display name -> deploy dests
    or staging-relative paths containing ``content/scripts/...``.
    ``staging_roots`` maps display name -> that mod's staging folder on disk.
    """
    report = MergeReport()
    owners: dict[str, dict[str, Path]] = {}
    for name, dests in contributed_by_mod.items():
        root = staging_roots.get(name)
        if root is None:
            continue
        for dest in dests:
            rel = content_script_rel(dest)
            if not rel or not rel.startswith("scripts/"):
                continue
            direct = Path(root) / "content" / rel
            if direct.is_file():
                owners.setdefault(rel, {})[name] = direct

    if not owners:
        return report

    with tempfile.TemporaryDirectory(prefix="w3merge-") as td:
        workdir = Path(td)
        for rel, versions in sorted(owners.items()):
            if len(versions) < 2:
                continue
            vanilla = Path(vanilla_root) / rel
            outcome = merge_script_set(
                vanilla=vanilla,
                mod_versions=versions,
                script_id=rel,
                workdir=workdir,
            )
            report.outcomes.append(outcome)
    return report


def write_merged_mod(
    report: MergeReport,
    *,
    vanilla_root: Path,
    dest_root: Path,
    mod_name: str = MERGED_MOD_NAME,
) -> list[Path]:
    """Write clean merges into ``dest_root/mod_name/content/<script_id>``.

    The previous merged mod is removed first: a leftover from another
    loadout would keep shipping the old combined scripts. Conflict and
    error outcomes are not written - ``<<<<<<<`` markers would fail script
    compile. Returns the paths written (empty when nothing merged clean).
    """
    mod_dir = Path(dest_root) / mod_name
    # Clear the previous merged mod. We own this folder name; a stale copy
    # from another collection is wrong even if we are about to write here.
    if mod_dir.exists():
        shutil.rmtree(mod_dir)

    written: list[Path] = []
    for outcome in report.clean:
        if not outcome.merged_text:
            continue
        vanilla = Path(vanilla_root) / outcome.script_id
        dest = mod_dir / "content" / outcome.script_id
        _write_vanilla_style(outcome.merged_text, dest, vanilla)
        written.append(dest)
    return written


def owner_from_dest(dest: str) -> str | None:
    """Mod folder name from a deploy dest (``Mods/modX/...`` -> ``modX``).

    Uses the last ``Mods`` segment whose next part looks like a mod folder
    (``mod*`` or ``dlc*``). A parent directory also named ``mods`` (for
    example ``/home/u/mods/SteamLibrary/...``) must not win.
    """
    parts = [p for p in dest.replace("\\", "/").split("/") if p]
    lower = [p.lower() for p in parts]
    for idx in range(len(lower) - 1, -1, -1):
        if lower[idx] != "mods":
            continue
        if idx + 1 < len(parts):
            nxt = lower[idx + 1]
            if nxt.startswith(("mod", "dlc")):
                return parts[idx + 1]
    if "mods" in lower:
        idx = len(lower) - 1 - lower[::-1].index("mods")
        if idx + 1 < len(parts):
            return parts[idx + 1]
    return None


def merge_plan_scripts(
    *,
    vanilla_root: Path,
    file_pairs: Iterable[tuple[Path, str]],
    mods_dir: Path,
) -> tuple[MergeReport, list[Path]]:
    """Merge script collisions from deploy (src, dest) pairs.

    Writes a meta-mod under ``mods_dir/MERGED_MOD_NAME``. Callers copy or
    deploy that folder like any other mod; it sorts first so the game uses
    the merged scripts.

    Returns (report, written paths). Conflicts and errors are reported and
    left unmerged so a broken file never reaches the game.
    """
    by_id: dict[str, dict[str, Path]] = {}
    for src, dest in file_pairs:
        rel = content_script_rel(dest)
        if not rel or not rel.startswith("scripts/"):
            continue
        owner = owner_from_dest(dest) or "unknown"
        path = Path(src)
        if path.is_file():
            by_id.setdefault(rel, {})[owner] = path

    report = MergeReport()
    # Always finish through write_merged_mod so a leftover meta-mod from
    # another collection is cleared even when this deploy has no collisions.
    if any(len(v) > 1 for v in by_id.values()):
        with tempfile.TemporaryDirectory(prefix="w3merge-") as td:
            workdir = Path(td)
            for rel, versions in sorted(by_id.items()):
                if len(versions) < 2:
                    continue
                vanilla = Path(vanilla_root) / rel
                report.outcomes.append(
                    merge_script_set(
                        vanilla=vanilla,
                        mod_versions=versions,
                        script_id=rel,
                        workdir=workdir,
                    )
                )
    written = write_merged_mod(report, vanilla_root=vanilla_root, dest_root=mods_dir)
    return report, written
