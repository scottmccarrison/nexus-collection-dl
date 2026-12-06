"""Shared test guards.

Tests must never touch a real Proton prefix or rewrite a live
mods.settings. W3 helpers call find_proton_prefix when prefix=None; that
is the developer's actual game install on a dogfooding machine.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_real_proton_prefix(monkeypatch: pytest.MonkeyPatch):
    from nexus_collection_dl import steam as steam_mod
    from nexus_collection_dl import w3_install

    monkeypatch.setattr(
        w3_install, "find_proton_prefix", lambda game_domain="witcher3": None
    )
    monkeypatch.setattr(
        steam_mod, "find_proton_prefix", lambda game_domain="witcher3": None
    )
    yield
