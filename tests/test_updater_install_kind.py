"""Updaters must not give git advice to a PyPI/uv tool install."""

from __future__ import annotations

from pathlib import Path

from nexus_collection_dl.updater import _install_kind, _upgrade_commands


def test_install_kind_git_checkout(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    assert _install_kind(tmp_path) == "git"


def test_install_kind_wheel_without_git(tmp_path: Path):
    assert _install_kind(tmp_path) == "package"


def test_upgrade_commands_for_package_are_package_managers():
    cmds = _upgrade_commands("package")
    joined = " ".join(cmds)
    assert "git pull" not in joined
    assert "nexus-collection-dl" in joined
    assert any("pip" in c or "uv" in c for c in cmds)


def test_upgrade_commands_for_git_mention_git():
    cmds = _upgrade_commands("git")
    assert any("git pull" in c for c in cmds)
