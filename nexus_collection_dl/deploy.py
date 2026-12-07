"""Deploy mods from staging directory to game directory.

Deployment is tracked and reversible:

- Every destination file is fingerprinted (SHA256 for copies, exact link
  target for symlinks) so nexus-dl always knows whether a file on disk is
  still the one it deployed.
- Pre-existing files at a destination (regular files or symlinks) are backed
  up byte-for-byte, including permissions and symlink targets, in a private
  content-addressed store under the collection's state directory
  (``.nexus-backups/``). Undeploy restores those originals.
- Files that were modified outside nexus-dl after deployment are refused on
  removal/replacement instead of being silently destroyed.
- Each mutation is journaled (``.nexus-journal.jsonl``) before and after it
  happens, so an interrupted deploy/undeploy can be recovered on the next run
  without guessing.
"""

import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from .extractor import is_archive

if TYPE_CHECKING:
    from .fomod_plan import GameState, InstallPlan, ModuleConfig

from .errmsg import exception_reason
from .extractor import _fomod_marker_from_name

# Bethesda plugin/archive extensions
BETHESDA_EXTENSIONS = {".esm", ".esp", ".esl", ".ba2"}

# BG3 pak file extension
BG3_PAK_EXTENSION = ".pak"

# BG3 virtual texture extensions (go to Data/ directly, not in pak)
BG3_VIRTUAL_TEXTURE_EXTENSIONS = {".gts", ".gtp"}

# BG3 loose file extensions that go into Data/ structure
BG3_LOOSE_EXTENSIONS = {
    ".dds", ".DDS",  # textures
    ".gr2", ".GR2",  # Granny2 animations/models
    ".lsf", ".lsx",  # Larian save formats
    ".cur",          # cursors
    ".ttf", ".otf",  # fonts
    ".xaml",         # UI
}

# BG3 native mod paths - go to game bin/ not Data/
BG3_NATIVE_MOD_PATHS = {
    "bin",
    "nativemods",
}

# Known asset directories that belong under Data/ (Bethesda)
ASSET_DIRS = {
    "geometries",
    "textures",
    "meshes",
    "scripts",
    "sound",
    "materials",
    "interface",
    "video",
    "terrain",
    "strings",
    "music",
    "shadersfx",
    "vis",
    "seq",
    "lodsettings",
    "grass",
    "facegen",
    "dialogueviews",
    "source",
}

# SFSE files that go in game root (not Data/)
SFSE_ROOT_PATTERNS = {"sfse_loader.exe", "sfse_1_0_32.dll", "sfse_steam_loader.dll"}

# Files/dirs to skip during deployment
SKIP_PATTERNS = {
    "fomod",
    ".nexus-state.json",
    "load-order.txt",
    "plugins.txt",
    "meta.ini",
    ".gitignore",
    "__folder_managed_by_vortex",
    "__macosx",
}

SKIP_EXTENSIONS = {".txt", ".md", ".jpg", ".jpeg", ".png", ".gif", ".pdf", ".log",
                   ".url", ".lnk", ".json"}

# .NET app companions: Foo.exe is dead in the water without these, and
# SKIP_EXTENSIONS would otherwise eat the .json ones (WitcherScriptMerger
# shipped without them and could not start).
_DOTNET_APP_COMPANIONS = (".runtimeconfig.json", ".deps.json")

# Starfield/Skyrim/Fallout INI settings for mod support
GAME_INI_SETTINGS: dict[str, dict[str, Any]] = {
    "starfield": {
        "filename": "StarfieldCustom.ini",
        "sections": {
            "Archive": {
                "bInvalidateOlderFiles": "1",
                "sResourceDataDirsFinal": "",
            },
        },
    },
    "skyrimspecialedition": {
        "filename": "SkyrimCustom.ini",
        "sections": {
            "Archive": {
                "bInvalidateOlderFiles": "1",
                "sResourceDataDirsFinal": "",
            },
        },
    },
    "fallout4": {
        "filename": "Fallout4Custom.ini",
        "sections": {
            "Archive": {
                "bInvalidateOlderFiles": "1",
                "sResourceDataDirsFinal": "",
            },
        },
    },
}

# Game names for Proton Documents path
GAME_DOC_NAMES = {
    "starfield": "Starfield",
    "skyrimspecialedition": "Skyrim Special Edition",
    "fallout4": "Fallout4",
}

# Game names for Proton AppData/Local path
GAME_APPDATA_NAMES = {
    "starfield": "Starfield",
    "skyrimspecialedition": "Skyrim Special Edition",
    "fallout4": "Fallout4",
}

# Pattern for numbered option folders (e.g., "00 - Base", "01 - Main Files")
NUMBERED_OPTION_RE = re.compile(r"^\d{2,3}[\s\-_]+")

# Pattern for versioned SFSE directories (e.g., "sfse_0_2_18")
SFSE_VERSION_DIR_RE = re.compile(r"^sfse_[\d_]+$", re.IGNORECASE)


@dataclass
class DeployedFile:
    """Record of a single deployed file."""

    src: str
    dest: str
    method: str  # "symlink" or "copy"
    kind: str = "mod"  # "mod", "plugins", or "ini"

    def to_dict(self) -> dict:
        return {
            "src": self.src,
            "dest": self.dest,
            "method": self.method,
            "kind": self.kind,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "DeployedFile":
        return cls(
            src=data["src"],
            dest=data["dest"],
            method=data["method"],
            kind=data.get("kind", "mod"),
        )

    @classmethod
    def from_record(cls, record: dict) -> "DeployedFile":
        return cls(
            src=record.get("src", ""),
            dest=record["dest"],
            method=record.get("method", ""),
            kind=record.get("kind", "mod"),
        )


@dataclass
class DeploymentPlan:
    """Classification of files to deploy.

    ``source_root`` is the staging directory the sources live under. It
    is only used to report sources in paths a human can place (a conflict
    message naming two files called ``CapeAF_0.nif`` says nothing);
    ``None`` falls back to whatever the source path is on its own.
    """

    game_root_files: list[tuple[Path, Path]] = field(default_factory=list)
    data_files: list[tuple[Path, Path]] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)
    source_root: Path | None = None
    warnings: list[str] = field(default_factory=list)
    # Source path (as str) to the mod that produced it, so a conflict can
    # name the two mods rather than two paths nobody can attribute. The
    # label is the display name when one is known and the source's
    # top-level folder otherwise: that folder is the mod's own directory
    # in the merged staging tree.
    source_owners: dict[str, str] = field(default_factory=dict)

    @property
    def root_destinations(self) -> int:
        """Distinct game-root destinations this plan writes."""
        return len({str(d) for _s, d in self.game_root_files})

    @property
    def data_destinations(self) -> int:
        """Distinct Data/ destinations this plan writes."""
        return len({str(d) for _s, d in self.data_files})

    @property
    def total_files(self) -> int:
        """Destinations this plan writes, not entries.

        Two entries can name one destination (the later one wins and the
        overwrite is reported as a conflict); that is one file in the game
        dir, so it counts once. Root and data destinations are counted
        separately because they land in different directories.
        """
        return self.root_destinations + self.data_destinations


@dataclass
class DeployResult:
    """Result of a deployment operation."""

    deployed: list[DeployedFile] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _is_witcher3_game(game_domain: str) -> bool:
    return game_domain.lower().replace("-", "").replace("_", "") in (
        "witcher3",
        "thewitcher3wildhunt",
    )


def _is_bg3_game(game_domain: str) -> bool:
    """Check if this is a Baldur's Gate 3 deployment."""
    return game_domain.lower() in ("baldursgate3", "baldurs_gate_3", "bg3")


def _is_vanilla_content0(rel_path: Path) -> bool:
    """True for paths that would overwrite the game's own content0 tree.

    ``content/content0/...`` is the vanilla script/content tree. A few
    old-school patch mods ship replacements there; deploying them
    corrupts the install (Classic scripts over Remastered ones).
    """
    parts = [p.lower() for p in rel_path.parts]
    if not parts:
        return False
    if parts[0] == "content" and len(parts) > 1 and parts[1] == "content0":
        return True
    return parts[0] == "content0"


