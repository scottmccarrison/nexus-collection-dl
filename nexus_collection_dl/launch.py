"""Launch configurations: how to start a game for a profile.

A profile carries one or more launch configs (steam, skse, custom).
`launch` resolves which config to use and starts the game detached.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from .profiles import get_profile, resolve_profile

# Known Steam app IDs for game domains without a user-supplied one.
STEAM_APP_IDS: dict[str, int] = {
    "skyrimspecialedition": 489830,
    "skyrim": 72850,
    "fallout4": 377160,
    "falloutnewvegas": 22380,
    "oblivion": 22330,
    "morrowind": 22320,
    "starfield": 1716740,
    "witcher3": 292030,
}

# Script-extender loader names to auto-detect per game domain.
_SE_LOADERS: dict[str, tuple[str, ...]] = {
    "skyrimspecialedition": ("skse64_loader.exe", "skse_loader.exe"),
    "skyrim": ("skse_loader.exe",),
    "fallout4": ("f4se_loader.exe",),
    "starfield": ("sfse_loader.exe",),
}


class LaunchError(Exception):
    """Raised when a launch config cannot be resolved or started."""


def add_launch_config(
    profile: int | str, name: str, kind: str, loader: str = "", command: str = ""
) -> int:
    """Add a launch config to a profile. Returns its local ID (1-based)."""
    pid = str(resolve_profile(profile))
    from .profiles import _load_profiles, _save_profiles

    profiles, next_id = _load_profiles()
    p = profiles[pid]
    configs = p.setdefault("launch_configs", [])
    for lc in configs:
        if lc.get("name") == name:
            raise LaunchError(f"A launch config named {name!r} already exists.")
    if kind not in ("steam", "skse", "custom"):
        raise LaunchError(f"Unknown launch kind {kind!r}. Expected steam, skse, or custom.")
    local_id = len(configs) + 1
    entry: dict[str, Any] = {"id": local_id, "name": name, "kind": kind}
    if kind == "skse":
        entry["loader"] = loader
    elif kind == "custom":
        entry["command"] = command
    elif kind == "steam" and loader:
        # VALUE is the Steam app id for steam configs (launch_add passes
        # it through the loader slot).
        entry["app_id"] = loader
    configs.append(entry)
    _save_profiles(profiles, next_id)
    return local_id


def remove_launch_config(profile: int | str, config: int | str) -> str:
    """Remove a launch config. Returns 'removed' or 'not_present'."""
    pid = str(resolve_profile(profile))
    from .profiles import _load_profiles, _save_profiles

    profiles, next_id = _load_profiles()
    p = profiles[pid]
    configs = p.get("launch_configs", [])
    name, idx = _find_config(configs, config)
    if idx is None:
        return "not_present"
    configs.pop(idx)
    # Re-index IDs
    for i, lc in enumerate(configs):
        lc["id"] = i + 1
    # Clear default if it pointed at the removed config
    if p.get("default_launch") == name or (
        isinstance(p.get("default_launch"), int)
        and p["default_launch"] > len(configs)
    ):
        p["default_launch"] = None
    _save_profiles(profiles, next_id)
    return "removed"


def set_default_launch(profile: int | str, config: int | str | None) -> None:
    """Set the default launch config for a profile. None clears it."""
    pid = str(resolve_profile(profile))
    from .profiles import _load_profiles, _save_profiles

    profiles, next_id = _load_profiles()
    p = profiles[pid]
    if config is None:
        p["default_launch"] = None
    else:
        name, _ = _find_config(p.get("launch_configs", []), config)
        if name is None:
            raise LaunchError(f"No launch config matched {config!r}.")
        p["default_launch"] = name
    _save_profiles(profiles, next_id)


def resolve_launch_config(profile: int | str, ref: int | str | None = None) -> dict:
    """Find the launch config to use. ref > profile default > sole config."""
    p = get_profile(profile)
    configs = p.get("launch_configs", [])
    if not configs:
        raise LaunchError(
            "No launch configs. Add one with 'profiles launch-add' first."
        )
    if ref is not None:
        _name, idx = _find_config(configs, ref)
        if idx is not None:
            return configs[idx]
        raise LaunchError(f"No launch config matched {ref!r}.")
    default = p.get("default_launch")
    if default:
        __name, idx = _find_config(configs, default)
        if idx is not None:
            return configs[idx]
    if len(configs) == 1:
        return configs[0]
    raise LaunchError(
        "Multiple launch configs and no default set. "
        "Use 'profiles launch-default' or pass a config name."
    )


def launch(profile: int | str, config: int | str | None = None) -> dict:
    """Start the game. Returns {"pid", "config", "command"}."""
    p = get_profile(profile)
    lc = resolve_launch_config(profile, config)
    game_dir = p.get("game_dir", "")
    kind = lc.get("kind", "")

    if kind == "steam":
        app_id = lc.get("app_id") or STEAM_APP_IDS.get(p.get("game", ""))
        if not app_id:
            raise LaunchError(
                f"No Steam app ID known for game {p.get('game')!r}. "
                "Add one with 'profiles launch-add' and an app-id."
            )
        cmd = ["steam", "-applaunch", str(app_id)]
    elif kind == "skse":
        loader = lc.get("loader") or _detect_loader(p.get("game", ""), game_dir)
        if not loader:
            raise LaunchError(
                "No script-extender loader found in the game directory. "
                "Specify one with 'profiles launch-add'."
            )
        loader_path = Path(loader)
        if not loader_path.is_absolute() and game_dir:
            loader_path = Path(game_dir) / loader
        if sys.platform.startswith("linux"):
            # Run through Proton on Linux
            app_id = _steam_app_id_for(p.get("game", ""))
            cmd = ["steam", "steamrungameid", str(app_id)] if app_id else [str(loader_path)]
        else:
            cmd = [str(loader_path)]
    elif kind == "custom":
        command = lc.get("command", "")
        if not command:
            raise LaunchError("Custom launch config has no command.")
        cmd = shlex.split(command)
    else:
        raise LaunchError(f"Unknown launch kind {kind!r}.")

    warnings = _plugin_enable_warnings(p)
    proc = subprocess.Popen(cmd, start_new_session=True)
    return {
        "pid": proc.pid,
        "config": lc.get("name", ""),
        "command": cmd,
        "warnings": warnings,
    }


def _plugin_enable_warnings(profile: dict) -> list[str]:
    """Warn when deployed Bethesda plugins are inactive in the game list.

    Files on disk are not the same as enabled. Skyrim marks active
    plugins with a leading ``*``; without it the mod will not load and
    the house/item/quest looks vanilla.
    """
    game = (profile.get("game") or "").lower()
    if game not in (
        "skyrimspecialedition", "skyrim", "skyrimse",
        "fallout4", "falloutnewvegas", "oblivion",
    ):
        return []
    try:
        from .config import UserConfig
        from .deploy import get_plugins_txt_dest
        from .service import scan_collections
        from .steam import find_proton_prefix

        cfg = UserConfig.load()
        root = Path(cfg.collections_root)
        prefix = find_proton_prefix(game)
        dest = get_plugins_txt_dest(prefix, game) if prefix else None
        if dest is None or not dest.is_file():
            return []
        active: set[str] = set()
        inactive: set[str] = set()
        for line in dest.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            name = s.removeprefix("*")
            if s.startswith("*"):
                active.add(name.lower())
            elif name.lower().endswith((".esp", ".esm", ".esl")):
                inactive.add(name.lower())
        scan = scan_collections(root)
        warnings: list[str] = []
        for coll in scan.collections:
            if (coll.game_domain or "").lower().replace("-", "") != game.replace("-", ""):
                continue
            state_path = coll.path / ".nexus-state.json"
            if not state_path.is_file():
                continue
            data: dict = {}
            try:
                import json

                data = json.loads(state_path.read_text())
            except Exception:
                data = {}
            for rec in data.get("deployed_files") or []:
                name = Path(str(rec.get("dest") or "")).name
                if not name.lower().endswith((".esp", ".esm", ".esl")):
                    continue
                if name.lower() in inactive:
                    warnings.append(
                        f"{name} is deployed but inactive in Plugins.txt; "
                        "it will not load. Run "
                        f"'nexus-dl profiles use {profile.get('name', '')}' "
                        "to rewrite and lock the plugin list."
                    )
        # writable Plugins.txt on Skyrim is the 1.6.1130+ strip vector
        if game.replace("-", "").replace("_", "") in (
            "skyrimspecialedition", "skyrim", "skyrimse",
        ) and dest.is_file() and os.access(dest, os.W_OK):
            warnings.append(
                "Plugins.txt is writable; Skyrim 1.6.1130+ can uncheck every "
                "plugin on launch. Redeploy to lock it read-only."
            )
        return warnings
    except Exception:
        return []


def _find_config(configs: list[dict], ref: int | str) -> tuple[str | None, int | None]:
    """Find a config by ID or name. Returns (name, index) or (None, None)."""
    if isinstance(ref, int) or str(ref).isdigit():
        rid = int(ref)
        for i, lc in enumerate(configs):
            if lc.get("id") == rid:
                return lc.get("name"), i
    else:
        for i, lc in enumerate(configs):
            if lc.get("name") == ref:
                return lc.get("name"), i
    return None, None


def _detect_loader(game_domain: str, game_dir: str) -> str:
    """Find a script-extender loader in the game directory."""
    names = _SE_LOADERS.get(game_domain, ())
    if isinstance(names, str):
        names = (names,)
    if not game_dir:
        return ""
    gdir = Path(game_dir)
    for name in names:
        if (gdir / name).is_file():
            return name
    return ""


def _steam_app_id_for(game_domain: str) -> int:
    """Get the Steam app ID for a game domain."""
    return STEAM_APP_IDS.get(game_domain, 0)
