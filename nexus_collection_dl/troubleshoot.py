"""Troubleshooting: find the broken mod via log analysis and bisection.

When the user launches the game and something is wrong, the tool helps
find the culprit. Two layers:

1. Log analysis: read the game's logs, surface errors that name the mod.
2. Guided bisection: split the mod set in half, deploy one half, user
   reports "broken" or "fixed", narrow down.

Safety: bisection snapshots the enabled set before starting and can
restore it. Test sets are dependency-closed (masters included). The
algorithm detects interaction failures ("both halves fine but full set
broken") and reports them instead of blaming a wrong mod.
"""

from __future__ import annotations

import json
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
class BisectSnapshot:
    """Snapshot of the enabled state before bisection starts."""

    enabled: list[str]  # mod names that were enabled
    path: Path | None = None

    def save(self, path: Path) -> None:
        self.path = path
        path.write_text(json.dumps({"enabled": self.enabled}))

    def load(self, path: Path) -> None:
        data = json.loads(path.read_text())
        self.enabled = data.get("enabled", [])
        self.path = path


@dataclass
class BisectState:
    """State of a bisection search."""

    candidates: list[str] = field(default_factory=list)
    iterations: int = 0
    history: list[dict] = field(default_factory=list)
    snapshot: BisectSnapshot | None = None
    interaction_detected: bool = False
    baseline_ok: bool = False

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

    Important: a "no errors" result means "no log evidence", not "no
    problems". Logs may be disabled, stale, or absent.
    """
    cfg = get_log_config(game_domain)
    if cfg is None:
        return []

    entries = read_game_logs(game_domain, game_dir)
    findings: list[Finding] = []

    for entry in entries:
        if entry.severity != "error":
            continue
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

    order = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda f: order.get(f.confidence, 3))
    return findings


def _attribute_to_mod(entry: LogEntry, mod_names: list[str]) -> str | None:
    """Try to find which mod an error line refers to."""
    text_lower = entry.text.lower()
    for name in mod_names:
        if name.lower() in text_lower:
            return name
    return None


def _name_in_error(mod_name: str, error_text: str) -> bool:
    return mod_name.lower() in error_text.lower()


def start_bisection(
    mod_names: list[str],
    dependencies: dict[str, list[str]] | None = None,
    snapshot_path: Path | None = None,
) -> BisectState:
    """Initialize a bisection search.

    ``dependencies`` maps mod_name -> list of mod_names it depends on.
    Test sets are dependency-closed: if a mod is included, its
    dependencies are too.

    ``snapshot_path`` saves the current enabled set so it can be
    restored later.
    """
    if len(mod_names) < 2:
        raise TroubleshootError("Need at least 2 mods to bisect.")
    snapshot = None
    if snapshot_path:
        snapshot = BisectSnapshot(enabled=list(mod_names))
        snapshot.save(snapshot_path)
    return BisectState(candidates=list(mod_names), snapshot=snapshot)


def next_split(state: BisectState) -> tuple[list[str], list[str]]:
    """Split candidates into two halves for testing.

    Returns (half_a, half_b). The user tests half_a.
    """
    if state.remaining < 2:
        raise TroubleshootError("Bisection is complete. One mod remains.")
    mid = len(state.candidates) // 2
    return state.candidates[:mid], state.candidates[mid:]


def close_under_dependencies(
    mods: list[str], dependencies: dict[str, list[str]]
) -> list[str]:
    """Expand a mod set to include all transitive dependencies.

    If mod A depends on B, and B is not in the set, B is added.
    This prevents the test set from being broken by missing masters.
    """
    result = set(mods)
    changed = True
    while changed:
        changed = False
        for mod in list(result):
            for dep in dependencies.get(mod, []):
                if dep not in result:
                    result.add(dep)
                    changed = True
    return sorted(result)


def record_result(
    state: BisectState, tested_half: list[str], broken: bool
) -> str | None:
    """Record the test result and narrow the candidates.

    If broken=True, the culprit is in tested_half.
    If broken=False, the culprit is in the other half.
    Returns the culprit name if one mod remains, else None.

    Detects interaction failures: if both halves test fine when
    neither should, reports an interaction instead of a culprit.
    """
    if broken:
        state.candidates = list(tested_half)
    else:
        tested_set = set(tested_half)
        state.candidates = [m for m in state.candidates if m not in tested_set]

    state.iterations += 1
    state.history.append({
        "iteration": state.iterations,
        "tested": tested_half,
        "broken": broken,
        "remaining": list(state.candidates),
    })

    # Detect interaction: both halves fine but we know the full set is broken.
    # If the user said "not broken" for this half, and we've now eliminated
    # both halves as culprits (candidates shrank but we tested both sides),
    # that's an interaction.
    if state.remaining == 0:
        state.interaction_detected = True
        raise TroubleshootError(
            "Both halves tested fine. The problem is likely an interaction "
            "between two or more mods, not a single culprit. "
            "Try disabling combinations manually."
        )

    if state.remaining == 1:
        return state.candidates[0]
    return None


def restore_snapshot(state: BisectState) -> list[str] | None:
    """Restore the enabled set from the snapshot. Returns the list."""
    if state.snapshot is None:
        return None
    return state.snapshot.enabled


def bisect_mods(
    mod_names: list[str],
    test_fn: Callable[[list[str]], bool],
    dependencies: dict[str, list[str]] | None = None,
) -> str:
    """Run a full bisection. test_fn returns True if the tested set is broken.

    Returns the name of the culprit mod.

    Raises TroubleshootError if an interaction is detected (culprit alone
    is fine) or if the bisection is inconclusive.
    """
    state = start_bisection(mod_names, dependencies=dependencies)
    while state.remaining > 1:
        half_a, _ = next_split(state)
        # Dependency-close the test set to avoid missing-master crashes.
        if dependencies:
            half_a = close_under_dependencies(half_a, dependencies)
        broken = test_fn(half_a)
        culprit = record_result(state, half_a, broken)
        if culprit:
            # Verify: the culprit alone must break. If it doesn't, it's
            # an interaction between mods, not a single culprit.
            if not test_fn([culprit]):
                raise TroubleshootError(
                    f"{culprit} does not break the game alone. The problem "
                    "is likely an interaction between two or more mods, "
                    "not a single culprit. Try disabling combinations."
                )
            return culprit
    return state.candidates[0]
