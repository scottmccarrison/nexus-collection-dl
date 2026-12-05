"""Game log reading and troubleshooting (0.7.0)."""

from __future__ import annotations


def test_get_log_config_known_game():
    from nexus_collection_dl.game_logs import get_log_config

    cfg = get_log_config("skyrimspecialedition")
    assert cfg is not None
    assert cfg.game_domain == "skyrimspecialedition"
    assert len(cfg.log_paths) > 0


def test_get_log_config_unknown_game():
    from nexus_collection_dl.game_logs import get_log_config

    assert get_log_config("nonexistent") is None


def test_list_known_games():
    from nexus_collection_dl.game_logs import list_known_games

    games = list_known_games()
    assert "skyrimspecialedition" in games
    assert "witcher3" in games
    assert "cyberpunk2077" in games


def test_read_game_logs_finds_errors(tmp_path):
    from nexus_collection_dl.game_logs import read_game_logs

    # Create a fake SKSE log with errors
    skse_dir = tmp_path / "SKSE"
    skse_dir.mkdir()
    (skse_dir / "skse64.log").write_text(
        "loading plugin foo.dll\n"
        "ERROR: Plugin foo.dll failed to load\n"
        "loading plugin bar.dll\n"
        "warning: overwriting meshes/armor.nif\n"
    )

    entries = read_game_logs("skyrimspecialedition", tmp_path)
    errors = [e for e in entries if e.severity == "error"]
    assert len(errors) >= 1
    assert any("plugin" in e.description.lower() for e in errors)


def test_read_game_logs_no_logs(tmp_path):
    from nexus_collection_dl.game_logs import read_game_logs

    entries = read_game_logs("skyrimspecialedition", tmp_path)
    assert entries == []


def test_read_game_logs_unknown_game(tmp_path):
    from nexus_collection_dl.game_logs import read_game_logs

    entries = read_game_logs("nonexistent", tmp_path)
    assert entries == []


def test_summarize_logs():
    from nexus_collection_dl.game_logs import LogEntry, summarize_logs

    entries = [
        LogEntry(file="a.log", line_number=1, text="x", severity="error", description="d"),
        LogEntry(file="a.log", line_number=2, text="y", severity="error", description="d"),
        LogEntry(file="a.log", line_number=3, text="z", severity="warning", description="d"),
    ]
    summary = summarize_logs(entries)
    assert summary["error"] == 2
    assert summary["warning"] == 1
