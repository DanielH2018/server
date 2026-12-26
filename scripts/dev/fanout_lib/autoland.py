"""Say who each finished fan-out batch's open PR waits on. It lands nothing.

WHY. A daniel-server batch, and a batch of the agent user on either host, lands its own PR when
its review pipeline can (`review/review_ci.py:pipeline_lands`). A PR the pipeline did not land waits for the session that
coordinates the batch, which runs `land.sh`. This command runs on daniel-box from
`homelab-claude-fanout-server-lander.timer`, judges each such PR and prints one line for it, and
`place status` reads those lines back through `lander_read.py`. The unit, this subcommand and the
state directory keep the name they had when the command also landed PRs: the unit ships in a host
package and the code in the checkout, so a rename would fail each pass between the two.

THE RULE has two halves, both in `problems`. The review record the batch
wrote (`~/.local/state/fanout-review/<batch>-<stamp>.json`, read in ONE ssh call per login in
`LOGINS` because `ufw limit ssh` rejects 6 connections in 30 seconds) must show a batch that was reviewed, ended
`pr`, passed its CI gate, and left no finding. A `--no-review` batch writes no record, so no pass
names it. The PR read from GitHub must then still be the one the record reviewed: open, on
the batch's own branch, at the head the record names, with no operator step in its body. A PR
that passes both halves is its coordinator's to land with no further check.

THE WAITING GAUGE. A pass also writes what waits on a person (`operator_waits.py`).

THE WORKTREE SWEEP. Nothing else cleans a landed batch's worktree unless an operator
runs `place clean`, so a pass also runs `clean.sweep_runs` over this user's open run manifests,
at most every `CLEAN_INTERVAL_S`. Its legs log lines and never change the exit status.

THE COORDINATOR CHECK. Each pass ends with `coordinators.report`, which pages the operator
for a coordinator project whose session is gone while a batch waits on it. It logs a line per
change and never changes the exit status either.

DECIDED: a login that cannot be read is a logged line and exit 0, not a failure, because a host is
off for reboots and maintenance. A failed GitHub read exits 1, because it means this host's own
credentials broke.
"""

import json
import re
import subprocess
import sys as _sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path


from dev.findings_lib.boundaries import FindingsTools
from dev.findings_lib.gh_calls import load_issues
from dev.findings_lib.issue_model import Issue
from dev.fanout_lib import coordinators, operator_hold, operator_waits, own_surface
from dev.fanout_lib.account import AGENT, AGENT_HOSTS
from dev.fanout_lib.clean import sweep_runs
from dev.fanout_lib.lander_read import ELIGIBLE, INELIGIBLE
from dev.fanout_lib.launch_gates import LOCAL_HOST, live_batch_cap
from dev.fanout_lib.status import held_batches
from dev.fanout_lib.target import SERVER
from dev.fanout_lib.transport import Tools
from lib.cli_help import ArgumentParser
from lib.gh import gh

SERVER_HOST = "daniel-server"
# Where the batches this command judges leave their records.
LOGINS = (SERVER_HOST, *(AGENT.login(host) for host in AGENT_HOSTS))
# Records older than this are not read. A PR that waited longer than two days has a reason.
RECORD_WINDOW_S = 48 * 3600
READ_TIMEOUT_S = 30.0
GH_TIMEOUT_S = 60.0
STATE_DIR = Path.home() / ".local" / "state" / "fanout-server-lander"
CLEAN_STAMP = "clean-sweep.stamp"
CLEAN_INTERVAL_S = 6 * 3600
PR_FIELDS = (
    "number,headRefName,headRefOid,baseRefName,body,author,files,isCrossRepository"
)

