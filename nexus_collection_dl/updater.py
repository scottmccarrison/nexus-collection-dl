"""Auto-update checker for nexus-collection-dl (git clone installs)."""

import json
import subprocess
import time
from pathlib import Path

import click

CACHE_DIR = Path.home() / ".cache" / "nexus-dl"
CACHE_FILE = CACHE_DIR / "version-check.json"
CACHE_TTL = 3600  # 1 hour
GITHUB_REPO = "scottmccarrison/nexus-collection-dl"


def get_current_version() -> str:
    """Get the currently installed version via importlib.metadata."""
    import importlib.metadata

    return importlib.metadata.version("nexus-collection-dl")


def _read_cache() -> dict | None:
    """Read cached version check result if still fresh."""
    try:
        data = json.loads(CACHE_FILE.read_text())
        if time.time() - data["last_check"] < CACHE_TTL:
            return data
    except (FileNotFoundError, KeyError, json.JSONDecodeError, OSError):
        pass
    return None


def _write_cache(latest: str) -> None:
    """Write version check result to cache."""
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps({
            "last_check": time.time(),
            "latest": latest,
        }))
    except OSError:
        pass


def get_latest_release() -> tuple[str, str] | None:
    """Fetch latest release from GitHub API.

    Returns (version, html_url) or None on any error.
    """
    import requests

    try:
        resp = requests.get(
            f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
            timeout=3,
        )
        resp.raise_for_status()
        data = resp.json()
        tag = data["tag_name"].lstrip("v")
        return (tag, data["html_url"])
    except Exception:
        return None


def check_for_update() -> tuple[str, str, str] | None:
    """Check if a newer version is available.

    Returns (current, latest, release_url) if update available, else None.
    Uses a 1-hour cache to avoid hammering GitHub.
    """
    from packaging.version import parse

    current = get_current_version()

    # Check cache first
    cached = _read_cache()
    if cached:
        latest = cached["latest"]
        if parse(latest) > parse(current):
            url = f"https://github.com/{GITHUB_REPO}/releases/tag/v{latest}"
            return (current, latest, url)
        return None

    # Fetch from GitHub
    result = get_latest_release()
    if result is None:
        return None

    latest, release_url = result
    _write_cache(latest)

    if parse(latest) > parse(current):
        return (current, latest, release_url)
    return None


def _install_kind(src_dir: Path) -> str:
    """Return ``git``, ``editable``, or ``package`` for the installed dist."""
    if (src_dir / ".git").exists():
        return "git"
    try:
        import importlib.metadata as md

        dist = md.distribution("nexus-collection-dl")
        direct = dist.read_text("direct_url.json") or ""
        if "git+" in direct or "vcs" in direct:
            return "git"
        if dist.read_text("direct_url.json") is not None and "editable" in direct:
            return "editable"
    except Exception:
        return "package"
    return "package"


def _upgrade_commands(kind: str) -> list[str]:
    if kind == "git":
        return ["git pull && pip install -e ."]
    return [
        "uv tool upgrade nexus-collection-dl",
        "pip install --upgrade nexus-collection-dl",
    ]


def do_update() -> bool:
    """Upgrade the installed package when we can do so safely.

    A git checkout is updated with ``git pull`` plus an editable install.
    A PyPI/``uv tool`` install is not a git work tree: ``git pull`` there
    always fails. For that install we try the package manager and, if we
    cannot, we tell the user the exact command instead of git advice.
    """
    import importlib.metadata
    import shutil as _shutil
    import sys

    try:
        dist = importlib.metadata.distribution("nexus-collection-dl")
        src_dir = Path(str(dist.locate_file("")))
    except Exception:
        return False

    kind = _install_kind(src_dir)
    if kind == "git":
        try:
            subprocess.run(
                ["git", "-C", str(src_dir), "pull", "--ff-only"],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["pip", "install", "-e", str(src_dir)],
                check=True,
                capture_output=True,
            )
            return True
        except (subprocess.CalledProcessError, OSError):
            return False

    # Wheel / uv tool install: upgrade through the package manager.
    candidates: list[list[str]] = []
    if _shutil.which("uv"):
        candidates.append(["uv", "tool", "upgrade", "nexus-collection-dl"])
    candidates.append([sys.executable, "-m", "pip", "install", "--upgrade", "nexus-collection-dl"])
    for cmd in candidates:
        try:
            proc = subprocess.run(cmd, check=False, capture_output=True)
        except OSError:
            continue
        if proc.returncode == 0:
            return True
    return False


def check_and_prompt_update(console) -> None:
    """Check for updates and prompt the user to install.

    Called from CLI on every invocation (unless --skip-update-check).
    Silently returns on any error - never blocks the user.
    """
    try:
        result = check_for_update()
    except Exception:
        return

    if result is None:
        return

    current, latest, release_url = result
    console.print(f"[yellow]Update available:[/yellow] v{current} -> v{latest}")
    console.print(f"[dim]{release_url}[/dim]")

    import sys as _sys

    if not _sys.stdin.isatty():
        commands = _upgrade_commands(
            _install_kind(Path(str(_dist_root())))
        )
        console.print(
            "[yellow]Update available:[/yellow] "
            + " or ".join(commands)
        )
        return

    try:
        confirm = click.confirm("Update now?", default=True)
    except click.Abort:
        return
    if not confirm:
        return

    console.print("[dim]Updating...[/dim]")
    if do_update():
        console.print("[green]Updated successfully![/green] Restart to use the new version.")
    else:
        commands = _upgrade_commands(_install_kind(Path(str(_dist_root()))))
        console.print("[red]Update failed.[/red] Try manually: " + " or ".join(commands))


def _dist_root() -> Path:
    import importlib.metadata

    try:
        dist = importlib.metadata.distribution("nexus-collection-dl")
        return Path(str(dist.locate_file("")))
    except Exception:
        return Path(".")