def classify_file(rel_path: Path, game_domain: str) -> tuple[str, Path] | None:
    """
    Classify a single file and return (target_base, relative_dest) or None to skip.

    target_base values:
        "root"    - game installation root (e.g. bin/)
        "data"    - game Data/ directory
        "staging" - stays in mod staging dir (e.g. .pak files for BG3)

    For BG3:
        .pak files stay in the staging/collection directory and are symlinked to Data/
        bin/ and NativeMods/ go to the game's bin/ directory
        Loose files (DDS, GR2, etc.) with a Data/ prefix go to game Data/
        Virtual textures (.gts, .gtp) go to game Data/
    """
    parts = rel_path.parts
    name = rel_path.name
    name_lower = name.lower()
    suffix_lower = rel_path.suffix.lower()
    lower_parts = [p.lower() for p in parts]

    # .NET companions ride with the exe even though they look like junk .json
    dotnet_companion = name_lower.endswith(_DOTNET_APP_COMPANIONS)

    # Skip metadata/docs/junk
    if not dotnet_companion:
        if name_lower in {p.lower() for p in SKIP_PATTERNS}:
            return None
        if name_lower.startswith("readme"):
            return None
        if name_lower.startswith(("license", "licence")):
            return None
        if suffix_lower in SKIP_EXTENSIONS and suffix_lower not in BETHESDA_EXTENSIONS:
            return None
    if any(p.lower() in SKIP_PATTERNS for p in parts):
        return None
    # Skip Mac OS metadata folders
    if "__macosx" in lower_parts:
        return None

    # ── Witcher 3: archives are game-root-relative ────────────────────────────
    # W3 mod zips ship the game's own layout (bin/, Mods/, mods/, dlc/) and
    # the game reads those from the install root. There is no Data/ layer;
    # the Bethesda default would file everything under game_dir/Data/.
    # Two extra wrinkle: bare modX/dlcX folders (author expects a drop into
    # Mods/ or dlc/) and case splits (mods vs Mods) on a case-sensitive fs.
    if _is_witcher3_game(game_domain):
        if len(parts) < 2:
            return ("root", rel_path)
        top_lower = parts[0].lower()
        rest = Path(*parts[1:])
        if top_lower == "mods":
            return ("root", Path("Mods") / rest)
        if top_lower == "dlc":
            return ("root", Path("dlc") / rest)
        if top_lower.startswith("mod") and top_lower != "mod":
            return ("root", Path("Mods") / rel_path)
        if top_lower.startswith("dlc"):
            return ("root", Path("dlc") / rel_path)
        return ("root", rel_path)

    # ── BG3-specific handling ──────────────────────────────────────────────────
    if _is_bg3_game(game_domain):
        # .pak files stay in the staging directory.
        # nexus-dl's deploy step symlinks all .pak files from staging → Data/
        if suffix_lower == ".pak":
            return ("staging", Path(name))

        # bin/ and NativeMods/ → game root bin/
        if lower_parts[0] in BG3_NATIVE_MOD_PATHS:
            return ("root", Path("bin") / Path(*parts[1:]))

        # Explicit Data/ prefix → strip it and deploy to game Data/
        if lower_parts[0] == "data" and len(parts) > 1:
            remainder = Path(*parts[1:])
            return ("data", remainder)

        # Generated/ prefix → deploy to game Data/Generated/
        if lower_parts[0] == "generated" and len(parts) > 1:
            return ("data", rel_path)

        # Virtual textures → Data/ root
        if suffix_lower in BG3_VIRTUAL_TEXTURE_EXTENSIONS:
            return ("data", Path(name))

        # Loose DDS/GR2/etc at root level → Data/ root
        if len(parts) == 1 and suffix_lower.lower() in {e.lower() for e in BG3_LOOSE_EXTENSIONS}:
            return ("data", Path(name))

        # Subfolder containing Data/ structure (e.g. "ModName/Data/Public/...")
        if "data" in lower_parts:
            data_idx = lower_parts.index("data")
            if data_idx < len(parts) - 1:
                remainder = Path(*parts[data_idx + 1:])
                return ("data", remainder)

        # DLL files at root → game bin/ (native mods)
        if len(parts) == 1 and suffix_lower == ".dll":
            return ("root", Path("bin") / "NativeMods" / name)

        # TOML/INI configs for native mods at root → game bin/NativeMods/
        if len(parts) == 1 and suffix_lower in (".toml", ".ini"):
            return ("root", Path("bin") / "NativeMods" / name)

        # Everything else for BG3 → skip (loose files without clear destination)
        return None

    # ── Non-BG3 (Bethesda) handling ───────────────────────────────────────────

    # SFSE root files
    if name_lower.startswith("sfse_") and suffix_lower in (".exe", ".dll"):
        return ("root", Path(name))

    # Handle SFSE/Plugins/ at various depths
    if "sfse" in lower_parts:
        sfse_idx = lower_parts.index("sfse")
        remainder = Path(*parts[sfse_idx:])
        if lower_parts[0] == "data" and sfse_idx == 1 or sfse_idx == 0:
            return ("data", remainder)

    # Explicit Data/ prefix
    if lower_parts[0] == "data" and len(parts) > 1:
        remainder = Path(*parts[1:])
        return ("data", remainder)

    # Loose plugin/archive files at root
    if len(parts) == 1 and suffix_lower in BETHESDA_EXTENSIONS:
        return ("data", Path(name))

    # Known asset directories at root level
    if lower_parts[0] in ASSET_DIRS:
        return ("data", rel_path)

    # Asset dirs nested inside subdirs
    for i, part_lower in enumerate(lower_parts):
        if part_lower in ASSET_DIRS:
            return ("data", Path(*parts[i:]))

    # DLL at root → game root
    if len(parts) == 1 and suffix_lower == ".dll":
        return ("root", Path(name))

    # INI files at root
    if len(parts) == 1 and suffix_lower == ".ini":
        return ("root", Path(name))

    return ("data", rel_path)


def _fomod_plans(
    mods_dir: Path,
    mod_choices: dict[int, dict],
    fomod_picks: dict[int, list[dict]] | None = None,
    fomod_configs: dict[int, dict] | None = None,
    mod_names: dict[int, str] | None = None,
    game: "GameState | None" = None,
) -> tuple[list[tuple[Path, "InstallPlan | None", tuple[str, ...], str]], list[str]]:
    """Install plans for every readable ModuleConfig of this tree.

    Each plan carries the directory its sources are relative to (the
    config's own position decides that, see ``plan_source_root``) and the
    source paths the config mentions at all, selected or not. The latter
    is ownership: a file under one of them belongs to this mod, and a
    file outside all of them belongs to whatever else shares the tree.

    Configs come from two places. ``fomod_configs`` is the copy each
    mod's extract recorded (``{"member", "xml", "mod_id"}`` keyed by
    file_id): extraction merges every archive into one tree, so a second
    mod's ``fomod/ModuleConfig.xml`` overwrites the first and the tree
    alone can only ever show one of them. Configs still sitting in the
    tree cover collections extracted before copies were recorded; one
    whose path a record already represents is skipped, so a mod is never
    planned twice.

    Choices come from two places: ``fomod_picks`` are the (step, group,
    option) triples a standalone install stored, and ``mod_choices`` is
    the collection manifest's structure. Picks win, because they are the
    more specific record. When the identity is known (a record's own
    file_id and mod_id) only that mod's choices are tried; a config with
    no identity falls back to trying every stored set, which is what
    single-config trees always did.

    A plan is ``None`` when its conditions could not all be evaluated.
    Those mods keep the legacy folder heuristic rather than shipping a
    guessed install.
    """
    from .fomod_plan import (
        load_module_config,
        load_module_config_text,
        plan_source_root,
        resolve_install_plan,
        selections_from_manifest,
    )
    from .fomod_select import Pick, PickError, picks_to_selections

    warnings: list[str] = []

    def _label(file_id: int | None, where: str) -> str:
        if file_id is not None and mod_names and mod_names.get(file_id):
            return str(mod_names[file_id])
        return where

    def picks_to_selections_safe(
        config: "ModuleConfig", stored: list[dict]
    ) -> tuple[dict, list[str], str]:
        """This mod's picks, keeping whatever still matches.

        A pick that no longer names a real option is reported, never
        allowed to erase the picks that still do. The third value is the
        matcher's own refusal reason when the picks could not be read at
        all (an ambiguous name, say): that is not "the option vanished"
        and must not read as if it were.
        """
        try:
            matched, unmatched = picks_to_selections(
                [
                    Pick(
                        step=str(d.get("step", "")),
                        group=str(d.get("group", "")),
                        option=str(d.get("option", "")),
                    )
                    for d in stored
                ],
                config,
            )
        except PickError as e:
            return {}, [], exception_reason(e)
        return (
            dict(matched),
            [f"{p.step}:{p.group}:{p.option}" for p in unmatched],
            "",
        )

    def selections_for(
        config: "ModuleConfig", file_id: int | None, mod_id: int | None, where: str
    ) -> dict:
        """This mod's own picks first, then its own manifest choices."""
        label = _label(file_id, where)
        stale_note = ""
        if file_id is not None and fomod_picks and file_id in fomod_picks:
            stored = fomod_picks[file_id]
            sel, stale, refusal = picks_to_selections_safe(config, stored)
            if refusal:
                warnings.append(
                    f"{label}: the stored FOMOD options could not be read "
                    f"({refusal})"
                )
            elif stale:
                warnings.append(
                    f"{label}: stored FOMOD options that are not in this "
                    f"installer any more were not used: {', '.join(stale)}"
                )
            if sel:
                return sel
            if stored:
                stale_note = (
                    "the stored FOMOD options could not be applied"
                    if refusal
                    else (
                        "none of the stored FOMOD options match this "
                        "installer any more"
                    )
                )
        if mod_id is not None and mod_choices.get(mod_id):
            sel = selections_from_manifest(mod_choices[mod_id], config)
            if sel:
                if stale_note:
                    warnings.append(
                        f"{label}: {stale_note}; using the collection "
                        "manifest's choices"
                    )
                return sel
        if stale_note:
            warnings.append(
                f"{label}: {stale_note}; installing the installer's own defaults"
            )
        return {}

    def selections_guessing(config: "ModuleConfig", where: str) -> dict:
        """Last resort for a config with no recorded identity.

        Only picks and manifest choices no recorded config owns are
        eligible: a recorded mod's options are never guessed onto another
        mod's installer. Whatever matches is a guess and says so.
        """
        for file_id, stored in (fomod_picks or {}).items():
            if fomod_configs and file_id in fomod_configs:
                continue
            sel, stale, refusal = picks_to_selections_safe(config, stored)
            if sel and not stale and not refusal:
                warnings.append(
                    f"{where}: FOMOD options were matched by name from other "
                    "stored choices (this installer has no recorded choices "
                    "of its own)"
                )
                return sel
        for mod_id, choices in mod_choices.items():
            if fomod_configs and any(
                rec.get("mod_id") == mod_id for rec in fomod_configs.values()
            ):
                continue
            matched = selections_from_manifest(choices, config)
            if matched:
                warnings.append(
                    f"{where}: FOMOD options were matched by name from other "
                    "stored choices (this installer has no recorded choices "
                    "of its own)"
                )
                return dict(matched)
        return {}

    def plan_entry(
        source_root: Path,
        config: "ModuleConfig",
        selections: dict,
        where: str,
        label: str,
    ) -> tuple[Path, "InstallPlan | None", tuple[str, ...], str]:
        resolved = resolve_install_plan(config, selections, game=game)
        owned = tuple(entry.source.lower() for entry in config.all_entries())
        if resolved.indeterminate:
            message = (
                f"{where}: installer conditions could not be evaluated "
                "without game state; using the folder-based install"
            )
            detail = "; ".join(resolved.notes)
            if detail:
                message = f"{message} ({detail})"
            warnings.append(message)
        return (source_root, None if resolved.indeterminate else resolved, owned, label)

    plans: list[tuple[Path, InstallPlan | None, tuple[str, ...], str]] = []

    recorded: set[str] = set()
    for file_id, rec in (fomod_configs or {}).items():
        member = str(rec.get("member") or "").replace("\\", "/")
        config = load_module_config_text(str(rec.get("xml") or ""))
        if not member or config is None:
            warnings.append(
                f"{_label(file_id, member or 'a recorded installer')}: the "
                "recorded installer config could not be read; its stored "
                "options cannot be applied"
            )
            continue
        recorded.add(member.lower())
        plans.append(
            plan_entry(
                plan_source_root(mods_dir / member),
                config,
                selections_for(config, file_id, rec.get("mod_id"), member),
                member,
                _label(file_id, member),
            )
        )

    for config_path in sorted(mods_dir.rglob("*")):
        if not config_path.is_file():
            continue
        rel = config_path.relative_to(mods_dir)
        # The same rule the archive marker check uses. Two callers
        # answering "is this a FOMOD installer?" differently is how a
        # user gets behavior that depends on which command they ran.
        if _fomod_marker_from_name(rel.as_posix()) is None:
            continue
        if rel.as_posix().replace("\\", "/").lower() in recorded:
            continue
        where = rel.as_posix()
        config = load_module_config(config_path)
        if config is None:
            continue
        plans.append(
            plan_entry(
                plan_source_root(config_path),
                config,
                selections_guessing(config, where),
                where,
                where,
            )
        )
    return plans, warnings