# Runs at each login with `python3 -I -`, so nothing needs shell quoting.
READER = f"""\
import json, pathlib, time
d = pathlib.Path.home() / ".local" / "state" / "fanout-review"
cut = time.time() - {RECORD_WINDOW_S}
out = []
for p in sorted(d.glob("*.json")):
    try:
        if p.stat().st_mtime < cut:
            continue
        r = json.loads(p.read_text())
    except (OSError, ValueError):
        continue
    if not isinstance(r, dict):
        continue
    out.append({{
        "file": p.name,
        "batch": r.get("batch"),
        "pr": r.get("pr"),
        "outcome": r.get("outcome"),
        "review_error": r.get("review_error"),
        "reviewed": "review" in (r.get("costs") or {{}}),
        "ci_gate": r.get("ci_gate"),
        "remaining": len(r.get("remaining") or []),
        "head": r.get("head"),
        "operator_ask": r.get("operator_ask") or "",
    }})
print(json.dumps(out))
"""


@dataclass
class Boundaries:
    """Every process boundary this command crosses, so a test replaces one field.

    Attributes:
        tools: the fan-out transport; `tools.run` is the one ssh call to each login.
        logins: where the review records are read.
        open_prs: the open PRs of the repo, as `gh pr list --json PR_FIELDS` decodes them.
        local_records: this user's own recent review records on daniel-box, for the waiting gauge.
        clock: the epoch second now.
        testpaths_only: whether the PR at this head changes `pyproject.toml` only in `testpaths`.
        clean: clean every landed batch's worktree, given the branches of the open PRs.
    """

    tools: Tools = field(default_factory=Tools)
    logins: Sequence[str] = LOGINS
    open_prs: Callable[[], list[dict]] = lambda: read_open_prs()
    local_records: Callable[[], list[dict]] = lambda: operator_waits.read_local_records(
        READER
    )
    open_issues: Callable[[], list[Issue]] = lambda: read_open_issues()
    clock: Callable[[], float] = time.time
    testpaths_only: Callable[[str], bool] = lambda head: (
        own_surface.live_testpaths_only(head)
    )
    clean: Callable[[Tools, frozenset[str], Callable[[str], None]], None] = (
        lambda tools, open_branches, out: sweep_runs(tools, open_branches, out)
    )

    def judge(self, rec: dict, pr: dict) -> str:
        """`problems` with this boundary's diff read."""
        return problems(rec, pr, self.testpaths_only)


def read_open_prs() -> list[dict]:
    """Every open PR of the repo with the fields `problems` reads; raises on a failed read."""
    out = gh(
        "pr", "list", "--repo", SERVER, "--state", "open", "--limit", "200",
        "--json", PR_FIELDS, timeout=GH_TIMEOUT_S,
    )  # fmt: skip
    data = json.loads(out.stdout)
    if not isinstance(data, list):
        raise ValueError("gh pr list did not print a list")
    return [p for p in data if isinstance(p, dict)]


def read_open_issues() -> list[Issue]:
    """Every open register issue as `findings.py` loads it, for the queue gauge; raises on a failed read."""
    return load_issues(FindingsTools())


def newest_per_pr(records: Sequence[dict]) -> dict[int, dict]:
    """The newest record for each PR number, by the stamp in its file name."""
    newest: dict[int, dict] = {}
    for rec in records:
        match = re.search(r"/pull/(\d+)\s*$", str(rec.get("pr") or ""))
        if not match:
            continue
        number = int(match.group(1))
        stamp = str(rec.get("file") or "").rsplit("-", 1)[-1]
        old = newest.get(number)
        if old is None or stamp >= str(old.get("file") or "").rsplit("-", 1)[-1]:
            newest[number] = rec
    return newest


