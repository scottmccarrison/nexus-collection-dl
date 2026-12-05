"""Troubleshooting bisection (0.7.0)."""

from __future__ import annotations

import pytest


def test_start_bisection():
    from nexus_collection_dl.troubleshoot import start_bisection

    state = start_bisection(["A", "B", "C", "D"])
    assert state.remaining == 4
    assert state.max_iterations == 2


def test_start_bisection_too_few():
    from nexus_collection_dl.troubleshoot import TroubleshootError, start_bisection

    with pytest.raises(TroubleshootError):
        start_bisection(["A"])


def test_next_split():
    from nexus_collection_dl.troubleshoot import next_split, start_bisection

    state = start_bisection(["A", "B", "C", "D"])
    half_a, half_b = next_split(state)
    assert half_a == ["A", "B"]
    assert half_b == ["C", "D"]


def test_record_result_broken():
    from nexus_collection_dl.troubleshoot import record_result, start_bisection

    state = start_bisection(["A", "B", "C", "D"])
    culprit = record_result(state, ["A", "B"], broken=True)
    assert culprit is None  # still 2 candidates
    assert state.candidates == ["A", "B"]


def test_record_result_not_broken():
    from nexus_collection_dl.troubleshoot import record_result, start_bisection

    state = start_bisection(["A", "B", "C", "D"])
    culprit = record_result(state, ["A", "B"], broken=False)
    assert culprit is None
    assert state.candidates == ["C", "D"]


def test_bisection_finds_culprit():
    from nexus_collection_dl.troubleshoot import bisect_mods

    # C is the culprit
    mods = ["A", "B", "C", "D", "E", "F", "G", "H"]
    culprit = bisect_mods(mods, lambda half: "C" in half)
    assert culprit == "C"


def test_bisection_finds_first_mod():
    from nexus_collection_dl.troubleshoot import bisect_mods

    mods = ["A", "B", "C", "D"]
    culprit = bisect_mods(mods, lambda half: "A" in half)
    assert culprit == "A"


def test_bisection_finds_last_mod():
    from nexus_collection_dl.troubleshoot import bisect_mods

    mods = ["A", "B", "C", "D"]
    culprit = bisect_mods(mods, lambda half: "D" in half)
    assert culprit == "D"


def test_bisection_single_culprit():
    from nexus_collection_dl.troubleshoot import bisect_mods

    mods = ["A", "B"]
    culprit = bisect_mods(mods, lambda half: "B" in half)
    assert culprit == "B"


def test_bisection_detects_interaction():
    """Both halves fine but full set broken = interaction, not a culprit."""
    import pytest

    from nexus_collection_dl.troubleshoot import TroubleshootError, bisect_mods

    # A and B together break, but neither alone does
    def test_fn(half):
        return "A" in half and "B" in half

    mods = ["A", "B", "C", "D"]
    with pytest.raises(TroubleshootError, match="interaction"):
        bisect_mods(mods, test_fn)


def test_dependency_closure():
    """Test sets include transitive dependencies."""
    from nexus_collection_dl.troubleshoot import close_under_dependencies

    deps = {
        "A": ["B"],
        "B": ["C"],
        "D": [],
    }
    closed = close_under_dependencies(["A", "D"], deps)
    assert set(closed) == {"A", "B", "C", "D"}


def test_dependency_closure_no_cycle():
    from nexus_collection_dl.troubleshoot import close_under_dependencies

    deps = {"A": ["B"], "B": ["A"]}
    closed = close_under_dependencies(["A"], deps)
    assert set(closed) == {"A", "B"}


def test_snapshot_save_and_restore(tmp_path):
    from nexus_collection_dl.troubleshoot import restore_snapshot, start_bisection

    snap_path = tmp_path / "snapshot.json"
    state = start_bisection(["A", "B", "C"], snapshot_path=snap_path)
    assert snap_path.exists()
    restored = restore_snapshot(state)
    assert restored == ["A", "B", "C"]


def test_restore_without_snapshot():
    from nexus_collection_dl.troubleshoot import restore_snapshot, start_bisection

    state = start_bisection(["A", "B"])
    assert restore_snapshot(state) is None


def test_bisection_with_dependencies():
    """Dependency-closed test sets don't include orphaned dependents."""
    from nexus_collection_dl.troubleshoot import bisect_mods

    mods = ["A", "B", "C", "D"]
    deps = {"B": ["A"]}  # B depends on A
    # C is the culprit. When we test halves, B's dependency on A
    # means A must be included whenever B is.
    culprit = bisect_mods(mods, lambda half: "C" in half, dependencies=deps)
    assert culprit == "C"
