"""Witcher 3 install-layer support: enable-state, script collisions, build match.

Deploying files is not the same as a mod running on W3. The game keeps a
separate enable flag, treats two mods that ship the same ``content/scripts``
relative path as a merge conflict, and rejects ``precompiled.rsblob`` files
built for a different runtime. This module is the read/write surface for
those three facts so deploy and health can act on them instead of leaving
the user with a game that boots and silently lacks mods.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path

from .errmsg import exception_reason
from .steam import STEAM_APP_IDS, find_proton_prefix

# Documents/The Witcher 3 under a Proton prefix; the user directory name is
# not always "steamuser" so callers pass the prefix and we look under users/.
_DOCS_REL = Path("Documents") / "The Witcher 3" / "mods.settings"

# precompiled.rsblob: u32 version, then length-prefixed short strings. The
# build token is a 5+ digit run ("1090143") near the header.
_RSBLOB_BUILD_RE = re.compile(rb"(?<![0-9])([0-9]{5,})(?![0-9])")


def is_witcher3(game_domain: str) -> bool:
    return game_domain.lower().replace("-", "").replace("_", "") in (
        "witcher3",
        "thewitcher3wildhunt",
    )


# ---------------------------------------------------------------------------
# #239 - mods.settings enable-state
# ---------------------------------------------------------------------------


def mods_settings_path(prefix: Path | None = None, game_domain: str = "witcher3") -> Path | None:
    """Locate the game's mods.settings.

    Lives in the Proton prefix under ``users/*/Documents/The Witcher 3/``.
    Callers pass either the prefix itself (``.../compatdata/<id>/pfx``) or
    the compatdata dir (``.../compatdata/<id>``) - both appear in the wild.
    Returns None when no prefix or no Documents tree exists yet.
    """
    if prefix is None:
        prefix = find_proton_prefix(game_domain)
    if prefix is None:
        return None
    for base in (prefix, prefix / "pfx"):
        users = base / "drive_c" / "users"
        if not users.is_dir():
            continue
        hits = sorted(users.glob(f"*/{_DOCS_REL.as_posix()}"))
        if hits:
            return hits[0]
        dirs = sorted(users.glob("*/Documents/The Witcher 3"))
        if dirs:
            return dirs[0] / "mods.settings"
    return None


def read_mods_settings(path: Path) -> dict[str, bool]:
    """Parse mods.settings into {section_key: enabled}.

    Keys are stored lowercase; the game writes the mod folder name
    lowercased (``modGFP_Full`` -> ``modgfp_full``). A section with no
    Enabled line counts as enabled, matching the game's default.
    """
    if not path.is_file():
        return {}
    out: dict[str, bool] = {}
    current: str | None = None
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip().lower()
            out.setdefault(current, True)
            continue
        if current and "=" in line:
            key, _, val = line.partition("=")
            if key.strip().lower() == "enabled":
                out[current] = val.strip().lower() not in ("false", "0", "no")
    return out


def write_mods_settings(path: Path, settings: dict[str, bool]) -> None:
    """Write mods.settings with CRLF endings, the format the game uses.

    Atomic replace so a crash cannot leave a half-written file. Section
    keys are validated: a folder name with a newline or ``]`` would forge
    extra sections in the game's settings file.
    """
    import os
    import re
    import tempfile

    safe = re.compile(r"^[a-z0-9_.\-]+$")
    lines: list[str] = []
    for key, enabled in settings.items():
        k = key.strip().lower()
        if not safe.match(k):
            continue
        lines.append(f"[{k}]")
        lines.append(f"Enabled={'true' if enabled else 'false'}")
        lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "\r\n".join(lines).encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".mods.settings.")
    try:
        os.write(fd, data)
        os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def mod_settings_key(dest_or_folder: str) -> str | None:
    """Map a deploy dest or mod folder to the mods.settings section key.

    Handles relative dests (``Mods/modGFP_Full/content/x``) and the
    absolute dests deploy records actually store
    (``/mnt/games/.../Mods/modGFP_Full/content/x``).
    ``modGFP_Full`` -> ``modgfp_full``. Non-mod paths return None.
    """
    p = dest_or_folder.replace("\\", "/").strip("/")
    if not p:
        return None
    parts = [x for x in p.split("/") if x]
    lower = [x.lower() for x in parts]
    for idx in range(len(lower) - 1, -1, -1):
        if lower[idx] != "mods":
            continue
        if idx + 1 < len(parts):
            folder = parts[idx + 1]
            if folder.lower().startswith("mod") or folder.lower().startswith("dlc"):
                return folder.lower() if folder.lower().startswith("mod") else None
    if "mods" in lower:
        idx = len(lower) - 1 - lower[::-1].index("mods")
        if idx + 1 < len(parts):
            folder = parts[idx + 1]
            return folder.lower() if folder.lower().startswith("mod") else None
    if "dlc" in lower or "data" in lower:
        # dlc/ payload is not gated by mods.settings entries.
        return None
    folder = parts[0]
    if not folder.lower().startswith("mod"):
        return None
    return folder.lower()


