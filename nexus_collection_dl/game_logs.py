"""Game log locations and error patterns for troubleshooting.

A curated per-game table of where log files live and what errors look
like. Used by `nexus-dl logs` and `nexus-dl troubleshoot` to surface
problems from the game's own output.

The table is data, not logic: each game has a list of log paths
(relative to the game dir or Documents) and regex patterns for known
error formats.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class LogPattern:
    """A regex pattern that matches a known error format."""

    pattern: re.Pattern
    severity: str  # "error", "warning", "info"
    description: str


@dataclass
class GameLogConfig:
    """Where logs live and what errors look like for one game."""

    game_domain: str
    log_paths: list[str]  # relative to game_dir or Documents
    patterns: list[LogPattern] = field(default_factory=list)


# Pattern helpers
def _pat(pattern: str, severity: str, desc: str) -> LogPattern:
    return LogPattern(re.compile(pattern, re.IGNORECASE), severity, desc)


# The curated log database. Start with the games we support.
_GAME_LOGS: dict[str, GameLogConfig] = {
    "skyrimspecialedition": GameLogConfig(
        game_domain="skyrimspecialedition",
        log_paths=[
            "SKSE/*.log",
            "Logs/Script/*.log",
            "Logs/*.log",
        ],
        patterns=[
            _pat(r"error.*plugin.*failed to load", "error", "SKSE plugin failed"),
            _pat(r"error.*unable to bind script", "error", "Papyrus script bind failure"),
            _pat(r"error.*missing file", "error", "Missing file referenced by mod"),
            _pat(r"error.*cannot open", "error", "File open failure"),
            _pat(r"warning.*overwriting", "warning", "File overwrite"),
            _pat(r"script.*error", "error", "Script error"),
        ],
    ),
    "fallout4": GameLogConfig(
        game_domain="fallout4",
        log_paths=[
            "F4SE/*.log",
            "Logs/Script/*.log",
            "Logs/*.log",
        ],
        patterns=[
            _pat(r"error.*plugin.*failed to load", "error", "F4SE plugin failed"),
            _pat(r"error.*unable to bind script", "error", "Papyrus script bind failure"),
            _pat(r"error.*missing file", "error", "Missing file"),
        ],
    ),
    "starfield": GameLogConfig(
        game_domain="starfield",
        log_paths=[
            "SFSE/*.log",
            "Logs/Script/*.log",
            "Logs/*.log",
        ],
        patterns=[
            _pat(r"error.*plugin.*failed to load", "error", "SFSE plugin failed"),
            _pat(r"error.*missing file", "error", "Missing file"),
        ],
    ),
    "cyberpunk2077": GameLogConfig(
        game_domain="cyberpunk2077",
        log_paths=[
            "Cyberpunk 2077/r6/logs/*",
            "Cyberpunk 2077/bin/logs/*",
        ],
        patterns=[
            _pat(r"error.*missing", "error", "Missing resource"),
            _pat(r"error.*failed to load", "error", "Load failure"),
            _pat(r"redmod.*error", "error", "REDmod error"),
        ],
    ),
    "witcher3": GameLogConfig(
        game_domain="witcher3",
        log_paths=[
            "The Witcher 3/*.log",
            "The Witcher 3/logs/*.log",
        ],
        patterns=[
            _pat(r"error.*bundle", "error", "Bundle load error"),
            _pat(r"error.*missing", "error", "Missing resource"),
        ],
    ),
}


@dataclass
class LogEntry:
    """One line from a game log."""

    file: str
    line_number: int
    text: str
    severity: str  # "error", "warning", "info"
    description: str


def get_log_config(game_domain: str) -> GameLogConfig | None:
    """Get the log config for a game domain, or None."""
    return _GAME_LOGS.get(game_domain.lower())


def list_known_games() -> list[str]:
    """Game domains with log configs."""
    return sorted(_GAME_LOGS.keys())


def read_game_logs(game_domain: str, game_dir: Path) -> list[LogEntry]:
    """Read and parse log files for a game.

    Returns entries with severity and description filled in from the
    game's known error patterns. Lines that don't match any pattern are
    skipped (they're not errors).
    """
    cfg = get_log_config(game_domain)
    if cfg is None:
        return []

    game_path = Path(game_dir)
    entries: list[LogEntry] = []

    for rel_path in cfg.log_paths:
        # Support glob patterns in log_paths
        if "*" in rel_path:
            matches = list(game_path.glob(rel_path))
        else:
            p = game_path / rel_path
            matches = [p] if p.is_file() else []

        for log_file in matches:
            try:
                text = log_file.read_text(errors="replace")
            except OSError:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                for pat in cfg.patterns:
                    if pat.pattern.search(line):
                        entries.append(LogEntry(
                            file=str(log_file.relative_to(game_path)),
                            line_number=i,
                            text=line.strip(),
                            severity=pat.severity,
                            description=pat.description,
                        ))
                        break  # first matching pattern wins

    return entries


def summarize_logs(entries: list[LogEntry]) -> dict[str, int]:
    """Count entries by severity."""
    counts = {"error": 0, "warning": 0, "info": 0}
    for e in entries:
        counts[e.severity] = counts.get(e.severity, 0) + 1
    return counts
