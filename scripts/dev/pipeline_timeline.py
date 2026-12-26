#!/usr/bin/env python3
"""Join each merged PR's stage timestamps into one row, and keep a dated snapshot of them.

Run: uv run python scripts/dev/pipeline_timeline.py [--since YYYY-MM-DD] [--out DIR] [--json]

WHY. A PR's calendar time is spread over four stores, and none of them can answer "where did
the time go" alone:

- GitHub has the issue, the PR's open and merge times, and nothing about the landing.
- The fan-out review records (`~/.local/state/fanout-review/<batch>-<saved>.json`) have each
  phase's duration and the time the record was saved, and nothing after the land phase.
- The landing ledger (`event=landing` lines under the `landing-annotation` syslog tag) has
  every land.sh attempt and its verdict, and nothing before the attempt started.
- The server autolander's journal says why it left a PR for a person, and keeps saying it
  every pass until someone lands it.

The two journal stores rotate. journald holds about ten days on daniel-box (`SystemMaxUse=1G`),
so a question asked a fortnight later finds half its inputs gone. Each run therefore appends
its rows to `<out>/<UTC date>.jsonl`, which outlives the journal. The rows of a later snapshot
supersede an earlier one's for the same PR.

The gaps each row derives, in hours, with None when a stamp is missing:

| Gap | From | To |
|---|---|---|
| `issue_to_batch` | the issue's creation | the batch's start (saved minus its phases) |
| `batch_to_pr` | the batch's start | the PR's creation |
| `pr_to_land` | the PR's creation | the first land.sh attempt's start |
| `land_to_merge` | the first attempt's start | the merge (negative: merged by hand first) |
| `merge_to_done` | the merge | the last attempt's end |

Each row also carries what a change cost to get right, and what CI cost to judge it:

- `first_ci` is the conclusion of the PR's first CI run that reached a verdict. A draft's
  `skipped` run and a `cancelled` one are not verdicts. `ci_runs` counts the runs that were.
- `ci_queue_min` is the longest any job of the final head's run waited for a runner, and
  `ci_wall_min` that run's span from the first job queued to the last done.
- `reverted_by` is the merged PR that reverted this one (`reverts` has the two forms).
- `review_findings` and `fix_rounds` come from the batch's review record.
- `ci_rerun`, `ci_rerun_outcome` and `ci_rerun_jobs` say whether the CI gate re-ran the
  PR's failed jobs, how the re-run ended and which jobs stayed red (`fanout_lib/ci_reruns.py`).

After the PR rows, the summary lists every batch in the window that ended `needs-input` or
`failed`, read from the review records whether or not it opened a PR, with the `blocker` line
the agent stopped on.

The summary prints the first-time-green rate, the share reverted with each pair listed,
and the CI queue and wall medians. The pairs are listed because a planned drill's revert
counts too, so a person judges which were failures. A fix that lands as a new PR without
reverting is not counted; nothing reliable links it to the PR it fixes.

Each row's `landings` lists every land.sh attempt on the PR with its verdict and seconds, and
`failed_landing_s` sums the attempts that ended `pr-ci-red`, `merge-conflict`,
`deploy-failed` or `refused` (`FAILED_VERDICTS`). The summary prints the landings for each PR
and the share of all landing time those failed attempts took.

It also prints the CI re-run count, how many re-runs passed and the jobs that failed their
re-run, which tracks the flake rate. A flake that passed leaves no job name in the record.

`pr_to_land` is the idle gap a person or a hold accounts for, and `held_by` names the
autolander's reason when it gave one. The autolander rules on daniel-server batches and on the
`claude` user's, so `held_by` is always empty for a PR of the operator's from daniel-box.

The summary also prints the share of the window with N fan-out batches live. A long
`issue_to_batch` while that share sits at 0 or 1 means the launches, not the slots, are what
an issue waits on.

Each user keeps its own review records on each host. A run always copies the `claude` user's,
from each host in `fanout_lib.account.AGENT_HOSTS`, with a read-only rsync into
`<out>/reviews-claude@<host>/`, and joins the copies. The operator's records on another host are
joined only when `--pull-reviews daniel-server` names it. When a pull fails the run warns and
joins the copy the last pull left, so a server down for maintenance costs no snapshot.

`waited_h` maps each reason a person had to clear (`lander-surface`, `operator-step`,
`findings-remain`, `needs-input`) to the hours the PR waited on it before it merged. The lander
stamps each wait's start and end into `~/.local/state/fanout-server-lander/operator-waits.json`
(`fanout_lib/operator_waits.py`). A wait still open at the merge ends there. A PR the lander
never saw held has an empty `waited_h`.

`homelab-claude-pipeline-timeline.timer` on daniel-box runs this daily with `--days 3
--pull-reviews daniel-server`, so the journal halves are copied out before they rotate. A
three-day window covers a missed day.
"""

