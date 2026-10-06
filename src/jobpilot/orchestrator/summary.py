"""Human-readable rendering of runs. Only formats; all numbers come from RunResult."""

from __future__ import annotations

from jobpilot.domain.enums import RunStatus, SourceOutcome
from jobpilot.observability.metrics import SourceRunMetrics
from jobpilot.orchestrator.manager import RunResult

STATUS_LABEL = {
    RunStatus.SUCCEEDED: "SUCCESS",
    RunStatus.PARTIAL: "PARTIAL (some sources failed)",
    RunStatus.FAILED: "FAILED",
    RunStatus.RUNNING: "RUNNING",
}


def format_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, secs = divmod(round(seconds), 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def _source_line(s: SourceRunMetrics, width: int) -> str:
    name = (s.display_name or s.source).ljust(width)
    if s.outcome == SourceOutcome.SKIPPED:
        return f"  {name}  skipped: {s.skip_reason or 'n/a'}"
    detail = f"{s.listings_discovered:>4} discovered"
    if s.outcome == SourceOutcome.SUCCEEDED:
        if s.rejected:
            detail += f", {s.rejected} rejected"
        if s.retries:
            detail += f" ({s.retries} {'retry' if s.retries == 1 else 'retries'})"
        return f"  {name}  {detail}"
    label = {
        SourceOutcome.FAILED: "FAILED",
        SourceOutcome.TIMED_OUT: "TIMED OUT",
        SourceOutcome.NEEDS_HUMAN: "NEEDS YOU",
    }[s.outcome]
    attempts = f" after {s.attempts} attempt{'s' if s.attempts != 1 else ''}" if s.attempts else ""
    why = f" - {s.error_type}: {s.error}" if s.error_type else (f" - {s.error}" if s.error else "")
    return f"  {name}  {label}{attempts}{why}"


def render_run(result: RunResult, *, unicode: bool = True) -> str:
    rule = ("─" if unicode else "-") * 46
    dash = "—" if unicode else "-"
    m = result.metrics
    title = "JobPilot Run" + (" [DRY RUN - nothing saved]" if result.dry_run else "")
    lines = [
        title,
        rule,
        f"Search profile: {result.search_profile}",
        f"Run ID:         {result.run_id}",
    ]

    lines.append("")
    lines.append("Sources:")
    if m.per_source:
        width = max(len(s.display_name or s.source) for s in m.per_source)
        lines.extend(_source_line(s, max(width, 12)) for s in m.per_source)
    else:
        lines.append("  (no sources enabled for this search)")

    rows = [
        ("Discovered", m.listings_discovered),
        ("Out of Scope", m.out_of_scope_listings),
        ("Valid", m.valid_listings),
        ("Rejected", m.invalid_listings),
        ("Duplicates", m.duplicates_removed),
        ("Previously Seen", m.previously_seen),
        ("New", m.new_jobs),
        ("Updated", m.updated_jobs),
        ("Scored", m.jobs_scored),
        ("High Fit", m.high_fit_jobs),
        ("Blocked", m.blocked_jobs),
        ("Selected", m.selected),
    ]
    lines.append("")
    lines.append("Pipeline:")
    lines.extend(f"  {label:<16}{value:>5}" for label, value in rows)

    if result.selected:
        lines.append("")
        lines.append("Selected for review:")
        for job in result.selected:
            lines.append(
                f"  {job.rank}. [{job.score:>3.0f}] {job.title} {dash} {job.company} ({job.source})"
            )
    if result.warnings:
        lines.append("")
        lines.append("Warnings:")
        lines.extend(f"  ! {w}" for w in result.warnings)
    if result.error:
        lines.append("")
        lines.append(f"Error: {result.error}")

    lines.append("")
    lines.append(f"Run status: {STATUS_LABEL[result.status]}")
    lines.append(f"Duration:   {format_duration(result.duration_seconds)}")
    return "\n".join(lines)


def can_encode(text: str, encoding: str | None) -> bool:
    try:
        text.encode(encoding or "ascii")
    except (UnicodeEncodeError, LookupError):
        return False
    return True
