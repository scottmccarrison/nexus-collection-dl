"""Default health screen is written for a first-time user."""

from __future__ import annotations

from nexus_collection_dl.health_format import plan_health_steps, render_health_plain
from nexus_collection_dl.service import HealthCheck


def test_ready_when_only_ok():
    checks = [
        HealthCheck("API key", "OK", "stored (keystore)"),
        HealthCheck("Plugin enable", "OK", "8 plugin(s) enabled (Plugins.txt locked)"),
    ]
    lines = render_health_plain(checks)
    assert lines[0].startswith("All good")
    assert "Nothing to fix" in "\n".join(lines)


def test_problem_is_handheld_with_command():
    checks = [
        HealthCheck(
            "nxm handler",
            "WARN",
            "installed but its executable is missing",
            "Re-run handler install",
            title="Clicking Download on Nexus does not open nexus-dl",
            means="The desktop shortcut points at a missing program.",
            fix="nexus-dl handler install",
        ),
    ]
    text = "\n".join(render_health_plain(checks))
    assert "1." in text
    assert "What this means:" in text
    assert "nexus-dl handler install" in text
    # no exception type / flock jargon
    assert "flock" not in text
    assert "JSONDecodeError" not in text


def test_verbose_keeps_technical_detail():
    checks = [
        HealthCheck(
            "State files",
            "WARN",
            "2 unreadable state file(s): foo [JSONDecodeError]",
            "Fix or remove",
        ),
    ]
    text = "\n".join(render_health_plain(checks, verbose=True))
    assert "JSONDecodeError" in text
    assert "State files" in text


def test_ok_noise_hides_state_locks():
    checks = [
        HealthCheck("State locks", "OK", "no collection state lock is in use; flock locks"),
        HealthCheck("Plugin enable", "OK", "8 plugin(s) enabled"),
    ]
    text = "\n".join(render_health_plain(checks))
    assert "flock" not in text
    assert "All good" in text


def test_plan_puts_fixes_before_notes():
    checks = [
        HealthCheck("Notifications", "OK", "enabled"),
        HealthCheck(
            "Plugin enable",
            "WARN",
            "missing",
            "redeploy",
            title="A plugin is switched off",
            means="The game will skip it.",
            fix="nexus-dl profiles use breezehome",
        ),
    ]
    steps = plan_health_steps(checks)
    assert steps[0].kind == "fix"
    assert steps[0].title == "A plugin is switched off"