import json
import re
import shlex
import statistics
import subprocess
import sys as _sys
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path


from deploy_tools.land_lib.outcome import Verdict
from dev.ci_slot_cost import JobTimes, job_times, read_jobs
from dev.fanout_lib import operator_waits
from dev.fanout_lib.account import AGENT, AGENT_HOSTS
from dev.fanout_lib.ci_reruns import NO_RERUN, rerun_fields, rerun_line
from dev.fanout_lib.review.api import RECORD_NAME, SAVED_FORMAT
from dev.fanout_lib.stops import load_stops, stop_lines
from lib.cli_help import ArgumentParser, answer_help
from lib.gh import gh_json
from lib.ssh import ssh_command

from lib import host_modules
from ci_verdict import WorkflowRun

REVIEW_DIR = Path.home() / ".local" / "state" / "fanout-review"
OUT_DIR = Path.home() / ".local" / "state" / "pipeline-timeline"
WAITS_FILE = (
    Path.home()
    / ".local"
    / "state"
    / "fanout-server-lander"
    / operator_waits.STAMPS_FILE
)
# Where a host keeps its review records, relative to its home, as rsync names it.
REMOTE_REVIEWS = ".local/state/fanout-review/"
PULL_TIMEOUT_S = 120
LEDGER_TAG = "landing-annotation"
LANDER_UNITS = (
    "homelab-claude-fanout-server-lander.service",
    "claude-fanout-server-lander.service",
)
# How far before --since an issue may have been filed and still be joined to a PR after it.
ISSUE_LOOKBACK = timedelta(days=21)
GAPS = ("issue_to_batch", "batch_to_pr", "pr_to_land", "land_to_merge", "merge_to_done")

_JOURNAL_LINE = re.compile(r"^(?P<ts>\d+(?:\.\d+)?) \S+ \S+: (?P<msg>.*)$")
_FIELD = re.compile(r'(\w+)=("[^"]*"|\S*)')
_HOLD = re.compile(r"#(?P<pr>\d+) batch \S+ ineligible, (?P<why>[^:(]*)")
_PR_URL = re.compile(r"/pull/(\d+)$")
_REVERTS = re.compile(r"(?im)^Reverts \S*#(\d+)\s*$")
_REVERT_TITLE = re.compile(r"^Revert\b")
_PR_REF = re.compile(r"#(\d+)\b")
CI_WORKFLOW = "ci.yml"
# Parallel jobs-API readers; 8 keeps a run inside the token's 5000/h with room to spare.
JOB_READERS = 8
# The conclusions that judged the head. `skipped` (a draft) and `cancelled` judged nothing.
_CI_VERDICTS = frozenset({"success", "failure", "timed_out", "startup_failure"})
# The landing verdicts whose attempt the PR had to repeat; their time is the failed-landing cost.
FAILED_VERDICTS = frozenset(
    {Verdict.PR_CI_RED, Verdict.MERGE_CONFLICT, Verdict.DEPLOY_FAILED, Verdict.REFUSED}
)