def _plan_lookup(
    file_path: Path,
    plans: list[tuple[Path, "InstallPlan | None", tuple[str, ...], str]],
) -> tuple["InstallPlan | None", str, str] | None:
    """Locate the plan that owns ``file_path``, if any.

    Returns ``(plan, path under the source root, owner label)`` for the
    config whose entry sources claim the file. A config must not claim
    another mod's files, so a path under some config's source root but
    under none of its entries is owned by nobody and gets no plan. When
    several configs share a source root (two FOMOD mods in one
    collection), the one that owns the file wins rather than whichever
    came first.

    ``file_path`` must be absolute: source roots come from the config's
    own location and are absolute too, and a relative path silently
    matches nothing.
    """
    for source_root, plan, owned_prefixes, label in plans:
        try:
            under = file_path.relative_to(source_root)
        except ValueError:
            continue
        under_s = under.as_posix()
        if any(
            under_s.lower() == prefix or under_s.lower().startswith(prefix + "/")
            for prefix in owned_prefixes
        ):
            return plan, under_s, label
    return None


def classify_files(
    mods_dir: Path,
    game_domain: str,
    mod_choices: dict[int, dict] | None = None,
    fomod_picks: dict[int, list[dict]] | None = None,
    fomod_configs: dict[int, dict] | None = None,
    mod_names: dict[int, str] | None = None,
    game: "GameState | None" = None,
) -> DeploymentPlan:
    """Walk the staging directory and classify all files for deployment.

    Files a FOMOD config claims are installed from its install plan, at
    the destination the config names. ``fomod_picks`` carries the option
    choices a standalone install recorded; ``mod_choices`` is the
    collection manifest's. ``fomod_configs`` is the installer config each
    mod's extract recorded, which is what keeps two FOMOD mods in one
    collection from planning over each other. Everything else keeps the
    folder heuristics: numbered option wrappers, SFSE version directories,
    and the top-level skip set for mods whose config could not be read.
    ``mod_names`` (file id to display name) only improves the wording of
    the plan's warnings.
    """
    from .fomod import build_fomod_skip_set
    fomod_skip = build_fomod_skip_set(mods_dir, mod_choices or {})
    fomod_plans, plan_warnings = _fomod_plans(
        mods_dir, mod_choices or {}, fomod_picks, fomod_configs, mod_names, game=game
    )

    plan = DeploymentPlan(source_root=mods_dir, warnings=plan_warnings)

    for file_path in sorted(mods_dir.rglob("*")):
        if not file_path.is_file():
            continue

        rel = file_path.relative_to(mods_dir)
        parts = rel.parts

        # Skip hidden/tool files at root
        if parts[0].startswith("."):
            plan.skipped.append((rel, "hidden file"))
            continue

        # Files a readable FOMOD config claims follow its install plan.
        hit = _plan_lookup(file_path, fomod_plans)
        if hit is not None:
            fomod_plan, under, owner = hit
            if fomod_plan is not None:
                found = fomod_plan.lookup(under)
                if found is None:
                    plan.skipped.append((rel, "not in the FOMOD install plan"))
                    continue
                plan_dest, _priority = found
                if not plan_dest:
                    plan.skipped.append((rel, "empty FOMOD destination"))
                    continue
                plan.source_owners[str(file_path)] = owner
                plan.data_files.append((file_path, Path(plan_dest)))
                continue

        # Skip unselected FOMOD option folders
        if parts[0] in fomod_skip:
            plan.skipped.append((rel, "unselected FOMOD option"))
            continue

        # Strip wrapper directories (numbered options, SFSE version dirs)
        effective_parts = list(parts)
        while effective_parts and (
            NUMBERED_OPTION_RE.match(effective_parts[0])
            or SFSE_VERSION_DIR_RE.match(effective_parts[0])
        ):
            effective_parts = effective_parts[1:]

        if not effective_parts:
            plan.skipped.append((rel, "empty after stripping option folders"))
            continue

        # A download container is never game content. Archives are kept
        # after extraction so gc can buy the disk back, and they must
        # not land in the game directory. Content sniffing also catches
        # the extension-less names sync gives them.
        if is_archive(file_path):
            plan.skipped.append((rel, "download archive"))
            continue

        effective_rel = Path(*effective_parts)

        # Never overwrite the game's own content0 tree. Classic Community
        # Patch-style mods ship content/content0/scripts/...; those are
        # vanilla replacements and deploying them corrupts the install.
        if _is_witcher3_game(game_domain) and _is_vanilla_content0(effective_rel):
            plan.skipped.append((rel, "vanilla content0 overwrite refused"))
            plan.warnings.append(
                f"{rel}: targets the game's content0 tree; skipped. "
                "Overwriting vanilla scripts corrupts the install. "
                "Install this mod manually if you accept that risk."
            )
            continue

        result = classify_file(effective_rel, game_domain)

        if result is None:
            plan.skipped.append((rel, "skipped"))
            continue

        target_base, dest_rel = result

        # The top-level folder is the mod's own directory in the merged
        # staging tree: the closest thing to a mod identity the folder
        # heuristic has.
        plan.source_owners[str(file_path)] = parts[0]

        if target_base == "staging":
            # For BG3 paks: they stay in place, deploy will symlink them to Data/
            plan.data_files.append((file_path, dest_rel))
        elif target_base == "root":
            plan.game_root_files.append((file_path, dest_rel))
        else:
            plan.data_files.append((file_path, dest_rel))

    return plan




# ---------------------------------------------------------------------------
# Safe deployment machinery
# ---------------------------------------------------------------------------

BACKUPS_DIRNAME = ".nexus-backups"
JOURNAL_FILENAME = ".nexus-journal.jsonl"

# Backup blobs are content-addressed: names are exactly a lowercase SHA256
# hex digest. Anything else (traversal, absolute paths, junk from a corrupted
# record) is rejected before it can steer reads or deletes outside the store.
_BACKUP_NAME_RE = re.compile(r"^[0-9a-f]{64}$")


def _check_backup_name(name: str) -> str:
    if not isinstance(name, str) or not _BACKUP_NAME_RE.match(name):
        raise DeployError(f"invalid backup reference in deployment record: {name!r}")
    return name


class DeployError(Exception):
    """Raised when a deployment operation is refused or fails.

    Refusals are deliberate: nexus-dl fails closed rather than destroy files
    it cannot positively identify as its own.
    """


class UndeployError(DeployError):
    """Raised when undeploy could not safely remove everything.

    Carries structured detail so callers can show exactly which
    paths were refused or failed instead of reporting a clean success.
    """

    def __init__(self, removed: int, refused: list[str], failed: list[str]):
        self.removed = removed
        self.refused = refused
        self.failed = failed
        parts = [f"Undeploy incomplete: removed {removed} file(s)."]
        if refused:
            parts.append(f"Refused ({len(refused)}):")
            parts.extend(f"  - {r}" for r in refused)
        if failed:
            parts.append(f"Failed ({len(failed)}):")
            parts.extend(f"  - {f}" for f in failed)
        parts.append(
            "State was kept for the remaining entries; fix the reported "
            "issues and run undeploy again."
        )
        super().__init__("\n".join(parts))


def sha256_file(path: Path) -> str:
    """SHA256 hex digest of a file's bytes. Raises DeployError if unreadable."""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
    except OSError as e:
        raise DeployError(f"cannot read {path}: {exception_reason(e)}")
    return h.hexdigest()


