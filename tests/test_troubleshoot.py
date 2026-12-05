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