def _journal(lines: Iterable[str]) -> Iterator[tuple[float, str]]:
    """Yield (epoch seconds, message) for each `journalctl -o short-unix` line that parses."""
    for line in lines:
        m = _JOURNAL_LINE.match(line.rstrip("\n"))
        if m:
            yield float(m["ts"]), m["msg"]


def parse_landings(lines: Iterable[str]) -> dict[int, dict]:
    """Every land.sh attempt per PR: first start, last end, and each attempt's verdict and seconds.

    The ledger line is written when an attempt ends and carries its `total`, so an attempt's
    start is its journal time minus that. A line with no PR number (`pr=unknown`) is dropped.
    """
    out: dict[int, dict] = {}
    for ts, msg in _journal(lines):
        if not msg.startswith("event=landing "):
            continue
        fields = {k: v.strip('"') for k, v in _FIELD.findall(msg)}
        if not fields.get("pr", "").isdigit():
            continue
        start = ts - float(fields.get("total") or 0)
        row = out.setdefault(
            int(fields["pr"]),
            {"land_start": start, "land_end": ts, "landings": []},
        )
        row["land_start"] = min(row["land_start"], start)
        row["land_end"] = max(row["land_end"], ts)
        row["landings"].append(
            {"verdict": fields.get("verdict", ""), "seconds": ts - start}
        )
    return out


def failed_seconds(landings: list[dict]) -> float:
    """The seconds a PR's landings spent in attempts that ended in `FAILED_VERDICTS`."""
    return sum(x["seconds"] for x in landings if x["verdict"] in FAILED_VERDICTS)


def parse_holds(lines: Iterable[str]) -> dict[int, dict]:
    """The autolander's longest-held reason per PR, with how long it repeated that reason.

    The lander prints one line per PR per pass, so the span from a reason's first line to
    its last is how long that reason held the PR.
    """
    spans: dict[tuple[int, str], list[float]] = {}
    for ts, msg in _journal(lines):
        m = _HOLD.search(msg)
        if not m:
            continue
        span = spans.setdefault((int(m["pr"]), m["why"].strip()), [ts, ts])
        span[0], span[1] = min(span[0], ts), max(span[1], ts)
    out: dict[int, dict] = {}
    for (pr, why), (first, last) in spans.items():
        hours = (last - first) / 3600
        if pr not in out or hours > out[pr]["held_h"]:
            out[pr] = {"held_by": why, "held_h": round(hours, 2)}
    return out


def load_reviews(directory: Path) -> dict[int, dict]:
    """Each PR's fan-out batch: its issue, its start time and its phase durations in minutes.

    The batch id leads with the issue number. The file name carries the time the record was
    saved, which is after its last phase, so the batch's start is that time minus the phase
    durations. A record that names no PR, or does not parse, is skipped; the latest record
    for a PR wins.
    """
    out: dict[int, dict] = {}
    for path in sorted(directory.glob("*.json")):
        name = RECORD_NAME.match(path.name)
        if not name:
            continue
        try:
            record = json.loads(path.read_text())
        except OSError, ValueError:
            continue
        pr = _PR_URL.search(str(record.get("pr") or ""))
        if not pr:
            continue
        saved = datetime.strptime(name["saved"], SAVED_FORMAT).replace(tzinfo=UTC)
        phases = {
            k: v
            for k, v in (record.get("durations") or {}).items()
            if isinstance(v, (int, float))
        }
        findings = record.get("findings")
        out[int(pr[1])] = {
            "issue": int(name["batch"]),
            "batch_start": saved.timestamp() - sum(phases.values()),
            "phases_min": {k: round(v / 60, 1) for k, v in phases.items()},
            "review_findings": len(findings) if isinstance(findings, list) else None,
            "fix_rounds": sum(1 for k in ("fix", "ci-fix") if k in phases),
            **rerun_fields(record),
        }
    return out


