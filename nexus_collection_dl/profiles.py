"""Profile switching: named sets of collections and mods for one game.

A profile is a playlist. Create it empty, add collections and mods to
it, then deploy it as a unit. Switching profiles undeploys the current
set and deploys the new one.

Profiles live in the user config, not in collection state: a profile
spans collections. Each profile has a stable numeric ID assigned at
creation. Commands accept either the ID (bare number) or the name
(string).

`detect_ref` figures out what kind of thing the user passed: a
collection URL, a mod URL, a bare mod ID, or a collection name. No
flags needed.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .config import UserConfig

_COLLECTION_URL_RE = re.compile(r"/collections/([^/?#]+)")
_MOD_URL_RE = re.compile(r"/mods/(\d+)")
_NXM_RE = re.compile(r"^nxm://[^/]+/mods/(\d+)")


class ProfileError(Exception):
    """Raised for profile operations that cannot proceed."""


def _summarize_error(msg: str, max_first_line: int = 200) -> str:
    """Keep the first line of a long error and note how many lines were dropped.

    Undeploy failures can list hundreds of per-file reasons. The first
    line already carries the summary (counts, operation); the rest is
    detail the user can get by re-running the operation.
    """
    if "\n" not in msg:
        return msg
    lines = msg.splitlines()
    first = lines[0][:max_first_line]
    dropped = len(lines) - 1
    return f"{first} ({dropped} more lines; run the operation again to see all)"


def detect_ref(value: str | int) -> tuple[str, Any]:
    """Figure out what kind of reference this is.

    Returns ("collection", <name-or-slug>), ("mod", <mod_id>), or
    ("group", <name>). Explicit prefixes ("group:", "collection:")
    disambiguate. Bare numbers are mod IDs. Bare strings matching a
    registered manual group name return ("group", name); anything
    else is a collection.
    """
    if isinstance(value, int):
        return ("mod", value)
    s = str(value).strip()
    if not s:
        raise ProfileError("Empty reference.")

    # Explicit prefixes
    if s.startswith("group:"):
        return ("group", s[6:].strip())
    if s.startswith("collection:"):
        return ("collection", s[11:].strip())

    # nxm:// links
    m = _NXM_RE.match(s)
    if m:
        return ("mod", int(m.group(1)))

    # URL with /collections/slug
    if "://" in s:
        m = _COLLECTION_URL_RE.search(s)
        if m:
            return ("collection", m.group(1))
        m = _MOD_URL_RE.search(s)
        if m:
            return ("mod", int(m.group(1)))
        raise ProfileError(f"Cannot tell what {s!r} is. Expected a Nexus URL.")

    # Bare number -> mod ID
    if s.isdigit():
        return ("mod", int(s))

    # Bare string: check manual groups first, then fall back to collection
    from .manual_groups import find_group_by_name
    if find_group_by_name(s):
        return ("group", s)

    return ("collection", s)


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


def _load_profiles() -> tuple[dict[str, Any], int]:
    """Load profiles dict and next_id counter from config."""
    cfg = UserConfig.load()
    raw = cfg.defaults.get("profiles") or {}
    profiles = dict(raw) if isinstance(raw, dict) else {}
    next_id = int(cfg.defaults.get("next_profile_id") or 1)
    return profiles, next_id


def _save_profiles(profiles: dict[str, Any], next_id: int) -> None:
    cfg = UserConfig.load()
    cfg.defaults["profiles"] = profiles
    cfg.defaults["next_profile_id"] = next_id
    cfg.save()


def list_profiles() -> list[dict[str, Any]]:
    """All profiles, sorted by ID."""
    profiles, _ = _load_profiles()
    out = []
    for pid in sorted(profiles.keys(), key=lambda k: int(k)):
        p = dict(profiles[pid])
        p["id"] = int(pid)
        out.append(p)
    return out


def get_profile(profile: int | str) -> dict[str, Any]:
    """One profile by ID or name."""
    pid = str(resolve_profile(profile))
    profiles, _ = _load_profiles()
    if pid not in profiles:
        raise ProfileError(f"No profile with id {pid}.")
    p = dict(profiles[pid])
    p["id"] = int(pid)
    return p


def resolve_profile(value: int | str) -> int:
    """Resolve a profile ID or name to its numeric ID."""
    profiles, _ = _load_profiles()
    # Try as ID
    if isinstance(value, int) or str(value).isdigit():
        pid = str(int(value))
        if pid in profiles:
            return int(pid)
    # Try as name
    for pid, p in profiles.items():
        if p.get("name") == value:
            return int(pid)
    raise ProfileError(f"No profile matched {value!r}.")


def resolve_game_ref(value: int | str, games: list[dict]) -> dict:
    """Resolve a game ID or domain to its config entry.

    Accepts a bare number (game ID) or a domain string. Returns the
    matching game dict from the config's games list. A domain that is
    not in the config is accepted as-is (with empty game_dir); an
    unknown numeric ID errors.
    """
    if isinstance(value, int) or str(value).isdigit():
        gid = int(value)
        for g in games:
            if g.get("id") == gid:
                return g
        raise ProfileError(f"No game with id {gid}.")
    for g in games:
        if g.get("domain") == value:
            return g
    # Domain not in config: accept it as-is. No game_dir to auto-populate.
    return {"domain": str(value), "game_dir": "", "prefix": ""}


def create_profile(name: str, game: str = "", game_dir: str = "") -> int:
    """Create an empty profile. Returns its ID."""
    profiles, next_id = _load_profiles()
    # Check for name collision
    for p in profiles.values():
        if p.get("name") == name:
            raise ProfileError(f"A profile named {name!r} already exists.")
    pid = str(next_id)
    profiles[pid] = {
        "name": name,
        "game": game,
        "game_dir": game_dir,
        "collections": [],
        "mods": [],
        "manual_groups": [],
        "launch_configs": [],
        "default_launch": None,
    }
    _save_profiles(profiles, next_id + 1)
    return next_id


def add_to_profile(profile: int | str, kind: str, value: Any) -> str:
    """Add a collection, mod, or group to a profile. Returns 'added' or 'already_present'."""
    pid = str(resolve_profile(profile))
    profiles, next_id = _load_profiles()
    p = profiles[pid]
    if kind == "collection":
        if value in p["collections"]:
            return "already_present"
        p["collections"].append(value)
    elif kind == "mod":
        vid = int(value)
        if vid in p["mods"]:
            return "already_present"
        p["mods"].append(vid)
    elif kind == "group":
        if value in p.get("manual_groups", []):
            return "already_present"
        p.setdefault("manual_groups", []).append(value)
    else:
        raise ProfileError(f"Unknown kind {kind!r}. Expected 'collection', 'mod', or 'group'.")
    _save_profiles(profiles, next_id)
    return "added"


def remove_from_profile(profile: int | str, kind: str, value: Any) -> str:
    """Remove a collection, mod, or group from a profile. Returns 'removed' or 'not_present'."""
    pid = str(resolve_profile(profile))
    profiles, next_id = _load_profiles()
    p = profiles[pid]
    if kind == "collection":
        if value not in p["collections"]:
            return "not_present"
        p["collections"] = [c for c in p["collections"] if c != value]
    elif kind == "mod":
        vid = int(value)
        if vid not in p["mods"]:
            return "not_present"
        p["mods"] = [m for m in p["mods"] if m != vid]
    elif kind == "group":
        groups = p.get("manual_groups", [])
        if value not in groups:
            return "not_present"
        p["manual_groups"] = [g for g in groups if g != value]
    else:
        raise ProfileError(f"Unknown kind {kind!r}. Expected 'collection', 'mod', or 'group'.")
    _save_profiles(profiles, next_id)
    return "removed"


def duplicate_profile(profile: int | str, new_name: str) -> int:
    """Copy a profile under a new name. Returns the new ID."""
    src = get_profile(profile)
    profiles, next_id = _load_profiles()
    for p in profiles.values():
        if p.get("name") == new_name:
            raise ProfileError(f"A profile named {new_name!r} already exists.")
    # Re-id launch configs and remap default_launch by name.
    new_launch: list[dict] = []
    for lc in src.get("launch_configs", []):
        nl = dict(lc)
        nl["id"] = len(new_launch) + 1
        new_launch.append(nl)
    default = None
    old_default = src.get("default_launch")
    if old_default is not None:
        # default_launch can be a config name (string) or a config ID (int).
        if isinstance(old_default, dict):
            old_name = old_default.get("name")
        elif isinstance(old_default, int):
            old_name = next(
                (lc.get("name") for lc in src.get("launch_configs", [])
                 if lc.get("id") == old_default),
                None,
            )
        else:
            old_name = str(old_default)
        if old_name:
            for nl in new_launch:
                if nl.get("name") == old_name:
                    default = nl["name"]
                    break
    pid = str(next_id)
    profiles[pid] = {
        "name": new_name,
        "game": src.get("game", ""),
        "game_dir": src.get("game_dir", ""),
        "collections": list(src.get("collections", [])),
        "mods": list(src.get("mods", [])),
        "manual_groups": list(src.get("manual_groups", [])),
        "launch_configs": new_launch,
        "default_launch": default,
    }
    _save_profiles(profiles, next_id + 1)
    return next_id


def delete_profile(profile: int | str) -> None:
    """Delete a profile by ID or name."""
    pid = str(resolve_profile(profile))
    profiles, next_id = _load_profiles()
    profiles.pop(pid, None)
    _save_profiles(profiles, next_id)


def set_game_dir(profile: int | str, path: str) -> str:
    """Update a profile's game directory. Returns the new path."""
    pid = str(resolve_profile(profile))
    profiles, next_id = _load_profiles()
    profiles[pid]["game_dir"] = path
    _save_profiles(profiles, next_id)
    return path


