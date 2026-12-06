"""Manual groups: standalone mods outside collections, grouped for deploy.

A manual group is a named set of mods stored in its own state directory
under the collections root. It uses the same `.nexus-state.json` format
as a collection, so `ModManagerService.deploy` / `undeploy` work
unchanged. The group registry lives in the user config so groups can be
referenced by name from profiles.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import UserConfig


class GroupError(Exception):
    """Raised for manual-group operations that cannot proceed."""


def _load_groups() -> tuple[dict[str, Any], int]:
    """Load groups dict and next_id counter from config."""
    cfg = UserConfig.load()
    raw = cfg.defaults.get("manual_groups") or {}
    groups = dict(raw) if isinstance(raw, dict) else {}
    next_id = int(cfg.defaults.get("next_manual_group_id") or 1)
    return groups, next_id


def _save_groups(groups: dict[str, Any], next_id: int) -> None:
    cfg = UserConfig.load()
    cfg.defaults["manual_groups"] = groups
    cfg.defaults["next_manual_group_id"] = next_id
    cfg.save()


def resolve_group(value: int | str) -> str:
    """Resolve a group ID or name to its registry key (name)."""
    groups, _ = _load_groups()
    if isinstance(value, int) or str(value).isdigit():
        gid = str(int(value))
        for name, g in groups.items():
            if str(g.get("id")) == gid:
                return name
        raise GroupError(f"No group with id {gid}.")
    if value in groups:
        return value
    for name in groups:
        if name == value:
            return name
    raise GroupError(f"No group matched {value!r}.")


def find_group_by_name(name: str) -> dict | None:
    """Return the group entry with this name, or None."""
    groups, _ = _load_groups()
    return groups.get(name)


def list_groups() -> list[dict[str, Any]]:
    """All manual groups, sorted by ID."""
    groups, _ = _load_groups()
    out = []
    for name in groups:
        g = dict(groups[name])
        g["name"] = name
        out.append(g)
    out.sort(key=lambda g: g.get("id", 0))
    return out


def create_group(name: str, game: str, collections_root: Path | None = None) -> int:
    """Create an empty manual group with a state file. Returns its ID."""
    groups, next_id = _load_groups()
    if name in groups:
        raise GroupError(f"A group named {name!r} already exists.")
    cfg = UserConfig.load()
    root = Path(collections_root or cfg.collections_root or ".")
    gdir = root / name
    if gdir.exists():
        raise GroupError(
            f"{gdir} already exists and is not a manual group. "
            "Choose a different name."
        )
    gid = next_id
    groups[name] = {
        "id": gid,
        "name": name,
        "game": game,
        "dir": str(gdir),
    }
    _save_groups(groups, next_id + 1)
    # Initialize the state directory so mods can be added immediately.
    gdir.mkdir(parents=True, exist_ok=True)
    import json as _json

    state = {
        "collection_url": f"manual:{name}",
        "collection_name": name,
        "collection_revision": 1,
        "game_domain": game,
        "mods": {},
        "tombstones": {},
    }
    (gdir / ".nexus-state.json").write_text(_json.dumps(state))
    return gid


def delete_group(name: str) -> None:
    """Remove a group from the registry. Does not delete files."""
    name = resolve_group(name)
    groups, next_id = _load_groups()
    groups.pop(name, None)
    _save_groups(groups, next_id)


def group_dir(name: str) -> Path:
    """The directory for a manual group."""
    name = resolve_group(name)
    groups, _ = _load_groups()
    g = groups[name]
    d = g.get("dir", "")
    return Path(d) if d else Path()