def ci_by_branch(runs: list[WorkflowRun]) -> dict[str, dict]:
    """Per head branch: the first verdict's conclusion, the verdict count, the newest run.

    `runs` are the CI workflow's runs. The newest run is the one the final head's queue time
    is read from.
    """
    out: dict[str, dict] = {}
    for run in sorted(runs, key=lambda r: r.created_at):
        row = out.setdefault(
            run.head_branch, {"first_ci": None, "ci_runs": 0, "last_run": None}
        )
        row["last_run"] = run.id
        if run.conclusion in _CI_VERDICTS:
            row["ci_runs"] += 1
            row["first_ci"] = row["first_ci"] or run.conclusion
    return out


def read_job_times(run_id: int) -> JobTimes:
    """`job_times` for one CI run, read from the Actions jobs API."""
    return job_times(read_jobs(run_id, gh_json))


def reverts(prs: list[dict]) -> dict[int, int]:
    """Each reverted PR's number, mapped to the merged PR that reverted it.

    GitHub's revert button writes `Reverts <repo>#<n>` in the body. A revert written by hand,
    as most here are, has a title starting `Revert` and names its target as the first
    `#<n>` in the title, else in the body. A planned drill's revert counts too, so the summary lists every pair for a
    person to judge rather than calling the count a failure rate on its own.
    """
    out: dict[int, int] = {}
    for pr in prs:
        body = str(pr.get("body") or "")
        targets = [int(m[1]) for m in _REVERTS.finditer(body)]
        if not targets and _REVERT_TITLE.match(str(pr.get("title") or "")):
            refs = _PR_REF.findall(str(pr.get("title") or "")) or _PR_REF.findall(body)
            targets = [int(r) for r in refs if int(r) != pr["number"]][:1]
        for target in targets:
            out.setdefault(target, pr["number"])
    return out


def _epoch(iso: str | None) -> float | None:
    return datetime.fromisoformat(iso).timestamp() if iso else None


