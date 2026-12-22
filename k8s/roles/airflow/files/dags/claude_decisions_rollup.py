"""Daily Claude Code permission decisions and tool results, from observability's Loki.

One run per UTC day. `load` counts every decision and tool result with LogQL metric queries,
classifies each `user_*` decision from its session's raw events, refuses the day when the two
disagree, and replaces the day's rows in `claude.decision_daily` and
`claude.tool_result_daily`. `check` reads them back. A day Loki may already be compacting is
skipped.
"""

from datetime import date, datetime, timezone

from homelab_warehouse import claude_decisions as cd
from homelab_warehouse.airflow_dag import daily_rollup
from homelab_warehouse.warehouse import DayNotHeld, TableRows


def rows(day: date) -> TableRows:
    if not cd.in_backfill_window(day, datetime.now(timezone.utc)):
        raise DayNotHeld(
            f"Loki keeps {cd.LOKI_KEEP_DAYS} days, and the oldest may be compacting"
        )
    sessions = cd.user_sessions(cd.fetch_counts(cd.LOKI_URL, cd.USER_SESSIONS, day))
    events = cd.fetch_events(cd.LOKI_URL, sessions, day)
    decisions = cd.fetch_counts(cd.LOKI_URL, cd.DECISION_COUNTS, day)
    results = cd.fetch_counts(cd.LOKI_URL, cd.RESULT_COUNTS, day)
    return {
        cd.DECISION_TABLE: cd.decision_rows(day, decisions, events),
        cd.RESULT_TABLE: cd.result_rows(day, results),
    }


daily_rollup(
    "claude_decisions_rollup",
    cron="50 0 * * *",
    start=date(2026, 10, 20),
    tag="claude-code",
    tables={
        cd.DECISION_TABLE: cd.DECISION_COLUMNS,
        cd.RESULT_TABLE: cd.RESULT_COLUMNS,
    },
    ddl=cd.DDL,
    rows_of=rows,
    problems_of=cd.quality_problems,
)