# ---------------------------------------------------------------------------
# Deploy integration
# ---------------------------------------------------------------------------


def use_profile(
    profile: int | str,
    collections_root: Path | None = None,
    game_dir: Path | None = None,
) -> dict[str, Any]:
    """Deploy a profile: undeploy the current set, deploy the new one.

    Returns {"deployed": <count>, "undeployed": <count>, "errors": [...]}.
    """
    from pathlib import Path as P

    from .config import UserConfig
    from .service import ModManagerService, scan_collections

    prof = get_profile(profile)
    cfg = UserConfig.load()
    root = P(collections_root or cfg.collections_root)

    # Resolve game dir: explicit > profile > config
    resolved_game = game_dir
    if resolved_game is None:
        gd = prof.get("game_dir")
        if gd:
            resolved_game = P(gd)
    if resolved_game is None:
        for g in cfg.games:
            if g.get("domain") == prof.get("game"):
                gd = g.get("game_dir")
                if gd:
                    resolved_game = P(gd)
                    break
    if resolved_game is None:
        raise ProfileError(
            "No game directory. Pass one explicitly or set it on the profile."
        )

    svc = ModManagerService()
    errors: list[str] = []
    deployed = 0
    undeployed = 0

    # 1. Undeploy collections for this game only. A Skyrim profile switch
    # must not touch a deployed Witcher 3 playthrough (or vice versa).
    target_domain = (prof.get("game") or "").lower().replace("-", "").replace("_", "")
    scan = scan_collections(root)
    for s in scan.collections:
        coll_dir = s.path
        if not (coll_dir / ".nexus-state.json").exists():
            continue
        try:
            state = _load_state(coll_dir)
            coll_domain = (getattr(state, "game_domain", "") or "").lower().replace("-", "").replace("_", "")
            if target_domain and coll_domain and coll_domain != target_domain:
                continue
            if state.deployed_files:
                undeployed += svc.undeploy(coll_dir, game_dir=resolved_game)
        except Exception as e:
            from .errmsg import exception_reason
            undeployed += getattr(e, "removed", 0)
            errors.append(f"undeploy {s.name}: {_summarize_error(exception_reason(e))}")

    # 2. Deploy each collection in the profile
    for coll_name in prof.get("collections", []):
        coll_dir = root / coll_name
        if not (coll_dir / ".nexus-state.json").exists():
            errors.append(f"collection {coll_name!r} not found under {root}")
            continue
        try:
            result = svc.deploy(coll_dir, game_dir=resolved_game)
            deployed += int(getattr(result, "deployed_count", 0) or 0)
            for msg in (getattr(result, "errors", None) or []):
                errors.append(f"{coll_name}: {msg}")
        except Exception as e:
            from .errmsg import exception_reason
            errors.append(f"deploy {coll_name}: {_summarize_error(exception_reason(e))}")

    # 3. Individual mods (from any collection)
    for mod_id in prof.get("mods", []):
        # Find which collection has this mod
        found = False
        for s in scan.collections:
            coll_dir = s.path
            if not (coll_dir / ".nexus-state.json").exists():
                continue
            try:
                state = _load_state(coll_dir)
                if any(m.mod_id == mod_id for m in state.mods.values()):
                    result = svc.deploy(coll_dir, game_dir=resolved_game)
                    deployed += int(getattr(result, "deployed_count", 0) or 0)
                    found = True
                    break
            except Exception:  # noqa: S112
                continue
        if not found:
            errors.append(f"mod {mod_id} not found in any collection")

    # 4. Deploy manual groups
    for group_name in prof.get("manual_groups", []):
        from .manual_groups import GroupError, group_dir
        try:
            gdir = group_dir(group_name)
            if not (gdir / ".nexus-state.json").exists():
                errors.append(f"group {group_name!r} not found")
                continue
            result = svc.deploy(gdir, game_dir=resolved_game)
            deployed += int(getattr(result, "deployed_count", 0) or 0)
            for msg in (getattr(result, "errors", None) or []):
                errors.append(f"{group_name}: {msg}")
        except GroupError as e:
            from .errmsg import exception_reason
            errors.append(f"group {group_name}: {exception_reason(e)}")
        except Exception as e:
            from .errmsg import exception_reason
            errors.append(f"deploy group {group_name}: {_summarize_error(exception_reason(e))}")

    return {"deployed": deployed, "undeployed": undeployed, "errors": errors}


def _load_state(coll_dir):
    from .state import CollectionState
    state = CollectionState(coll_dir)
    state.load()
    return state