def _gap(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else round((b - a) / 3600, 2)


def waited_hours(stamps: list[dict], merged: float | None) -> dict[str, float]:
    """Hours one PR waited on each reason, from its stamps.

    A stamp still open ends at the merge, and a stamp is clipped to it, because the lander
    can see a merged PR for one more pass. A stamp that never reaches an end counts for nothing.
    """
    out: dict[str, float] = {}
    for s in stamps:
        end = s.get("until", merged)
        if end is not None and merged is not None:
            end = min(end, merged)
        if end is None or end <= s["since"]:
            continue
        out[s["reason"]] = round(
            out.get(s["reason"], 0.0) + (end - s["since"]) / 3600, 2
        )
    return out


def join(
    prs: list[dict],
    issues: list[dict],
    landings: dict[int, dict],
    holds: dict[int, dict],
    reviews: dict[int, dict],
    ci: dict[str, dict] | None = None,
    jobs: dict[int, JobTimes] | None = None,
    waits: list[dict] | None = None,
) -> list[dict]:
    """One row per merged PR, with every stamp found and the gaps between them.

    Args:
        ci: `ci_by_branch`'s table; None leaves the CI fields empty.
        jobs: `job_times` per CI run id; None leaves the queue fields empty.
        waits: the lander's operator-wait stamps; None leaves `waited_h` empty.
    """
    created = {i["number"]: _epoch(i["createdAt"]) for i in issues}
    reverted = reverts(prs)
    stamped: dict[int, list[dict]] = {}
    for stamp in waits or []:
        stamped.setdefault(stamp["pr"], []).append(stamp)
    rows = []
    for pr in prs:
        n = pr["number"]
        review = reviews.get(n, {})
        landing = landings.get(n, {})
        runs = (ci or {}).get(str(pr.get("headRefName")), {})
        last_run = runs.get("last_run")
        times = jobs.get(last_run, JobTimes()) if jobs and last_run else JobTimes()
        merged_at = _epoch(pr["mergedAt"])
        stamps = {
            "issue_created": created.get(review.get("issue")),
            "batch_start": review.get("batch_start"),
            "pr_created": _epoch(pr["createdAt"]),
            "land_start": landing.get("land_start"),
            "merged": _epoch(pr["mergedAt"]),
            "land_end": landing.get("land_end"),
        }
        rows.append(
            {
                "pr": n,
                "title": pr["title"],
                "issue": review.get("issue"),
                **stamps,
                "issue_to_batch": _gap(stamps["issue_created"], stamps["batch_start"]),
                "batch_to_pr": _gap(stamps["batch_start"], stamps["pr_created"]),
                "pr_to_land": _gap(stamps["pr_created"], stamps["land_start"]),
                "land_to_merge": _gap(stamps["land_start"], stamps["merged"]),
                "merge_to_done": _gap(stamps["merged"], stamps["land_end"]),
                "landings": landing.get("landings", []),
                "failed_landing_s": failed_seconds(landing.get("landings", [])),
                "phases_min": review.get("phases_min", {}),
                **holds.get(n, {"held_by": "", "held_h": None}),
                "first_ci": runs.get("first_ci"),
                "ci_runs": runs.get("ci_runs", 0),
                "ci_queue_min": times.ci_queue_min,
                "ci_wall_min": times.ci_wall_min,
                "reverted_by": reverted.get(n),
                "review_findings": review.get("review_findings"),
                "fix_rounds": review.get("fix_rounds"),
                **{k: review.get(k, v) for k, v in NO_RERUN.items()},
                "waited_h": waited_hours(stamped.get(n, []), merged_at),
            }
        )
    return rows


def _median_p90(values: list[float]) -> str:
    if not values:
        return "-"
    values = sorted(values)
    p90 = values[min(len(values) - 1, int(len(values) * 0.9))]
    return f"median {statistics.median(values):.1f}, p90 {p90:.1f}"


def rates(rows: list[dict]) -> list[str]:
    """The first-time-green and change-failure rates, and the CI queue and wall times."""
    judged = [r for r in rows if r["first_ci"]]
    green = sum(1 for r in judged if r["first_ci"] == "success")
    failed = sum(1 for r in rows if r["reverted_by"])
    lines = [
        f"first-time green: {green} of {len(judged)} judged"
        + (f" ({green / len(judged):.0%})" if judged else ""),
        f"reverted: {failed} of {len(rows)}"
        + (f" ({failed / len(rows):.1%})" if rows else "")
        + "".join(
            f", #{r['pr']} by #{r['reverted_by']}" for r in rows if r["reverted_by"]
        ),
        "CI queue min (slowest job, final head): "
        + _median_p90(
            [r["ci_queue_min"] for r in rows if r["ci_queue_min"] is not None]
        ),
        "CI wall min (final head): "
        + _median_p90([r["ci_wall_min"] for r in rows if r["ci_wall_min"] is not None]),
    ]
    return lines


def landing_lines(rows: list[dict]) -> list[str]:
    """Landings for each PR that had one, and the share of landing time failed landings took."""
    counts = [len(r["landings"]) for r in rows if r["landings"]]
    total = sum(x["seconds"] for r in rows for x in r["landings"])
    failed = sum(r["failed_landing_s"] for r in rows)
    return [
        f"landings: {sum(counts)} over {len(counts)} PRs, per PR "
        + _median_p90([float(c) for c in counts]),
        f"failed landing time: {failed / 3600:.1f}h of {total / 3600:.1f}h"
        + (f" ({failed / total:.0%})" if total else ""),
    ]


def concurrency(rows: list[dict]) -> dict[int, float]:
    """The share of the span from the first batch start to the last end with N batches live.

    A batch is live from its start to its last landing's end, or to the merge when it has no
    landing. A row with no batch is not a fan-out PR and is left out.
    """
    events = []
    for r in rows:
        end = r["land_end"] or r["merged"]
        if r["batch_start"] is None or end is None:
            continue
        events += [(r["batch_start"], 1), (end, -1)]
    if not events:
        return {}
    events.sort()
    spent: dict[int, float] = {}
    live, prev = 0, events[0][0]
    for t, step in events:
        spent[live] = spent.get(live, 0.0) + t - prev
        live, prev = live + step, t
    total = sum(spent.values()) or 1.0
    return {n: spent[n] / total for n in sorted(spent)}


def summarize(rows: list[dict]) -> str:
    """Median, p90 and count per gap, then the ten PRs with the longest idle gap."""
    lines = [f"{len(rows)} merged PRs", "gap              n   median_h   p90_h"]
    for gap in GAPS:
        values = sorted(r[gap] for r in rows if r[gap] is not None)
        if not values:
            lines.append(f"{gap:15} {0:3}          -       -")
            continue
        p90 = values[min(len(values) - 1, int(len(values) * 0.9))]
        lines.append(
            f"{gap:15} {len(values):3} {statistics.median(values):10.2f} {p90:7.2f}"
        )
    lines.extend(rates(rows))
    lines.extend(landing_lines(rows))
    lines.append(rerun_line(rows))
    waited: dict[str, list[float]] = {}
    for r in rows:
        for reason, hours in (r.get("waited_h") or {}).items():
            waited.setdefault(reason, []).append(hours)
    if waited:
        lines.append(
            "waited on a person: "
            + ", ".join(
                f"{reason} {sum(h):.1f}h over {len(h)} PRs"
                for reason, h in sorted(waited.items())
            )
        )
    shares = concurrency(rows)
    lines.append(
        "share of time with N batches live: "
        + ", ".join(f"{n}={share:.0%}" for n, share in shares.items())
    )
    idle = sorted(
        (r for r in rows if r["pr_to_land"] is not None),
        key=lambda r: r["pr_to_land"],
        reverse=True,
    )[:10]
    lines.append("longest pr_to_land:")
    lines.extend(
        f"  #{r['pr']} {r['pr_to_land']:.1f}h {r['held_by'] or '-'} | {r['title'][:60]}"
        for r in idle
    )
    return "\n".join(lines)


def _objects(value: object) -> list[dict]:
    """The JSON objects of a `gh --json` list; anything else is no rows."""
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _journal_lines(*selector: str, since: str) -> list[str]:
    done = subprocess.run(
        ["journalctl", *selector, "--since", since, "-o", "short-unix", "--no-pager"],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.splitlines()


def lander_journal(since: str) -> list[str]:
    """The server-batch ruling timer's journal lines since `since`, under each of `LANDER_UNITS`."""
    return _journal_lines(*(f"--unit={unit}" for unit in LANDER_UNITS), since=since)


def pulled_reviews(logins: Iterable[str], out: Path) -> list[Path]:
    """The copy under `out` of the review records at each of `logins`, pulled again first.

    A failed pull prints a warning, and the copy the last pull left still counts.
    """
    copies = []
    for login in logins:
        copy = out / f"reviews-{login}"
        if failed := pull_reviews(login, copy):
            print(f"warning: {login} reviews not pulled: {failed}", file=_sys.stderr)
        copies.append(copy)
    return copies


def pull_reviews(login: str, dest: Path) -> str:
    """Copy the review records at `login` into `dest` with a read-only rsync; "" or why it failed.

    One ssh connection a run, because `ufw limit ssh` rejects 6 in 30 seconds. rsync only
    reads the host; `dest` keeps the last good copy when the pull fails.
    """
    dest.mkdir(parents=True, exist_ok=True)
    cmd = [
        "rsync", "-a", "--include=*.json", "--exclude=*",
        "-e", shlex.join(ssh_command()),
        f"{login}:{REMOTE_REVIEWS}", f"{dest}/",
    ]  # fmt: skip
    try:
        done = subprocess.run(
            cmd, capture_output=True, text=True, timeout=PULL_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    return (
        "" if done.returncode == 0 else f"exit {done.returncode}: {done.stderr.strip()}"
    )


def build_parser() -> ArgumentParser:
    """The flag parser."""
    parser = ArgumentParser(description="Join merged PRs' stage timestamps")
    default_since = (datetime.now(UTC) - timedelta(days=7)).date().isoformat()
    parser.add_argument(
        "--since", default=default_since, help="merged on or after (UTC)"
    )
    parser.add_argument(
        "--days",
        type=int,
        help="merged in the last N days (UTC); instead of --since, for a unit that cannot compute a date",
    )
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="snapshot directory")
    parser.add_argument(
        "--review-dir",
        type=Path,
        action="append",
        help=f"fan-out review records, once per host's copy (default {REVIEW_DIR})",
    )
    parser.add_argument(
        "--pull-reviews",
        metavar="HOST",
        help="rsync HOST's review records into <out>/reviews-<HOST>/ first, and join that copy too",
    )
    parser.add_argument(
        "--waits-file",
        type=Path,
        default=WAITS_FILE,
        help="the lander's operator-wait stamps (default %(default)s)",
    )
    parser.add_argument(
        "--json", action="store_true", help="print the rows, not the summary"
    )
    parser.add_argument(
        "--no-ci-jobs",
        action="store_true",
        help="skip the one jobs call per PR that the queue times need",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    answer_help(__doc__, argv)
    args = build_parser().parse_args(argv)
    if args.days is not None:
        args.since = (datetime.now(UTC) - timedelta(days=args.days)).date().isoformat()

    since = datetime.fromisoformat(args.since).replace(tzinfo=UTC)
    prs = _objects(gh_json(
        "pr", "list", "--state", "merged", "--limit", "1000",
        "--search", f"merged:>={args.since}",
        "--json", "number,title,createdAt,mergedAt,headRefName,body",
    ))  # fmt: skip
    ci = ci_by_branch([WorkflowRun.parse(run) for run in _objects(gh_json(
        "run", "list", "--workflow", CI_WORKFLOW, "--event", "pull_request",
        "--limit", "5000", "--created", f">={(since - ISSUE_LOOKBACK).date().isoformat()}",
        "--json", "databaseId,headBranch,conclusion,createdAt",
    ))])  # fmt: skip
    jobs: dict[int, JobTimes] = {}
    if not args.no_ci_jobs:
        wanted = {
            ci[b]["last_run"]
            for b in {str(p.get("headRefName")) for p in prs}
            if b in ci
        }
        with ThreadPoolExecutor(max_workers=JOB_READERS) as pool:
            ids = sorted(r for r in wanted if r)
            for run_id, times in zip(ids, pool.map(read_job_times, ids), strict=True):
                jobs[run_id] = times
    issues = _objects(gh_json(
        "issue", "list", "--state", "all", "--limit", "2000",
        "--search", f"created:>={(since - ISSUE_LOOKBACK).date().isoformat()}",
        "--json", "number,createdAt",
    ))  # fmt: skip
    landings = parse_landings(_journal_lines("-t", LEDGER_TAG, since=args.since))
    holds = parse_holds(lander_journal(args.since))
    directories = list(args.review_dir or [REVIEW_DIR])
    logins = [AGENT.login(host) for host in AGENT_HOSTS]
    if args.pull_reviews:
        logins.append(args.pull_reviews)
    directories += pulled_reviews(logins, args.out)
    reviews: dict[int, dict] = {}
    stops: list[dict] = []
    for directory in directories:
        reviews |= load_reviews(directory)
        stops += load_stops(directory, since)
    waits = operator_waits.read_stamps(args.waits_file)
    rows = join(prs, issues, landings, holds, reviews, ci, jobs, waits)

    args.out.mkdir(parents=True, exist_ok=True)
    snapshot = args.out / f"{datetime.now(UTC).date().isoformat()}.jsonl"
    with snapshot.open("a") as fh:
        fh.writelines(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    if args.json:
        print(json.dumps(rows))
    else:
        print("\n".join([summarize(rows), *stop_lines(stops)]))
    return 0


if __name__ == "__main__":
    _sys.exit(main())