def is_legacy_record(rec: dict) -> bool:
    """True for ownership records written before 0.2.1.

    Legacy records carry only src/dest/method: no deployment fingerprint and
    no backup information, so originals destroyed by pre-0.2.1 deploys cannot
    be restored and removals require a content match against the staging
    source.
    """
    return (
        "sha256" not in rec
        and "link_target" not in rec
        and "had_original" not in rec
    )


class BackupStore:
    """Content-addressed store for originals replaced during deployment.

    Backups live in a private directory (0700) under the collection's state
    directory and are named by the SHA256 of their content, so identical
    original content is stored once even when several destinations or
    repeated deploys reference it. Backup files are never deleted while any
    operation is failing; they are only dropped after their content has been
    verifiably restored to its original location.
    """

    def __init__(self, mods_dir: Path):
        self.dir = Path(mods_dir) / BACKUPS_DIRNAME

    def _ensure_dir(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.dir, 0o700)
        except OSError:
            pass

    def path_for(self, name: str) -> Path:
        return self.dir / _check_backup_name(name)

    def store_file(self, path: Path) -> tuple[str, int]:
        """Back up a regular file. Returns (backup_name, original_mode).

        The copy is staged inside the backup directory and renamed into
        place, and the copy's hash is verified against the pre-read hash so
        a file changing mid-backup is detected instead of stored.
        """
        path = Path(path)
        st = path.stat()
        mode = stat.S_IMODE(st.st_mode)
        sha = sha256_file(path)
        self._ensure_dir()
        final = self.dir / sha
        if final.exists():
            return sha, mode
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".tmp-backup-")
        try:
            h = hashlib.sha256()
            with os.fdopen(fd, "wb") as out, open(path, "rb") as src_f:
                while True:
                    chunk = src_f.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    h.update(chunk)
                out.flush()
                os.fsync(out.fileno())
            if h.hexdigest() != sha:
                raise DeployError(
                    f"{path} changed while it was being backed up; refusing "
                    f"to deploy over a moving file"
                )
            os.replace(tmp, final)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return sha, mode

    def verify(self, name: str, expected_sha: str) -> bool:
        """True when the named backup exists and hashes to expected_sha."""
        try:
            p = self.path_for(name)
        except DeployError:
            return False
        if not p.is_file():
            return False
        try:
            return sha256_file(p) == expected_sha
        except DeployError:
            return False

    def drop(self, name: str) -> None:
        """Remove a backup whose content is confirmed restored and unreferenced.

        Invalid names are ignored rather than resolved: a corrupted record
        must never steer a delete outside the backup store.
        """
        try:
            p = self.path_for(name)
        except DeployError:
            return
        try:
            p.unlink()
        except OSError:
            pass


def validate_dest(dest: Path, root: Path, create_parents: bool = False) -> None:
    """Ensure dest is safely contained within root before any mutation.

    Fails closed when:
      - dest is not absolute or lexically inside root,
      - any parent directory between root and dest is a symlink (so we never
        mutate through a link that points outside the game directory),
      - after parent creation, the fully resolved parent falls outside the
        fully resolved root.
    """
    dest = Path(dest)
    root = Path(root)
    if not dest.is_absolute():
        raise DeployError(f"refusing non-absolute destination path: {dest}")
    norm_dest = Path(os.path.normpath(dest))
    norm_root = Path(os.path.normpath(root))
    try:
        rel = norm_dest.relative_to(norm_root)
    except ValueError:
        raise DeployError(
            f"refusing destination outside the trusted directory: {norm_dest} "
            f"is not inside {norm_root}"
        )
    cur = norm_root
    for part in rel.parts[:-1]:
        cur = cur / part
        if cur.is_symlink():
            raise DeployError(
                f"refusing to mutate through symlinked parent directory: {cur}"
            )
    if create_parents:
        dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.parent.exists():
        raise DeployError(
            f"destination parent directory does not exist: {dest.parent}"
        )
    real_parent = Path(os.path.realpath(dest.parent))
    real_root = Path(os.path.realpath(norm_root))
    if real_parent != real_root and real_root not in real_parent.parents:
        raise DeployError(
            f"refusing destination whose resolved parent {real_parent} falls "
            f"outside the resolved trusted directory {real_root}"
        )


def _pick_root(dest: Path, roots: list[Path]) -> Path | None:
    """Return the most specific trusted root containing dest, or None."""
    norm = Path(os.path.normpath(dest))
    best: Path | None = None
    for root in roots:
        r = Path(os.path.normpath(root))
        try:
            norm.relative_to(r)
        except ValueError:
            continue
        if best is None or len(str(r)) > len(str(best)):
            best = r
    return best


def fingerprint_state(dest: Path, rec: dict) -> tuple[str, str | None, str | None]:
    """Classify what currently sits at dest relative to an ownership record.

    Returns (state, actual_sha256, actual_link_target) where state is one of:
      "deployed" - dest still holds exactly what the record deployed
      "original" - dest holds the pre-deployment original recorded in rec
      "absent"   - dest does not exist
      "unknown"  - something else (externally modified/replaced)

    Legacy records are matched against their staging source instead of a
    recorded fingerprint.
    """
    try:
        st = os.lstat(dest)
    except FileNotFoundError:
        return "absent", None, None
    except OSError:
        return "unknown", None, None

    if stat.S_ISLNK(st.st_mode):
        try:
            target = os.readlink(dest)
        except OSError:
            return "unknown", None, None
        link_target = rec.get("link_target")
        if link_target is not None:
            if target == link_target:
                return "deployed", None, target
            if rec.get("orig_link_target") is not None and target == rec["orig_link_target"]:
                return "original", None, target
            return "unknown", None, target
        # Legacy symlink record: the deployed link pointed at the source.
        if rec.get("method") == "symlink":
            src = rec.get("src", "")
            try:
                resolved = str(Path(src).resolve())
            except OSError:
                resolved = ""
            if src and target in (src, resolved):
                return "deployed", None, target
        return "unknown", None, target

    if stat.S_ISREG(st.st_mode):
        rec_sha = rec.get("sha256")
        if rec_sha:
            try:
                actual = sha256_file(dest)
            except DeployError:
                return "unknown", None, None
            if actual == rec_sha:
                return "deployed", actual, None
            if rec.get("orig_sha256") and actual == rec["orig_sha256"]:
                return "original", actual, None
            return "unknown", actual, None
        # Symlink-method records carry no content sha: a regular file at
        # dest can only be the recorded original or something external.
        # (Legacy records lack sha256, link_target, AND had_original, so
        # they never have orig_sha256 and fall through to the source match.)
        if rec.get("orig_sha256"):
            try:
                actual = sha256_file(dest)
            except DeployError:
                return "unknown", None, None
            if actual == rec["orig_sha256"]:
                return "original", actual, None
            return "unknown", actual, None
        # Legacy copy record: compare against the staging source content.
        # Current-format records must never match by source content: a
        # symlink deployment whose dest was externally replaced by a regular
        # file is not ours even when the bytes equal the staging source
        # (ownership is positive per kind), so it stays "unknown".
        if is_legacy_record(rec):
            src = rec.get("src", "")
            src_path = Path(src)
            if src and src_path.is_file():
                try:
                    actual = sha256_file(dest)
                    if actual == sha256_file(src_path):
                        return "deployed", actual, None
                except DeployError:
                    return "unknown", None, None
        return "unknown", None, None

    return "unknown", None, None


def matches_deployed(dest: Path, rec: dict) -> bool:
    """True when dest still holds exactly what rec deployed."""
    return fingerprint_state(dest, rec)[0] == "deployed"