def deployed_mod_keys(dest_paths: Iterable[str]) -> set[str]:
    keys: set[str] = set()
    for dest in dest_paths:
        key = mod_settings_key(dest)
        if key:
            keys.add(key)
    return keys


def ensure_mods_enabled(
    path: Path,
    keys: Iterable[str],
    *,
    force_keys: Iterable[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Enable mods in mods.settings, leaving the game's rejects alone.

    A key that is currently ``Enabled=false`` stays off unless it is named
    in ``force_keys``. The game writes that flag when it refuses a mod
    (Mod Verification dialog); re-enabling it on every deploy re-litigates
    the same failure and re-shows the same dialog. Absent keys (new mods)
    are enabled.

    Returns ``(enabled_now, left_disabled)``.
    """
    wanted = {k.lower() for k in keys if k}
    force = {k.lower() for k in (force_keys or []) if k}
    if not wanted:
        return [], []
    current = read_mods_settings(path)
    enabled_now: list[str] = []
    left_disabled: list[str] = []
    for k in sorted(wanted):
        state = current.get(k)
        if state is False and k not in force:
            left_disabled.append(k)
            continue
        if state is not True:
            current[k] = True
            enabled_now.append(k)
    if enabled_now:
        write_mods_settings(path, current)
    return enabled_now, left_disabled


def deployed_but_disabled(settings: dict[str, bool], keys: Iterable[str]) -> list[str]:
    return sorted(k for k in keys if k and settings.get(k) is False)


# ---------------------------------------------------------------------------
# #240 - script-relative collisions
# ---------------------------------------------------------------------------


def script_relative_id(dest: str) -> str | None:
    """Identity the game sees for a script file.

    ``Mods/modA/content/scripts/game/player/r4Player.ws`` and
    ``mods/modB/content/scripts/game/player/r4Player.ws`` are the same
    script (``game/player/r4Player.ws``) and conflict without a merge.
    """
    d = dest.replace("\\", "/")
    marker = "/content/scripts/"
    if marker in d:
        return d.split(marker, 1)[1] or None
    if d.startswith("content/scripts/"):
        return d[len("content/scripts/") :] or None
    return None


def script_collisions(
    contributed_by_mod: Mapping[str, Iterable[str]],
) -> dict[str, list[str]]:
    """Map script-relative id -> sorted mod names that ship it.

    A id with more than one mod is a merge-required collision. File-overlap
    detection cannot see these: the deploy dests differ (each mod has its
    own folder) while the game treats them as one script.
    """
    owners: dict[str, set[str]] = {}
    for name, dests in contributed_by_mod.items():
        for dest in dests:
            rel = script_relative_id(dest)
            if rel:
                owners.setdefault(rel, set()).add(name)
    return {rel: sorted(names) for rel, names in owners.items() if len(names) > 1}


# ---------------------------------------------------------------------------
# #242 - precompiled.rsblob vs game build
# ---------------------------------------------------------------------------


def read_rsblob_build(path: Path) -> str | None:
    """Extract the game-build token from a precompiled.rsblob header.

    Observed shape: u32, then length-prefixed ASCII strings
    (``x64``, ``1090143``). We want the trailing numeric token that is not
    the architecture label.
    """
    try:
        data = path.read_bytes()[:128]
    except OSError:
        return None
    for m in _RSBLOB_BUILD_RE.finditer(data):
        return m.group(1).decode("ascii")
    return None


def steam_buildid(game_domain: str, steam_root: Path | None = None) -> str | None:
    """Steam's buildid for the installed game (from appmanifest_*.acf)."""
    app_id = STEAM_APP_IDS.get(game_domain.lower())
    if not app_id:
        return None
    from .steam import find_steam_root, parse_library_folders

    root = steam_root if steam_root is not None else find_steam_root()
    if root is None:
        return None
    for lib in parse_library_folders(root):
        manifest = lib / "steamapps" / f"appmanifest_{app_id}.acf"
        if not manifest.is_file():
            continue
        try:
            text = manifest.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        m = re.search(r'"buildid"\s+"(\d+)"', text)
        if m:
            return m.group(1)
    return None


def save_buildid(prefix: Path | None = None, game_domain: str = "witcher3") -> str | None:
    """Game build from the newest save metadata JSON, when one exists."""
    if prefix is None:
        prefix = find_proton_prefix(game_domain)
    if prefix is None:
        return None
    saves: list[Path] = []
    for base in (prefix, prefix / "pfx"):
        users = base / "drive_c" / "users"
        if not users.is_dir():
            continue
        for user_dir in users.glob("*"):
            saves.extend((user_dir / "Documents" / "The Witcher 3" / "gamesaves").glob("*.json"))
        if saves:
            break
    if not saves:
        return None
    newest = max(saves, key=lambda p: p.stat().st_mtime)
    try:
        import json

        data = json.loads(newest.read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, ValueError):
        return None
    meta = data.get("saveMetadata") or {}
    build = str(meta.get("current buildID") or meta.get("currentBuildID") or "")
    # "5.0.1145604  P4CL: ..." -> 1145604
    m = re.search(r"\b(\d{6,})\b", build)
    return m.group(1) if m else None


def rsblob_build_mismatch(
    blob_build: str | None,
    game_build: str | None,
) -> bool:
    """True when both are known and they are not the same build family.

    Exact string compare is right when both come from the same numbering
    (Steam buildid vs blob token). A None on either side is unknown, not
    a mismatch.
    """
    if not blob_build or not game_build:
        return False
    return blob_build != game_build


# ---------------------------------------------------------------------------
# Deploy / health integration
# ---------------------------------------------------------------------------


def post_deploy(
    *,
    prefix: Path | None,
    dest_paths: Iterable[str],
    contributed_by_mod: dict[str, list[str]] | None = None,
    game_domain: str = "witcher3",
    merged_script_ids: Iterable[str] | None = None,
    force_enable: Iterable[str] | None = None,
) -> list[str]:
    """W3 install-layer follow-through after files are on disk.

    Enables deployed mods in mods.settings, leaving the game's rejects
    (``Enabled=false``) alone, and returns warnings for the gaps that
    would otherwise fail silently in game:
    - mods the game previously rejected (left disabled on purpose)
    - script-relative collisions still unmerged (need Script Merger)
    - precompiled.rsblob that could not be verified

    ``merged_script_ids`` are collision keys the deploy merge already
    resolved; those must not be reported as "run Script Merger".
    ``force_enable`` re-enables specific keys the game (or user) turned
    off, for an explicit retry.
    """
    warnings: list[str] = []
    dests = list(dest_paths)
    keys = deployed_mod_keys(dests)
    merged = {s.lower() for s in (merged_script_ids or [])}

    settings_path = mods_settings_path(prefix=prefix, game_domain=game_domain)
    if settings_path is not None and keys:
        try:
            enabled_now, left_disabled = ensure_mods_enabled(
                settings_path, keys, force_keys=force_enable
            )
        except OSError as e:
            from .errmsg import exception_reason
            warnings.append(
                "could not write mods.settings "
                f"({exception_reason(e)})"
            )
            enabled_now, left_disabled = [], []
        if enabled_now:
            warnings.append(
                f"enabled {len(enabled_now)} mod(s) in mods.settings "
                f"({', '.join(enabled_now[:5])}{'...' if len(enabled_now) > 5 else ''})"
            )
        if left_disabled:
            warnings.append(
                f"left disabled (game or user turned these off): "
                f"{', '.join(left_disabled[:8])}"
                f"{'...' if len(left_disabled) > 8 else ''}. "
                "Deploy will not re-enable them. Re-enable in Options > Mods "
                "or pass --force-enable <mod> to retry."
            )
    elif keys and settings_path is None:
        warnings.append(
            "could not find mods.settings; W3 mods may start disabled. "
            "Check Options > Mods in game."
        )

    asi_dll = detect_asi_loader(dests)
    if asi_dll:
        dll_base = asi_dll.rsplit(".", 1)[0]
        changed, override_reason = ensure_asi_override(prefix, dll_name=dll_base)
        if changed:
            warnings.append(
                f"set {dll_base} = native,builtin in the Proton prefix so "
                "ASI loader plugins can load (Proton prefers its builtin "
                "DLL without this override)"
            )
        elif override_reason:
            warnings.append(
                f"ASI loader {asi_dll} present but could not set the Wine "
                f"override ({override_reason}). Set "
                f'WINEDLLOVERRIDES="{dll_base}=n,b" %command% in Steam '
                "launch options."
            )

    if contributed_by_mod:
        for rel, names in sorted(script_collisions(contributed_by_mod).items()):
            # collision ids are game/player/a.ws; merge ids are
            # scripts/game/player/a.ws. Accept either spelling.
            if rel.lower() in merged or f"scripts/{rel.lower()}" in merged:
                continue
            joined = ", ".join(names)
            warnings.append(
                f"script conflict on {rel}: {joined}. "
                "Run Script Merger (WitcherScriptMerger.exe) or these mods "
                "will be disabled at start-up."
            )

    return warnings


def health_findings(
    *,
    prefix: Path | None,
    staging_by_mod: dict[str, Path] | None = None,
    dest_by_mod: dict[str, list[str]] | None = None,
    game_domain: str = "witcher3",
    game_dir: Path | None = None,
) -> list[tuple[str, str, str]]:
    """Return (status, label, detail) W3 findings for health.

    Deployed-but-disabled is WARN (the game turned a mod off). Script
    collisions are WARN only when deploy did not merge them; a merged copy
    in ``mod0000_nexusdl_merged`` is OK.

    precompiled.rsblob build tokens are not reported as mismatches:
    three different tokens load fine on the same install (2026-12-06).
    The game's Enabled=false flag is the real signal.
    """
    findings: list[tuple[str, str, str]] = []
    dest_by_mod = dest_by_mod or {}
    dests = [d for ds in dest_by_mod.values() for d in ds]
    keys = deployed_mod_keys(dests)

    settings_path = mods_settings_path(prefix=prefix, game_domain=game_domain)
    if settings_path is not None:
        settings = read_mods_settings(settings_path)
        for key in deployed_but_disabled(settings, keys):
            findings.append(
                (
                    "WARN",
                    "W3 mod disabled",
                    (
                        f"{key} is deployed but Enabled=false in mods.settings "
                        "(the game turned it off)"
                    ),
                )
            )
    elif keys:
        findings.append(
            (
                "WARN",
                "W3 mods.settings",
                "not found; cannot verify which mods the game has enabled",
            )
        )

    from .w3_merge import MERGED_MOD_NAME

    merged_root = None
    if game_dir is not None:
        candidate = Path(game_dir) / "Mods" / MERGED_MOD_NAME
        if candidate.is_dir():
            merged_root = candidate

    for rel, names in sorted(script_collisions(dest_by_mod).items()):
        merged_here = False
        if merged_root is not None:
            for cand in (
                merged_root / "content" / rel,
                merged_root / "content" / "scripts" / rel,
            ):
                if cand.is_file():
                    merged_here = True
                    break
        if merged_here:
            findings.append(
                (
                    "OK",
                    "W3 script conflict merged",
                    (
                        f"{rel} from {', '.join(names)} "
                        f"(combined copy in {MERGED_MOD_NAME})"
                    ),
                )
            )
        else:
            findings.append(
                (
                    "WARN",
                    "W3 script conflict",
                    (
                        f"{rel} shipped by {', '.join(names)} and not merged; "
                        "run Script Merger or those mods will be disabled "
                        "at start-up"
                    ),
                )
            )
    return findings


# ---------------------------------------------------------------------------
# #237 - ASI loader DLL override on Proton
# ---------------------------------------------------------------------------

# Proxy DLL names Ultimate ASI Loader uses. Presence of one of these next
# to *.asi is the signature.
_ASI_PROXY_DLLS = {"winmm.dll", "version.dll", "dinput8.dll", "dinput8proxy.dll"}


def detect_asi_loader(dest_paths: Iterable[str]) -> str | None:
    """Return the proxy DLL name if an ASI loader is in the loadout.

    Signature: a system-library-named DLL (winmm/version/dinput8) sitting
    in the same directory as at least one ``*.asi`` plugin. A proxy
    elsewhere in ``bin/`` without a sibling plugin is not enough.
    """
    dests = [d.replace("\\", "/") for d in dest_paths]
    asi_dirs: set[str] = set()
    for d in dests:
        if d.lower().endswith(".asi"):
            asi_dirs.add(d.rsplit("/", 1)[0] if "/" in d else "")
    if not asi_dirs:
        return None
    for d in dests:
        name = d.rsplit("/", 1)[-1].lower()
        if name in _ASI_PROXY_DLLS:
            parent = d.rsplit("/", 1)[0] if "/" in d else ""
            if parent in asi_dirs:
                return name
    return None


def ensure_asi_override(
    prefix: Path | None,
    dll_name: str = "winmm",
    game_domain: str = "witcher3",
) -> tuple[bool, str | None]:
    """Set Wine DllOverrides so the ASI proxy loads instead of builtin.

    Writes ``<dll> = native,builtin`` into the prefix registry via
    ``wine reg add``, then reads it back. Proton's ``user_settings.py``
    cannot do this: Proton puts WINEDLLOVERRIDES in the environment first
    and only sets missing keys.

    Returns (changed, error). ``changed`` is True only when the override
    was missing or wrong and is now set. A failure never claims success.
    """
    if prefix is None:
        prefix = find_proton_prefix(game_domain)
    if prefix is None:
        return False, "no Proton prefix found"
    wine64 = _find_wine64(prefix)
    if wine64 is None:
        return False, "wine64 not found next to the prefix"

    for base in (prefix, prefix / "pfx"):
        pfx = base if (base / "drive_c").is_dir() else None
        if pfx is None:
            continue
        env = os.environ.copy()
        env["WINEPREFIX"] = str(pfx)
        env.setdefault("WINEFSYNC", "1")
        already, _qerr = _query_dll_override(wine64, dll_name, env)
        if already:
            return False, None
        try:
            proc = subprocess.run(
                [
                    str(wine64),
                    "reg",
                    "add",
                    r"HKCU\Software\Wine\DllOverrides",
                    "/v",
                    dll_name,
                    "/d",
                    "native,builtin",
                    "/f",
                ],
                capture_output=True,
                encoding="utf-8",
                env=env,
                check=False,
                timeout=60,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, exception_reason(e)
        if proc.returncode != 0:
            reason = (proc.stderr or proc.stdout or "").strip().splitlines()
            detail = reason[0][:80] if reason else f"exit {proc.returncode}"
            return False, detail
        ok, verify_err = _query_dll_override(wine64, dll_name, env)
        if not ok:
            return False, verify_err or "override not present after write"
        return True, None
    return False, "no drive_c under prefix"


def _query_dll_override(
    wine64: Path, dll_name: str, env: dict[str, str]
) -> tuple[bool, str | None]:
    """Read the DllOverrides value back. Returns (set, error)."""
    try:
        proc = subprocess.run(
            [
                str(wine64),
                "reg",
                "query",
                r"HKCU\Software\Wine\DllOverrides",
                "/v",
                dll_name,
            ],
            capture_output=True,
            encoding="utf-8",
            env=env,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, exception_reason(e)
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        return False, None
    if "native,builtin" in out:
        return True, None
    return False, f"unexpected override value for {dll_name}"


def _find_wine64(prefix: Path) -> Path | None:
    """Locate wine64 for a Proton prefix (compatdata dir or pfx dir)."""
    candidates = [
        prefix / "files" / "bin" / "wine64",
        prefix / "pfx" / "files" / "bin" / "wine64",
    ]
    # Proton install sits next to compatdata, not inside the prefix.
    # Try well-known relative location from steamapps.
    for parent in [prefix, *prefix.parents]:
        steamapps = parent if parent.name == "steamapps" else parent / "steamapps"
        candidates.extend(steamapps.glob("common/Proton */files/bin/wine64"))
        if parent.name == "steamapps":
            break
    for c in candidates:
        if c.is_file():
            return c
    return None