def problems(
    rec: dict,
    pr: dict,
    pyproject_ok: Callable[[str], bool] = own_surface.never,
) -> str:
    """Why this PR needs more than a `land.sh` run, or "" when it needs only that.

    The first reason wins, except that a PR that waits on the operator says so first
    (`operator_hold.first`). A batch that did not end `pr` keeps its outcome as the reason,
    because the gauge counts a daniel-box batch by it (`operator_waits.counted_reason`).

    `rec` is the batch's review record, `pr` the PR as GitHub reads it now. `pyproject_ok`
    answers `Boundaries.testpaths_only`. The default holds every PR that touches
    `pyproject.toml`.
    """
    if rec.get("outcome") != "pr":
        return f"the batch ended '{rec.get('outcome')}', not 'pr'"
    ask = str(rec.get("operator_ask") or "")
    unfit = _record_problem(rec, pr)
    if unfit:
        body = pr.get("body")
        waits = operator_hold.hold(body if isinstance(body, str) else None, ask)
        return operator_hold.first(waits, unfit)
    # Before the CI gate: a PR this rule holds stays a draft with no CI gate (`person_lands`).
    held = own_surface.pr_problems(pr, str(rec.get("batch")), pyproject_ok, ask)
    if held:
        return held
    if not str(rec.get("ci_gate") or "").startswith("passed"):
        return f"the CI gate did not pass ({rec.get('ci_gate') or 'it did not run'})"
    return ""


def _record_problem(rec: dict, pr: dict) -> str:
    """Why the review record does not vouch for the PR's head, or "" when it does."""
    if not rec.get("reviewed") or rec.get("review_error"):
        return f"the review did not complete ({rec.get('review_error') or 'no review phase'})"
    if rec.get("remaining"):
        return f"{rec['remaining']} findings remain after the fix round"
    reviewed = str(rec.get("head") or "")
    if not reviewed:
        return "the record names no reviewed head (written before the field existed)"
    head = str(pr.get("headRefOid") or "")
    if head != reviewed:
        return f"the head moved since the review ({reviewed[:8]} -> {head[:8]})"
    return ""