class DeployJournal:
    """Append-only journal of deployment mutations.

    An intent line is fsynced before each destination mutation and a
    completion line is appended after it. recover_ownership() folds the
    journal into the saved ownership records on the next run, resolving
    dangling intents by fingerprinting destinations, so an interrupted
    deploy/undeploy never requires guessing and never loses track of files.
    """

    def __init__(self, mods_dir: Path):
        self.path = Path(mods_dir) / JOURNAL_FILENAME

    def exists(self) -> bool:
        return self.path.exists()

    def append(self, entry: dict) -> None:
        entry = dict(entry)
        entry["v"] = 1
        entry["ts"] = datetime.now(timezone.utc).isoformat()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a") as f:
            f.write(json.dumps(entry) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def deploy_intent(self, record: dict) -> None:
        self.append({"op": "deploy_intent", "record": record})

    def deploy_done(self, dest: str) -> None:
        self.append({"op": "deploy_done", "dest": str(dest)})

    def undeploy_intent(self, dest: str) -> None:
        self.append({"op": "undeploy_intent", "dest": str(dest)})

    def undeploy_done(self, dest: str) -> None:
        self.append({"op": "undeploy_done", "dest": str(dest)})

    def clear(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass

    def read(self) -> list[dict]:
        entries: list[dict] = []
        try:
            with open(self.path) as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        entries.append({"op": "corrupt"})
        except FileNotFoundError:
            return []
        except OSError:
            return []
        return entries


def _stage_symlink(parent: Path, target: str) -> Path | None:
    """Create a uniquely named symlink in parent for atomic os.replace publish."""
    for _ in range(10):
        candidate = Path(parent) / f".nexus-link-{os.getpid()}-{uuid4().hex[:12]}"
        try:
            os.symlink(target, candidate)
            return candidate
        except FileExistsError:
            continue
        except OSError:
            return None
    return None


def _restore_original(
    dest: Path, rec: dict, backups: BackupStore, pre_verified: bool = False
) -> tuple[bool, str]:
    """Restore the recorded original at dest, atomically replacing whatever
    is currently there (typically the deployed file).

    The original is staged beside dest and published with os.replace only
    after its hash is re-verified, so dest is never left empty and a corrupt
    backup copy never replaces the deployed file. Returns (ok, message).
    """
    orig_target = rec.get("orig_link_target")
    if orig_target:
        tmp_link = _stage_symlink(dest.parent, orig_target)
        if tmp_link is None:
            return False, f"could not stage the original symlink for {dest}"
        try:
            os.replace(tmp_link, dest)
            return True, ""
        except OSError as e:
            return False, f"could not restore original symlink at {dest}: {exception_reason(e)}"
        finally:
            try:
                tmp_link.unlink(missing_ok=True)  # no-op once replaced
            except OSError:
                pass

    backup_name = rec.get("backup")
    orig_sha = rec.get("orig_sha256")
    if not backup_name or not orig_sha:
        return False, f"no backup recorded for the original of {dest}; cannot restore"
    if not pre_verified and not backups.verify(backup_name, orig_sha):
        return False, (
            f"backup of the original of {dest} is missing or corrupt "
            f"({backup_name}); refusing to restore"
        )
    try:
        backup_path = backups.path_for(backup_name)
    except DeployError as e:
        return False, exception_reason(e)

    tmp: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=".nexus-restore-")
        tmp = Path(tmp_name)
        h = hashlib.sha256()
        with os.fdopen(fd, "wb") as out, open(backup_path, "rb") as bf:
            while True:
                chunk = bf.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
            out.flush()
            os.fsync(out.fileno())
        if h.hexdigest() != orig_sha:
            return False, (
                f"backup of the original of {dest} failed verification during "
                f"restore (corrupt copy); the deployed file was left in place"
            )
        mode = rec.get("orig_mode")
        if isinstance(mode, int):
            os.chmod(tmp, mode)
        os.replace(tmp, dest)
        tmp = None
    except OSError as e:
        return False, f"could not restore original at {dest}: {exception_reason(e)}"
    finally:
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass
    return True, ""


def recover_ownership(
    deployed_files: list[dict], mods_dir: Path, roots: list[Path]
) -> tuple[dict[str, dict], list[str]]:
    """Fold the mutation journal into the saved ownership records.

    Returns (ownership, reports):
      ownership: dest -> record, exactly one effective record per destination
      reports: human-readable notes about recovered or kept entries

    `roots` are the trusted directories from configuration (game dir, proton
    prefix), never from journal content. Any recovery mutation (restoring an
    original) is containment-validated against those roots first; a journal
    entry pointing outside them is kept for review and never touched.
    Dangling intents (crash between intent and completion) are resolved by
    fingerprinting the destination against the record. Files that cannot be
    positively identified are kept for review, never deleted, and backups are
    retained whenever a recovery step fails.
    """
    ownership: dict[str, dict] = {}
    for rec in deployed_files:
        if isinstance(rec, dict) and rec.get("dest"):
            ownership[str(rec["dest"])] = rec

    journal = DeployJournal(mods_dir)
    entries = journal.read()
    if not entries:
        return ownership, []

    backups = BackupStore(mods_dir)
    reports: list[str] = []
    pending_deploys: dict[str, dict] = {}
    pending_undeploys: list[str] = []

    def _safe_restore(dest_str: str, rec: dict) -> tuple[bool, str]:
        """Restore an original only inside a trusted, validated location."""
        dest = Path(dest_str)
        root = _pick_root(dest, roots)
        if root is None:
            return False, (
                "destination is not inside any trusted game/prefix directory "
                "on record; refusing to restore"
            )
        try:
            validate_dest(dest, root, create_parents=False)
        except DeployError as e:
            return False, exception_reason(e)
        return _restore_original(dest, rec, backups)

    for entry in entries:
        op = entry.get("op")
        if op == "deploy_intent":
            entry_rec = entry.get("record")
            if isinstance(entry_rec, dict) and entry_rec.get("dest"):
                pending_deploys[str(entry_rec["dest"])] = entry_rec
        elif op == "deploy_done":
            dest = str(entry.get("dest", ""))
            entry_rec = pending_deploys.pop(dest, None)
            if entry_rec is not None:
                ownership[dest] = entry_rec
            else:
                reports.append(
                    f"journal: deploy completion without a matching intent for "
                    f"{dest} (ignored)"
                )
        elif op == "undeploy_intent":
            dest = str(entry.get("dest", ""))
            if dest not in pending_undeploys:
                pending_undeploys.append(dest)
        elif op == "undeploy_done":
            dest = str(entry.get("dest", ""))
            if dest in pending_undeploys:
                pending_undeploys.remove(dest)
            ownership.pop(dest, None)
        elif op == "corrupt":
            reports.append("journal: skipped an unreadable journal line")

    # Dangling deploy intents: interrupted after backup/intent, before or
    # after install, without the completion line.
    for dest_str, rec in pending_deploys.items():
        dest_path = Path(dest_str)
        fp = fingerprint_state(dest_path, rec)[0]
        if fp == "deployed":
            ownership[dest_str] = rec
            reports.append(
                f"recovered {dest_path}: install completed but was not recorded; "
                f"now tracked"
            )
        elif fp == "original":
            reports.append(
                f"recovered {dest_path}: interrupted before install; original left "
                f"in place"
            )
        elif fp == "absent":
            if rec.get("had_original"):
                ok, msg = _safe_restore(dest_str, rec)
                if ok:
                    reports.append(
                        f"recovered {dest_path}: restored the original after an "
                        f"interrupted deploy"
                    )
                else:
                    ownership[dest_str] = rec
                    reports.append(
                        f"{dest_path}: interrupted deploy and restore failed: {msg}"
                    )
            # No original recorded: nothing was there, nothing was installed.
        else:
            ownership[dest_str] = rec
            reports.append(
                f"{dest_path}: an interrupted deploy left unexpected content at "
                f"the destination; keeping the record for review (nothing "
                f"was deleted)"
            )

    # Dangling undeploy intents: interrupted midway through removal.
    for dest_str in pending_undeploys:
        undeploy_rec = ownership.get(dest_str)
        if undeploy_rec is None:
            continue
        dest_path = Path(dest_str)
        fp = fingerprint_state(dest_path, undeploy_rec)[0]
        if fp == "deployed":
            reports.append(
                f"{dest_path}: interrupted undeploy; removal will be retried on "
                f"the next run"
            )
        elif fp == "original":
            ownership.pop(dest_str, None)
            reports.append(
                f"recovered {dest_path}: undeploy had already restored the original"
            )
        elif fp == "absent":
            if undeploy_rec.get("had_original"):
                ok, msg = _safe_restore(dest_str, undeploy_rec)
                if ok:
                    ownership.pop(dest_str, None)
                    reports.append(
                        f"recovered {dest_path}: restored the original after an "
                        f"interrupted undeploy"
                    )
                else:
                    reports.append(
                        f"{dest_path}: interrupted undeploy and restore failed: {msg}"
                    )
            else:
                ownership.pop(dest_str, None)
        else:
            reports.append(
                f"{dest_path}: an interrupted undeploy left unexpected content at "
                f"the destination; keeping the record for review (nothing "
                f"was deleted)"
            )

    return ownership, reports


def prepare_deploy(
    src: Path,
    dest: Path,
    method: str,
    root: Path,
    backups: BackupStore,
    prior: dict | None = None,
    kind: str = "mod",
) -> tuple[dict, dict]:
    """Validate one src -> dest deployment and secure any original backup.

    Returns (record, current_state). The only mutation performed here is
    securing the backup of an unowned original. Raises DeployError whenever
    deploying would be unsafe or irreversible:

      - destination outside the trusted root, or reached through a symlinked
        parent directory,
      - destination is a directory or special file,
      - destination holds a file we deployed that was modified externally
        (mod files only; shared config files are re-merged instead),
      - source is missing or unreadable.

    `prior` is the previous ownership record for this destination (from an
    earlier run or earlier in this run), or None.
    """
    src = Path(src)
    dest = Path(dest)

    ours = False
    inherit: dict | None = None
    external = False
    if prior is not None:
        fp = fingerprint_state(dest, prior)[0]
        if fp == "deployed":
            ours = True
            inherit = prior
        elif fp == "absent":
            # Our file was deleted externally; reinstalling destroys nothing.
            inherit = prior
        elif fp == "original":
            # Destination holds the pristine original again (e.g. a manual
            # restore): treat it as an unowned original and back it up.
            inherit = None
        elif kind == "mod":
            raise DeployError(
                f"refused: {dest} was changed outside nexus-dl after it was "
                f"deployed; not replacing it (restore or remove it manually, "
                f"then re-run)"
            )
        else:
            # Shared config files (plugins.txt, game INI) are also written by
            # the game itself. External edits are re-merged, and the pristine
            # original backup from the first tracked write is carried forward.
            inherit = prior
            external = True

    validate_dest(dest, root, create_parents=True)

    try:
        st = os.lstat(dest)
    except FileNotFoundError:
        st = None
    except OSError as e:
        raise DeployError(f"cannot inspect destination {dest}: {exception_reason(e)}")

    if st is not None and not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
        raise DeployError(
            f"refused: {dest} is not a regular file or symlink; cannot deploy over it"
        )

    had_original = False
    orig_sha: str | None = None
    orig_target: str | None = None
    orig_mode: int | None = None
    backup_name: str | None = None

    if inherit is not None and inherit.get("had_original"):
        had_original = True
        orig_sha = inherit.get("orig_sha256")
        orig_target = inherit.get("orig_link_target")
        orig_mode = inherit.get("orig_mode")
        backup_name = inherit.get("backup")

    if st is not None and not ours:
        if inherit is not None:
            # Config re-merge: pristine-original fields were already carried
            # from inherit above (which may legitimately record "no
            # original"); just secure the current externally-managed content
            # so nothing is overwritten without a backup.
            if stat.S_ISREG(st.st_mode):
                backups.store_file(dest)
        elif stat.S_ISLNK(st.st_mode):
            orig_target = os.readlink(dest)
            had_original = True
        else:
            backup_name, orig_mode = backups.store_file(dest)
            orig_sha = backup_name  # content-addressed: name is the sha256
            had_original = True

    # Planned deployment fingerprint: a snapshot of what we are installing.
    if method == "symlink":
        resolved = Path(src).resolve()
        if not resolved.is_file():
            raise DeployError(
                f"refused: source file is missing or not a regular file: {src}"
            )
        link_target: str | None = str(resolved)
        sha: str | None = None
    elif method == "copy":
        if not src.is_file():
            raise DeployError(
                f"refused: source file is missing or not a regular file: {src}"
            )
        link_target = None
        sha = sha256_file(src)
    else:
        raise DeployError(f"unknown deploy method: {method}")

    record = {
        "src": str(src),
        "dest": str(dest),
        "method": method,
        "kind": kind,
        "sha256": sha,
        "link_target": link_target,
        "had_original": had_original,
        "orig_sha256": orig_sha,
        "orig_link_target": orig_target,
        "orig_mode": orig_mode,
        "backup": backup_name,
        "ts": datetime.now(timezone.utc).isoformat(),
    }

    # Snapshot of the destination's current state so install_deploy can
    # detect races between prepare and install (TOCTOU).
    current: dict = {"exists": st is not None, "external": external,
                     "sha256": None, "link_target": None}
    if st is not None:
        if stat.S_ISLNK(st.st_mode):
            current["link_target"] = os.readlink(dest)
        else:
            current["sha256"] = sha256_file(dest)

    return record, current


def install_deploy(
    rec: dict, src: Path, current: dict, backups: BackupStore
) -> None:
    """Install a prepared record. The journal intent must already be written.

    Re-checks the destination against the state prepare_deploy observed and
    refuses if it changed in between. Copies are staged in the destination
    directory (same filesystem) and atomically renamed into place, so the
    destination is never left half-written.
    """
    dest = Path(rec["dest"])
    src = Path(src)

    try:
        st = os.lstat(dest)
    except FileNotFoundError:
        st = None
    except OSError as e:
        raise DeployError(f"cannot inspect destination {dest}: {exception_reason(e)}")

    if (st is not None) != current["exists"]:
        raise DeployError(
            f"refused: {dest} appeared or disappeared during deploy; re-run deploy"
        )
    if st is not None:
        if current.get("external"):
            # Externally managed config content: re-secure if it changed
            # again between prepare and install, then proceed.
            if stat.S_ISREG(st.st_mode) and sha256_file(dest) != current.get("sha256"):
                backups.store_file(dest)
        elif stat.S_ISLNK(st.st_mode):
            if os.readlink(dest) != current.get("link_target"):
                raise DeployError(
                    f"refused: {dest} changed during deploy; re-run deploy"
                )
        elif stat.S_ISREG(st.st_mode):
            if sha256_file(dest) != current.get("sha256"):
                raise DeployError(
                    f"refused: {dest} changed during deploy; re-run deploy"
                )
        else:
            raise DeployError(
                f"refused: {dest} is not a regular file or symlink"
            )

    # Publish atomically: never remove the destination before its
    # replacement is staged and verified, so a mid-install failure leaves
    # whatever is currently at dest (the original or our previous deploy)
    # completely untouched.
    if rec["method"] == "symlink":
        tmp_link = _stage_symlink(dest.parent, rec["link_target"])
        if tmp_link is None:
            raise DeployError(f"could not stage the symlink for {dest}")
        try:
            os.replace(tmp_link, dest)
        except OSError as e:
            raise DeployError(f"could not publish the symlink at {dest}: {exception_reason(e)}")
        finally:
            try:
                tmp_link.unlink(missing_ok=True)  # no-op once replaced
            except OSError:
                pass
        return

    fd, tmp = tempfile.mkstemp(dir=str(dest.parent), prefix=".nexus-deploy-")
    try:
        h = hashlib.sha256()
        with os.fdopen(fd, "wb") as out, open(src, "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
            out.flush()
            os.fsync(out.fileno())
        if h.hexdigest() != rec["sha256"]:
            raise DeployError(
                f"source file {src} changed during deploy; refusing to "
                f"install an inconsistent copy"
            )
        try:
            os.chmod(tmp, stat.S_IMODE(src.stat().st_mode))
        except OSError:
            pass
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def deploy_tracked_copy(
    src: Path,
    dest: Path,
    root: Path,
    backups: BackupStore,
    journal: DeployJournal,
    ownership: dict[str, dict],
    kind: str = "mod",
) -> dict:
    """Deploy one file with backup, journal, and ownership tracking."""
    dest_str = str(Path(dest))
    prior = ownership.get(dest_str)
    record, current = prepare_deploy(
        src, dest, "copy", root, backups, prior=prior, kind=kind
    )
    journal.deploy_intent(record)
    install_deploy(record, src, current, backups)
    # Installed: record ownership first; a lost done line recovers by
    # fingerprint on the next run.
    ownership[dest_str] = record
    try:
        journal.deploy_done(dest_str)
    except OSError:
        pass
    return record


def deploy_tracked_content(
    dest: Path,
    data: bytes,
    root: Path,
    backups: BackupStore,
    journal: DeployJournal,
    ownership: dict[str, dict],
    kind: str,
) -> dict:
    """Write generated content to dest with backup and ownership tracking.

    Used for the game INI, whose content is merged from the existing file
    rather than copied from staging. The pristine original from the first
    tracked write is what undeploy restores.
    """
    dest = Path(dest)
    dest_str = str(dest)
    inherit = ownership.get(dest_str)

    validate_dest(dest, root, create_parents=True)
    try:
        st = os.lstat(dest)
    except FileNotFoundError:
        st = None
    except OSError as e:
        raise DeployError(f"cannot inspect destination {dest}: {exception_reason(e)}")
    if st is not None and not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
        raise DeployError(
            f"refused: {dest} is not a regular file or symlink; cannot write over it"
        )

    had_original = False
    orig_sha: str | None = None
    orig_target: str | None = None
    orig_mode: int | None = None
    backup_name: str | None = None
    if inherit is not None and inherit.get("had_original"):
        had_original = True
        orig_sha = inherit.get("orig_sha256")
        orig_target = inherit.get("orig_link_target")
        orig_mode = inherit.get("orig_mode")
        backup_name = inherit.get("backup")

    if st is not None:
        if inherit is not None:
            # Rewrite of a tracked config: original fields were inherited
            # above; secure the current content before overwriting.
            if stat.S_ISREG(st.st_mode):
                backups.store_file(dest)
        elif stat.S_ISLNK(st.st_mode):
            orig_target = os.readlink(dest)
            had_original = True
        else:
            backup_name, orig_mode = backups.store_file(dest)
            orig_sha = backup_name
            had_original = True

    record = {
        "src": "",
        "dest": dest_str,
        "method": "copy",
        "kind": kind,
        "sha256": hashlib.sha256(data).hexdigest(),
        "link_target": None,
        "had_original": had_original,
        "orig_sha256": orig_sha,
        "orig_link_target": orig_target,
        "orig_mode": orig_mode,
        "backup": backup_name,
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    journal.deploy_intent(record)
    fd, tmp = tempfile.mkstemp(dir=str(dest.parent), prefix=".nexus-deploy-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        # Atomic overwrite: never unlink dest first, so a write failure
        # leaves the current content untouched.
        os.replace(tmp, dest)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    # Installed: record ownership first so the file stays tracked even when
    # the completion line cannot be written.
    ownership[dest_str] = record
    try:
        journal.deploy_done(dest_str)
    except OSError:
        pass  # a missing done line recovers by fingerprint on the next run
    return record


def _cleanup_empty_parents(directory: Path, stop_root: Path) -> None:
    """Remove empty directories below stop_root after a successful removal.

    Never removes stop_root itself, anything above it, directories named
    Data/data (part of the game layout), symlinks, or non-empty directories.
    """
    stop = Path(os.path.normpath(stop_root))
    try:
        directory = Path(os.path.normpath(directory))
        while stop in directory.parents and directory.name.lower() != "data":
            if directory.is_symlink() or not directory.is_dir():
                break
            if any(directory.iterdir()):
                break
            directory.rmdir()
            directory = directory.parent
    except OSError:
        pass


def undeploy_record(
    rec: dict, roots: list[Path], backups: BackupStore
) -> tuple[str, str]:
    """Safely remove one owned deployment and restore its original.

    Returns (status, message) where status is:
      "removed"  - our file removed, no original existed
      "restored" - our file removed and the original restored byte-identical
      "gone"     - destination was already clear; stale record dropped
      "refused"  - destination changed externally or is untrusted; untouched
      "failed"   - removal/restore could not complete safely; nothing lost

    Refusals never delete anything: a file that no longer matches the
    recorded fingerprint may be user data.
    """
    dest_str = str(rec.get("dest", ""))
    dest = Path(dest_str)
    root = _pick_root(dest, roots)
    if root is None:
        return "refused", (
            f"refused: {dest} is not inside any trusted game/prefix directory "
            f"on record; not touching it"
        )
    try:
        if dest.parent.exists():
            validate_dest(dest, root, create_parents=False)
    except DeployError as e:
        return "refused", exception_reason(e)

    try:
        st = os.lstat(dest)
    except FileNotFoundError:
        st = None
    except OSError as e:
        return "failed", f"{dest}: cannot inspect destination: {exception_reason(e)}"

    kind = rec.get("kind", "mod")

    if is_legacy_record(rec):
        if st is None:
            return "gone", ""
        fp = fingerprint_state(dest, rec)[0]
        if fp == "deployed":
            try:
                os.unlink(dest)
            except OSError as e:
                return "failed", f"{dest}: could not remove deployed file: {exception_reason(e)}"
            _cleanup_empty_parents(dest.parent, root)
            return "removed", (
                f"{dest}: removed pre-0.2.1 deployment; any original file at "
                f"this path was not backed up by that version and cannot be "
                f"restored"
            )
        return "refused", (
            f"refused: {dest} does not match the pre-0.2.1 record (content "
            f"differs from the staging source or the source is gone); not "
            f"removing it"
        )

    if st is None:
        if rec.get("had_original"):
            ok, msg = _restore_original(dest, rec, backups)
            if ok:
                return "restored", (
                    f"{dest}: deployed file was already gone; restored the "
                    f"original"
                )
            return "failed", (
                f"{dest}: deployed file was already gone and restoring the "
                f"original failed: {msg}"
            )
        return "gone", ""

    fp = fingerprint_state(dest, rec)[0]
    note = ""
    if fp == "original":
        return "gone", f"{dest}: original already in place; cleared stale record"
    if fp == "unknown":
        if kind == "mod":
            return "refused", (
                f"refused: {dest} was changed outside nexus-dl after it was "
                f"deployed; not removing it (restore or delete it manually, "
                f"then re-run undeploy)"
            )
        # Shared config file edited by the game/user: secure the current
        # content, then restore the pristine original.
        if stat.S_ISREG(st.st_mode):
            backups.store_file(dest)
            note = " (externally modified content was backed up first)"
        elif not stat.S_ISLNK(st.st_mode):
            return "refused", f"refused: {dest} is not a regular file or symlink"

    # Verify the original can be restored BEFORE touching our file, then
    # restore it atomically OVER the deployed file: dest is never left empty
    # and a failed restore leaves the deployed file completely untouched.
    pre_verified = False
    if rec.get("had_original") and not rec.get("orig_link_target"):
        backup_name = rec.get("backup")
        orig_sha = rec.get("orig_sha256")
        if not backup_name or not orig_sha or not backups.verify(backup_name, orig_sha):
            return "failed", (
                f"{dest}: the backup of the original file is missing or "
                f"corrupt; refusing to remove the deployed file (restore the "
                f"backup in {backups.dir} or remove the file manually)"
            )
        pre_verified = True

    if rec.get("had_original"):
        ok, msg = _restore_original(dest, rec, backups, pre_verified=pre_verified)
        if not ok:
            return "failed", (
                f"{dest}: could not restore the original over the deployed "
                f"file: {msg}"
            )
        return "restored", (f"{dest}: restored the original file{note}" if note else "")

    try:
        os.unlink(dest)
    except OSError as e:
        return "failed", f"{dest}: could not remove deployed file: {exception_reason(e)}"

    _cleanup_empty_parents(dest.parent, root)
    return "removed", ""


def undeploy_records(
    ownership: dict[str, dict],
    roots: list[Path],
    backups: BackupStore,
    journal: DeployJournal | None = None,
) -> tuple[list[dict], list[str], list[str], int]:
    """Safely remove every owned deployment.

    Mutates `ownership` in place: cleared entries are removed, refused or
    failed entries are kept so they stay retryable. Returns
    (kept_records, problems, notes, cleared_count) where problems are the
    refusal/failure messages for kept entries and notes are informational
    messages about cleared entries. Backups of successfully restored
    originals are dropped only when no remaining record references them; on
    any failure all backups are retained.

    ``cleared_count`` counts mod files only. ``plugins.txt`` and the game
    INI are cleared like everything else, but a deploy never counted them
    as deployed files either, and counting them here is what made undeploy
    report a different number from the deploy it undoes.
    """
    kept: list[dict] = []
    problems: list[str] = []
    notes: list[str] = []
    cleared = 0

    for dest_str in list(ownership.keys()):
        rec = ownership[dest_str]
        if journal is not None:
            journal.undeploy_intent(dest_str)
        status, msg = undeploy_record(rec, roots, backups)
        if status in ("removed", "restored", "gone"):
            ownership.pop(dest_str, None)
            if rec.get("kind", "mod") == "mod":
                cleared += 1
            backup_name = rec.get("backup")
            if status == "restored" and backup_name and not any(
                r.get("backup") == backup_name for r in ownership.values()
            ):
                backups.drop(backup_name)
            if journal is not None:
                journal.undeploy_done(dest_str)
            if msg:
                notes.append(msg)
        else:
            kept.append(rec)
            problems.append(msg or f"{dest_str}: {status}")

    return kept, problems, notes, cleared


def _source_label(src: Path, source_root: Path | None) -> str:
    """A source path a reader can place: relative to the staging root."""
    if source_root is not None:
        try:
            return src.relative_to(source_root).as_posix()
        except ValueError:
            pass
    return str(src)


def deploy(
    plan: DeploymentPlan,
    game_dir: Path,
    method: str = "symlink",
    dry_run: bool = False,
    *,
    backups: BackupStore | None = None,
    journal: DeployJournal | None = None,
    ownership: dict[str, dict] | None = None,
    on_progress: "Callable[[int, int, str], None] | None" = None,
    expected_plugins: "list[str] | None" = None,
) -> DeployResult:
    """Execute a deployment plan.

    Non-dry-run deployments require a BackupStore, DeployJournal, and an
    ownership dict (dest -> record) so every mutation is backed up,
    journaled, and reversible. `ownership` is updated in place and always
    holds exactly one effective record per destination: when mods conflict,
    the last file in deterministic (sorted) plan order wins, the original is
    backed up once, and the conflict is reported.

    ``on_progress(done, total, detail)`` fires once per plan entry as the
    write loop advances. The loop is the long silent phase of a deploy
    (hundreds of files in copy mode), so without this the caller can only
    say "deploying N files" and then go quiet. ``total`` is
    ``plan.total_files`` and ``detail`` is the destination being written.

    ``expected_plugins`` are the plugin names the load order knows. On a
    case-sensitive filesystem a mod shipping ``Foo.esp`` where the load
    order says ``foo.esp`` is two different files. When the expectation
    is known the deployed name is fixed up to it (and the rename is
    reported); when it is not, a collision is warned and nothing is
    renamed. Never silently rename: a rename the game does not expect is
    its own bug.
    """
    if not dry_run and (backups is None or journal is None or ownership is None):
        raise ValueError(
            "deploy() requires backups, journal, and ownership for "
            "non-dry-run deployments"
        )

    # plan.warnings is the caller's to merge: it owns them, and this
    # function's own additions (case fixups and collisions) are the ones
    # that belong on the result. Seeding with plan.warnings as well is
    # what reported every plan warning twice.
    result = DeployResult()
    game_dir = Path(game_dir)
    data_dir = game_dir / "Data"

    # Case mismatches, surfaced here rather than in game. Linux
    # filesystems are case-sensitive and mods are authored on
    # case-insensitive ones; we shipped this bug class ourselves with
    # plugins.txt vs Plugins.txt. Never silently rename: a rename the
    # game does not expect is its own bug.
    # Two destinations whose names differ only in case: on ext4 only one
    # of them is real and nothing says which. Checked BEFORE the case
    # fixup, which would otherwise collapse the pair into one name and
    # leave the check with nothing to see. The message names what the
    # mods shipped, which is what the user has to reconcile.
    seen_lower: dict[str, Path] = {}
    for _src, dest_rel in list(plan.game_root_files) + list(plan.data_files):
        low = dest_rel.as_posix().lower()
        prior = seen_lower.get(low)
        if prior is not None and prior != dest_rel:
            result.warnings.append(
                f"{dest_rel}: case-collides with {prior}; on a "
                "case-sensitive filesystem only one of these is real"
            )
        else:
            seen_lower[low] = dest_rel

    if expected_plugins:
        by_lower = {p.lower(): p for p in expected_plugins}

        def _fix_case(dest_rel: Path) -> Path:
            want = by_lower.get(dest_rel.name.lower())
            if want and want != dest_rel.name:
                result.warnings.append(
                    f"{dest_rel}: renamed to {want} to match the load order "
                    f"(the mod shipped {dest_rel.name})"
                )
                return dest_rel.with_name(want)
            return dest_rel

        plan.game_root_files = [(s, _fix_case(d)) for s, d in plan.game_root_files]
        plan.data_files = [(s, _fix_case(d)) for s, d in plan.data_files]

    entries_total = len(plan.game_root_files) + len(plan.data_files)
    entries_done = 0

    def _advance(dest_rel: Path) -> None:
        nonlocal entries_done
        entries_done += 1
        if on_progress is not None:
            on_progress(entries_done, entries_total, dest_rel.as_posix())

    def _owner(src: Path) -> str:
        return plan.source_owners.get(str(src), "")

    def _conflict(dest_rel: Path, winner: Path, loser: Path) -> str:
        owner_new, owner_old = _owner(winner), _owner(loser)
        if owner_new and owner_old and owner_new != owner_old:
            head = f"{dest_rel}: {owner_new} overwrites {owner_old}"
        else:
            head = f"{dest_rel}: overwritten by {_source_label(winner, plan.source_root)}"
        return f"{head} ({_source_label(winner, plan.source_root)} over {_source_label(loser, plan.source_root)})"

    def _deploy_one(src: Path, dest: Path, dest_rel: Path) -> None:
        if dry_run:
            result.deployed.append(DeployedFile(str(src), str(dest), method))
            return
        # Non-dry-run deployment requires all three; see the docstring above.
        assert backups is not None and journal is not None and ownership is not None
        dest_str = str(dest)
        try:
            prior = ownership.get(dest_str)
            record, current = prepare_deploy(
                src, dest, method, game_dir, backups, prior=prior, kind="mod"
            )
            journal.deploy_intent(record)
            install_deploy(record, src, current, backups)
        except DeployError as e:
            result.errors.append(exception_reason(e))
            return
        except OSError as e:
            result.errors.append(f"{dest_rel}: {exception_reason(e)}")
            return
        # Installed: record ownership before anything else so the file stays
        # tracked even if the completion line cannot be written.
        ownership[dest_str] = record
        result.deployed.append(DeployedFile.from_record(record))
        try:
            journal.deploy_done(dest_str)
        except OSError:
            pass  # a missing done line recovers by fingerprint on the next run

    # Game root files (native mods, SFSE, root DLLs)
    seen_dests: dict[Path, Path] = {}
    for src, dest_rel in plan.game_root_files:
        dest = game_dir / dest_rel
        if dest in seen_dests:
            result.conflicts.append(_conflict(dest_rel, src, seen_dests[dest]))
        seen_dests[dest] = src
        _deploy_one(src, dest, dest_rel)
        _advance(dest_rel)

    # Data/ files (includes BG3 .pak symlinks)
    for src, dest_rel in plan.data_files:
        dest = data_dir / dest_rel
        if dest in seen_dests:
            result.conflicts.append(_conflict(dest_rel, src, seen_dests[dest]))
        seen_dests[dest] = src
        _deploy_one(src, dest, dest_rel)
        _advance(dest_rel)

    # One entry per destination: the write that won is the file that is
    # there. The overwrites themselves are already in `conflicts`.
    by_dest: dict[str, DeployedFile] = {}
    for deployed in result.deployed:
        by_dest[deployed.dest] = deployed
    result.deployed = list(by_dest.values())

    return result


def write_plugins_txt(
    src: Path,
    dest: Path,
    *,
    root: Path,
    backups: BackupStore,
    journal: DeployJournal,
    ownership: dict[str, dict],
) -> dict | None:
    """Copy plugins.txt to the game's AppData path with full tracking.

    The pre-existing plugins.txt (if any) is backed up once and restored on
    undeploy. Returns the ownership record, or None when there is nothing to
    copy.
    """
    src = Path(src)
    if not src.exists():
        return None
    return deploy_tracked_copy(
        src, Path(dest), root, backups, journal, ownership, kind="plugins"
    )


def verify_plugins_txt_enabled(
    dest: Path, expected: Iterable[str]
) -> list[str]:
    """Return expected plugin names that are not starred in Plugins.txt.

    Skyrim-style lists mark an active plugin with a leading ``*``. A
    plugin that is deployed and listed without the star will not load.
    """
    if not dest.is_file():
        return list(expected)
    active: set[str] = set()
    listed: set[str] = set()
    for line in dest.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("*"):
            active.add(s[1:].strip().lower())
        else:
            listed.add(s.lower())
    out = []
    for name in expected:
        n = (name or "").strip()
        if not n:
            continue
        if n.lower() not in active:
            out.append(n)
    return out


def lock_plugins_txt(dest: Path) -> bool:
    """Make Plugins.txt read-only so Skyrim AE cannot uncheck every plugin.

    1.6.1130+ is known to rewrite the list without ``*`` on launch (same
    bug Vortex/MO2 users hit). A read-only file is the community
    workaround. Returns True when the file is unwritable afterwards.
    """
    dest = Path(dest)
    if not dest.is_file():
        return False
    try:
        mode = dest.stat().st_mode
        os.chmod(dest, mode & ~0o222)
    except OSError:
        return not os.access(dest, os.W_OK)
    return not os.access(dest, os.W_OK)


def unlock_plugins_txt(dest: Path) -> bool:
    """Restore write permission so we can replace Plugins.txt."""
    dest = Path(dest)
    if not dest.is_file():
        return True
    try:
        mode = dest.stat().st_mode
        os.chmod(dest, mode | 0o200)
    except OSError:
        return os.access(dest, os.W_OK)
    return os.access(dest, os.W_OK)


def plugins_txt_is_locked(dest: Path) -> bool:
    dest = Path(dest)
    return dest.is_file() and not os.access(dest, os.W_OK)


# SKSE "Engine Fixes" on 1.6.1130+ can put the engine into a state that
# disables every plugin. Nexus staff documented the trigger: the
# achievements hook. Auto-fix the config when the mod is present.
_ENGINE_FIXES_REL = Path("Data") / "SKSE" / "Plugins" / "EngineFixes.toml"
_ENGINE_FIXES_KEYS = {
    "EnableAchievementsWithMods": "false",
    "SaveAddedSoundCategories": "false",
    "SaveScreenshots": "false",
}


def ensure_engine_fixes_mods_ok(game_dir: Path) -> tuple[bool, str | None]:
    """Force Engine Fixes settings that otherwise disable all plugins.

    Returns (changed, error). Missing file is not an error. A write that
    cannot be verified returns an error - never claim success.
    """
    path = Path(game_dir) / _ENGINE_FIXES_REL
    if not path.is_file():
        return False, None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return False, exception_reason(e)

    changed = False
    lines = text.splitlines()
    out: list[str] = []
    seen_in_patches: set[str] = set()
    in_patches = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_patches = stripped.lower() == "[patches]"
            out.append(line)
            continue
        if in_patches and "=" in stripped and not stripped.startswith("#"):
            key = stripped.split("=", 1)[0].strip()
            if key in _ENGINE_FIXES_KEYS:
                seen_in_patches.add(key)
                want = _ENGINE_FIXES_KEYS[key]
                val = stripped.split("=", 1)[1].split("#", 1)[0].strip().lower()
                if val != want:
                    out.append(f"{key} = {want}")
                    changed = True
                    continue
        out.append(line)
    missing = [k for k in _ENGINE_FIXES_KEYS if k not in seen_in_patches]
    if missing:
        # Find [Patches] or add it
        insert_at = len(out)
        for i, line in enumerate(out):
            if line.strip().lower() == "[patches]":
                insert_at = i + 1
                break
        else:
            out.append("")
            out.append("[Patches]")
            insert_at = len(out)
        for key in missing:
            out.insert(insert_at, f"{key} = {_ENGINE_FIXES_KEYS[key]}")
            insert_at += 1
            changed = True

    if not changed:
        return False, None
    data = ("\n".join(out) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".enginefixes.")
    try:
        os.write(fd, data)
        os.close(fd)
        os.replace(tmp, path)
    except OSError as e:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False, exception_reason(e)
    # verify
    try:
        check = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return False, exception_reason(e)
    for key, want in _ENGINE_FIXES_KEYS.items():
        if not any(
            line.strip().startswith(key) and want in line
            for line in check.splitlines()
        ):
            return False, f"could not verify {key}"
    return True, None


def build_game_ini_content(ini_path: Path, game_domain: str) -> str | None:
    """Build the merged game INI content, or None for unknown games.

    Preserves existing sections/keys and applies the mod-support settings.
    """
    settings = GAME_INI_SETTINGS.get(game_domain)
    if not settings:
        return None

    existing_lines = []
    ini_path = Path(ini_path)
    if ini_path.exists():
        existing_lines = ini_path.read_text().splitlines()

    existing_sections: dict[str, dict[str, str]] = {}
    current_section = ""
    for line in existing_lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current_section = stripped[1:-1]
            existing_sections.setdefault(current_section, {})
        elif "=" in stripped and current_section:
            key, _, value = stripped.partition("=")
            existing_sections[current_section][key.strip()] = value.strip()

    for section, keys in settings["sections"].items():
        existing_sections.setdefault(section, {})
        for key, value in keys.items():
            existing_sections[section][key] = value

    lines = []
    for section, keys in existing_sections.items():
        lines.append(f"[{section}]")
        for key, value in keys.items():
            lines.append(f"{key}={value}")
        lines.append("")

    return "\n".join(lines)


def write_game_ini(
    ini_path: Path,
    game_domain: str,
    *,
    root: Path,
    backups: BackupStore,
    journal: DeployJournal,
    ownership: dict[str, dict],
) -> dict | None:
    """Create or update the game's custom INI with full tracking.

    The user's original INI is backed up once, before the first tracked
    write, and restored byte-identical on undeploy. Later writes re-merge
    from the current content (the game itself edits these files), and the
    current content is secured before each overwrite.
    """
    content = build_game_ini_content(Path(ini_path), game_domain)
    if content is None:
        return None
    return deploy_tracked_content(
        Path(ini_path),
        content.encode("utf-8"),
        root,
        backups,
        journal,
        ownership,
        kind="ini",
    )


def get_plugins_txt_dest(prefix: Path, game_domain: str) -> Path | None:
    """Get the destination path for plugins.txt in the Proton prefix."""
    appdata_name = GAME_APPDATA_NAMES.get(game_domain)
    if not appdata_name:
        return None
    return (
        prefix
        / "drive_c"
        / "users"
        / "steamuser"
        / "AppData"
        / "Local"
        / appdata_name
        / "Plugins.txt"
    )


def get_game_ini_path(prefix: Path, game_domain: str) -> Path | None:
    """Get the destination path for the game's custom INI in the Proton prefix."""
    doc_name = GAME_DOC_NAMES.get(game_domain)
    if not doc_name:
        return None
    ini_settings = GAME_INI_SETTINGS.get(game_domain)
    if not ini_settings:
        return None
    return (
        prefix
        / "drive_c"
        / "users"
        / "steamuser"
        / "Documents"
        / "My Games"
        / doc_name
        / ini_settings["filename"]
    )
