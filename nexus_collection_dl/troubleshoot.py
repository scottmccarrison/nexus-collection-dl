"""Troubleshooting: find the broken mod via log analysis and bisection.

When the user launches the game and something is wrong, the tool helps
find the culprit. Two layers:

1. Log analysis: read the game's logs, surface errors that name the mod.
2. Guided bisection: split the mod set in half, deploy one half, user
   reports "broken" or "fixed", narrow down. ~10 launches for 100 mods.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .game_logs import LogEntry, get_log_config, read_game_logs


class TroubleshootError(Exception):
    """Raised when troubleshooting cannot proceed."""


@dataclass
class Finding:
    """One thing the log analysis found."""

    mod_name: str
    description: str
    log_line: str
    confidence: str  # "high", "medium", "low"


@dataclass
class BisectState:
    """State of a bisection search."""

    candidates: list[str] = field(default_factory=list)
    iterations: int = 0
    history: list[dict] = field(default_factory=list)

    @property
    def remaining(self) -> int:
        return len(self.candidates)

    @property
    def max_iterations(self) -> int:
        import math
        return max(1, math.ceil(math.log2(len(self.candidates)))) if self.candidates else 0


def analyze_logs(
    game_domain: str, game_dir: Path, mod_names: list[str]
) -> list[Finding]:
    """Read game logs and try to attribute errors to specific mods.

    Matches log lines against known error patterns and tries to find
    which mod name appears in the error text. Returns findings sorted
    by confidence (high first).
    """
    cfg = get_log_config(game_domain)
    if cfg is None:
        return []

    entries = read_game_logs(game_domain, game_dir)
    findings: list[Finding] = []

    for entry in entries:
        if entry.severity != "error":
            continue
        # Try to attribute the error to a mod by name matching.
        matched_mod = _attribute_to_mod(entry, mod_names)
        if matched_mod:
            findings.append(Finding(
                mod_name=matched_mod,
                description=entry.description,
                log_line=entry.text,
                confidence="high" if _name_in_error(matched_mod, entry.text) else "medium",
            ))
        else:
            findings.append(Finding(
                mod_name="(unknown)",
                description=entry.description,
                log_line=entry.text,
                confidence="low",
            ))

    # Sort: high confidence first
    order = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda f: order.get(f.confidence, 3))
    return findings


def _attribute_to_mod(entry: LogEntry, mod_names: list[str]) -> str | None:
    """Try to find which mod an error line refers to."""
    text_lower = entry.text.lower()
    # Direct name match
    for name in mod_names:
        if name.lower() in text_lower:
            return name
    # Check for filenames that might be in contributed_files
    # (e.g. "missing file: meshes/armor.nif" -> mod providing armor.nif)
    return None


def _name_in_error(mod_name: str, error_text: str) -> bool:
    """Check if the mod name appears in the error text."""
    return mod_name.lower() in error_text.lower()


def start_bisection(mod_names: list[str]) -> BisectState:
    """Initialize a bisection search over the given mod names."""
    if len(mod_names) < 2:
        raise TroubleshootError("Need at least 2 mods to bisect.")
    return BisectState(candidates=list(mod_names))


def next_split(state: BisectState) -> tuple[list[str], list[str]]:
    """Split the candidates into two halves for testing.

    Returns (half_a, half_b). The user tests half_a; the result
    determines which half to continue with.
    """
    if state.remaining < 2:
        raise TroubleshootError("Bisection is complete. One mod remains.")
    mid = len(state.candidates) // 2
    return state.candidates[:mid], state.candidates[mid:]


def record_result(
    state: BisectState, tested_half: list[str], broken: bool
) -> str | None:
    """Record the test result and narrow the candidates.

    If broken=True, the culprit is in tested_half.
    If broken=False, the culprit is in the other half.
    Returns the culprit name if one mod remains, else None.
    """
    if broken:
        state.candidates = list(tested_half)
    else:
        # The other half
        tested_set = set(tested_half)
        state.candidates = [m for m in state.candidates if m not in tested_set]

    state.iterations += 1
    state.history.append({
        "iteration": state.iterations,
        "tested": tested_half,
        "broken": broken,
        "remaining": list(state.candidates),
    })

    if state.remaining == 1:
        return state.candidates[0]
    return None


def bisect_mods(
    mod_names: list[str],
    test_fn: Callable[[list[str]], bool],
) -> str:
    """Run a full bisection. test_fn returns True if the tested set is broken.

    Returns the name of the culprit mod.
    """
    state = start_bisection(mod_names)
    while state.remaining > 1:
        half_a, _ = next_split(state)
        broken = test_fn(half_a)
        culprit = record_result(state, half_a, broken)
        if culprit:
            return culprit
    return state.candidates[0]
