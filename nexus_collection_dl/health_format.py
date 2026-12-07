"""Plain-language rendering of health checks.

Default `nexus-dl health` is written for someone who has never used a
mod manager. Technical labels and exception types go to --verbose / --json.
Wording matches README: what happened, why it matters, exact next command.
"""

from __future__ import annotations

from dataclasses import dataclass

from .service import HealthCheck


@dataclass
class HealthStep:
    """One thing the user should do (or one reassurance)."""

    kind: str  # "ready" | "fix" | "ignore"
    title: str
    means: str
    fix: str | None = None


def _plain_title(check: HealthCheck) -> str:
    if getattr(check, "title", None):
        return str(check.title)
    if check.status == "OK":
        return {
            "Plugin enable": "Game plugins are switched on",
            "W3 install": "Witcher 3 mods look installed",
            "API key": "Nexus Mods login is set",
        }.get(check.label, check.label)
    # Fallback: strip jargon-ish labels into a sentence
    label = check.label
    if label == "nxm handler":
        return "Clicking Download on the Nexus website does not open nexus-dl"
    if label == "State files":
        return "Some collection folders cannot be read"
    if label == "State locks":
        return "A file lock was not released (rare)"
    if label == "Plugin enable":
        return "A game plugin is not turned on"
    if label == "API key":
        return "Nexus Mods login (API key)"
    if label == "User config":
        return "Where your mods are stored"
    if label == "Notifications":
        return "Desktop notifications"
    if label == "Desktop tools":
        return "Desktop helpers"
    if label == "W3 install":
        return "Witcher 3 mod install"
    return label


def _plain_means(check: HealthCheck) -> str:
    if getattr(check, "means", None):
        return str(check.means)
    # Derive a short "what this means" from status
    if check.status == "OK":
        return "No problem here."
    if check.status == "ERROR":
        return "This check could not finish. You can still play if the game launches."
    return "Something is not set up the way the tool expects."


def _plain_fix(check: HealthCheck) -> str | None:
    fix = getattr(check, "fix", None)
    if fix:
        return str(fix)
    return check.remedy


def _is_noise_ok(check: HealthCheck) -> bool:
    """OK lines that are only implementation detail."""
    return check.status == "OK" and check.label in ("State locks", "Desktop tools")


def plan_health_steps(checks: list[HealthCheck]) -> list[HealthStep]:
    """Turn raw checks into ordered user steps.

    Problems first (blocking-looking WARN/ERROR), then optional notes,
    then a single ready line when there is nothing to do.
    """
    problems: list[HealthStep] = []
    notes: list[HealthStep] = []
    for check in checks:
        if check.status == "OK":
            if _is_noise_ok(check):
                continue
            if check.label in ("Plugin enable", "W3 install"):
                notes.append(
                    HealthStep(
                        kind="ready",
                        title=_plain_title(check),
                        means=check.detail,
                        fix=None,
                    )
                )
            continue
        step = HealthStep(
            kind="fix" if check.status in ("WARN", "ERROR") else "ignore",
            title=_plain_title(check),
            means=_plain_means(check),
            fix=_plain_fix(check),
        )
        if check.status == "ERROR" or "will not load" in (check.detail or "").lower():
            problems.append(step)
        elif check.status == "WARN":
            # Treat plugin-enable and missing handler as real problems
            if check.label in (
                "Plugin enable",
                "nxm handler",
                "State files",
                "API key",
                "User config",
            ):
                problems.append(step)
            else:
                notes.append(step)
        else:
            notes.append(step)
    return problems + notes


def render_health_plain(checks: list[HealthCheck], *, verbose: bool = False) -> list[str]:
    """Lines for the default (or verbose) health screen.

    No rich markup: callers can wrap in console styles if they want.
    """
    lines: list[str] = []
    if verbose:
        for c in checks:
            style = c.status
            lines.append(f"{style} {c.label}: {c.detail}")
            if c.remedy:
                lines.append(f"    fix: {c.remedy}")
        return lines

    problems = [s for s in plan_health_steps(checks) if s.kind == "fix"]
    notes = [s for s in plan_health_steps(checks) if s.kind != "fix"]

    if not problems:
        ready_bits = [s.means for s in notes if s.kind == "ready"]
        if ready_bits:
            lines.append("All good. " + " ".join(ready_bits[:2]))
        else:
            lines.append("All good. You can start the game.")
        lines.append("")
        lines.append("Nothing to fix. If the game looks wrong, check nexus-dl health --verbose.")
        return lines

    n = len(problems)
    lines.append(f"You have {n} thing{'s' if n != 1 else ''} to fix before the game will work right.")
    lines.append("")
    for i, step in enumerate(problems, 1):
        lines.append(f"{i}. {step.title}")
        lines.append(f"   What this means: {step.means}")
        if step.fix:
            if step.fix.startswith("nexus-dl ") or step.fix.startswith("uv ") or step.fix.startswith("pip "):
                lines.append("   Copy and run this:")
                lines.append("")
                lines.append(f"     {step.fix}")
                lines.append("")
            else:
                lines.append(f"   How to fix: {step.fix}")
        else:
            lines.append("   How to fix: see nexus-dl health --verbose")
        lines.append("")

    if notes:
        lines.append("You can ignore these for now:")
        for step in notes:
            if step.kind == "ready":
                lines.append(f"  - {step.title}: {step.means}")
            else:
                lines.append(f"  - {step.title}")
        lines.append("")
    lines.append("Run nexus-dl health again after you fix something.")
    lines.append("For a technical report: nexus-dl health --verbose")
    return lines