def read_records(
    tools: Tools, login: str, out: Callable[[str], None]
) -> list[dict] | None:
    """The recent review records at `login`, or None having printed why they were not read."""
    try:
        proc = tools.run(login, "python3 -I -", READ_TIMEOUT_S, READER)
        if proc.returncode != 0:
            raise OSError(f"exit {proc.returncode}: {tail(proc.stderr)}")
        records = json.loads(proc.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        out(f"{login} records unreadable, its PRs not judged: {tail(str(exc))}")
        return None
    return (
        [r for r in records if isinstance(r, dict)] if isinstance(records, list) else []
    )


def tail(text: str) -> str:
    return " ".join(text.split())[-300:]


def run(
    b: Boundaries,
    state: Path = STATE_DIR,
    dry_run: bool = False,
    out: Callable[[str], None] = print,
    gauge: Path | None = None,
) -> tuple[int, dict[str, str] | None]:
    """One pass: read, then judge every candidate PR and print one line for each.

    Returns the exit code, 0 or 1 when GitHub could not be read, and the rulings: PR number to
    why it is ineligible, "" for an eligible one, or None when GitHub or every login could not
    be read. With `gauge`, a pass that read every source also writes the waiting gauge there
    (`fanout_lib/operator_waits.py`). A dry run writes nothing and sweeps nothing.
    """
    read = [read_records(b.tools, login, out) for login in b.logins]
    records = [rec for recs in read if recs is not None for rec in recs]
    if all(recs is None for recs in read):
        return 0, None
    try:
        prs = {int(p["number"]): p for p in b.open_prs()}
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        out(f"GitHub unreadable, nothing judged: {tail(str(exc))}")
        return 1, None
    newest = newest_per_pr(records)
    candidates = {n: r for n, r in newest.items() if n in prs}
    out(f"{len(newest)} PRs in the last records, {len(candidates)} still open")
    ruled = {str(n): b.judge(r, prs[n]) for n, r in sorted(candidates.items())}
    for number, why in ruled.items():
        ruling = f"{INELIGIBLE}{why}" if why else ELIGIBLE
        out(f"#{number} batch {candidates[int(number)].get('batch')}: {ruling}")
    if dry_run:
        return 0, ruled
    if gauge is not None and None not in read:
        write_waits(b, candidates, prs, gauge, out, state / operator_waits.STAMPS_FILE)
    clean_landed(b, state, prs, out)
    return 0, ruled


def clean_landed(
    b: Boundaries, state: Path, prs: dict[int, dict], out: Callable[[str], None]
) -> None:
    """Run the worktree sweep (`clean.sweep_runs`) when the last one is `CLEAN_INTERVAL_S` old.

    The stamp is written before the sweep, so a sweep that dies is not retried every pass.
    A stamp that cannot be read reads as no stamp, and one that cannot be written skips the
    sweep with a line: a sweep with no stamp behind it would run every ten minutes.
    """
    stamp = state / CLEAN_STAMP
    now = b.clock()
    try:
        last = float(stamp.read_text())
    except OSError, ValueError:
        last = 0.0
    if now - last < CLEAN_INTERVAL_S:
        return
    try:
        state.mkdir(parents=True, exist_ok=True)
        stamp.write_text(f"{now}\n")
    except OSError as exc:
        out(f"clean sweep skipped, stamp not written: {tail(str(exc))}")
        return
    b.clean(b.tools, frozenset(p.get("headRefName", "") for p in prs.values()), out)


def write_waits(
    b: Boundaries,
    server: dict[int, dict],
    prs: dict[int, dict],
    gauge: Path,
    out: Callable[[str], None],
    stamps: Path | None = None,
) -> None:
    """Write the gauge of what waits on a person, from this pass's reads and two local ones.

    With `stamps`, each PR held for a counted reason is also stamped there.
    """
    box = {n: r for n, r in newest_per_pr(b.local_records()).items() if n in prs}
    if stamps is not None:
        held = {
            n: reason
            for host, recs in (("box", box), ("server", server))
            for n, r in recs.items()
            if (reason := operator_waits.counted_reason(host, b.judge(r, prs[n])))
        }
        try:
            operator_waits.record_stamps(stamps, held, b.clock())
        except OSError as exc:
            out(f"operator wait stamps not written: {tail(str(exc))}")
    starts = operator_waits.waits(
        [(b.judge(r, prs[n]), r) for n, r in server.items()],
        [(b.judge(r, prs[n]), r) for n, r in box.items()],
    )
    body = operator_waits.render(starts, b.clock())
    try:
        today = time.strftime("%Y-%m-%d", time.gmtime(b.clock()))
        states = operator_waits.issue_states(b.open_issues(), today)
        capacity = {h: live_batch_cap(h) for h in (LOCAL_HOST, SERVER_HOST)}
        body += operator_waits.render_queue(states, capacity)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # The waits still stand; the queue families stay absent rather than reading zero.
        out(f"issue queue not read: {tail(str(exc))}")
    try:
        wrote = operator_waits.write(gauge, body)
    except OSError as exc:
        out(f"waiting gauge not written: {tail(str(exc))}")
        return
    if not wrote:
        out(f"waiting gauge not written: {gauge.parent} is missing")


def main(argv: list[str] | None = None) -> int:
    p = ArgumentParser(
        prog="fanout.py land-server", description=(__doc__ or "").partition("\n")[0]
    )
    p.add_argument(
        "--dry-run", action="store_true", help="judge and log, write nothing"
    )
    p.add_argument("--state-dir", type=Path, default=STATE_DIR)
    args = p.parse_args(argv)
    code, ruled = run(
        Boundaries(), args.state_dir, args.dry_run, gauge=operator_waits.TEXTFILE
    )
    # After the pass whatever it returned: the check reads this host's worktrees and manifests, so
    # it runs even when daniel-server or GitHub could not be read.
    coordinators.report(
        args.state_dir,
        dry_run=args.dry_run,
        read=lambda: coordinators.projects(
            holds=lambda batches: held_batches(batches, Tools(), ruled)
        ),
    )
    return code


if __name__ == "__main__":
    _sys.exit(main())
