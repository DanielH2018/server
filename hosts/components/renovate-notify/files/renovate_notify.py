#!/usr/bin/env python3
"""Renovate manual-action notifier — runs once per daily systemd-timer tick.

Queries the GitHub REST API (authenticated through github_rest.github_token when a token is
found, anonymous otherwise) for open Renovate PRs, classifies each (notify_logic), and posts a Discord digest ONLY
when the actionable set changes. Writes a last_run timestamp for the monitor-bridge
"Renovate Notifier — Alive" monitor.

Config from /etc/renovate-notify/config.env (KEY=VALUE): REPO, DISCORD_WEBHOOK, STATE_DIR,
GITHUB_TOKEN or GH_TOKEN (optional). Stdlib only.

Usage: renovate_notify.py [--dry-run]

Run by renovate-notify.service from renovate-notify.timer (daily), installed as
/usr/lib/homelab/renovate-notify/renovate_notify.py. `--dry-run` logs what it would post instead of
calling Discord, and persists neither the fingerprint nor the liveness marker. `-h` and
`--help` print this text.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import renovate_identity
from builder_ci_grade import read_check_pages
from ci_verdict import checks_verdict, parse_check_runs, parse_rollup
from github_rest import (
    JsonObject,
    JsonValue,
    as_int,
    as_object,
    as_object_list,
    as_str,
    github_get,
    github_token,
    text_or,
)
from host_lib import atomic_write, discord_post, log, parse_env_file
from notify_logic import (
    AUTOCLOSED_LOOKBACK_DAYS,
    CLEARED_MSG,
    DASHBOARD_UNPARSEABLE_MSG,
    PR,
    actionable,
    autoclosed_fingerprint,
    compose_message,
    dashboard_body,
    dashboard_headers_unrecognized,
    dashboard_stale,
    find_autoclosed,
    find_dashboard,
    find_dashboard_problems,
    fingerprint,
    parse_automerge,
    problems_fingerprint,
    render_autoclosed,
    render_problems,
    should_notify,
)
from pending_logic import (
    churn_fingerprint,
    churning_pending,
    parse_pending,
    pending_fingerprint,
    pending_reset_fingerprint,
    pending_section_unreadable,
    render_churning,
    render_pending,
    render_pending_reset,
    stale_pending,
    update_pending_seen,
)
from renovate_identity import RenovatePR

CONFIG = "/etc/renovate-notify/config.env"
USER_AGENT = "renovate-notify"
# A module binding, not an argument: every fetch below goes through `get`. None reads anonymously.
_token: str | None = None
DASHBOARD_STALE_MSG = (
    "Renovate looks DOWN — its Dependency Dashboard is stale or missing. The Renovate "
    "App or renovate.json may be broken, so dependency/security updates have silently "
    "stopped (the 'Renovate Notifier — Alive' monitor only watches this notifier, not "
    "Renovate itself). Check https://github.com/%s/issues"
)


MAX_OPEN_PAGES = 20


def cfg() -> dict[str, str]:
    return parse_env_file(CONFIG)


def get(path: str) -> JsonValue:
    """GET one REST path with the token `main` looked up once; see github_rest.github_get."""
    return github_get(path, _token, user_agent=USER_AGENT)


def build_pr(repo: str, pr: JsonObject) -> PR:
    """Build a PR record for one open Renovate pull, fetching its detail, CI, and dead paths.

    Args:
        repo: "owner/repo".
        pr: one entry from the pulls-list payload.

    Returns:
        The PR dataclass, with `dead_paths` populated only when the PR is conflicting.

    Raises:
        ValueError: the pull has no integer `number` or no string `head.sha`.
    """
    n = as_int(pr.get("number"), "pull number")
    detail = as_object(get("repos/%s/pulls/%d" % (repo, n)), "pull #%d" % n)
    # mergeable_state "dirty" = conflicting; mergeable False likewise. null = unknown -> not conflicting.
    conflicting = (
        detail.get("mergeable_state") == "dirty" or detail.get("mergeable") is False
    )
    sha = as_str(
        as_object(pr.get("head"), "pull #%d head" % n).get("sha"),
        "pull #%d head.sha" % n,
    )
    # A PR's CI is two disjoint sources: the Checks API and the legacy Commit Status API.
    runs = parse_check_runs(
        read_check_pages(
            lambda query: get("repos/%s/commits/%s/check-runs%s" % (repo, sha, query)),
            "check_runs",
        )
    )
    # The combined status pages its `statuses` the same way, at a default of 30 contexts.
    statuses = parse_rollup(
        read_check_pages(
            lambda query: get("repos/%s/commits/%s/status%s" % (repo, sha, query)),
            "statuses",
        )
    )
    return PR(
        number=n,
        title=text_or(pr.get("title")).strip(),
        url=text_or(pr.get("html_url")),
        automerge=parse_automerge(text_or(pr.get("body"))),
        ci=checks_verdict([*runs, *statuses]),
        conflicting=conflicting,
        created_at=text_or(pr.get("created_at")),
        dead_paths=dead_paths(repo, n, pr) if conflicting else None,
    )


def dead_paths(repo: str, n: int, pr: JsonObject) -> tuple[str, ...]:
    """The PR's changed files that no longer exist on the base branch, if ALL of them are gone.

    Only called for conflicting PRs — it is one extra API call each, and the question is
    meaningless for a PR that merges cleanly. Returns () when any changed file still exists,
    because then a rebase can genuinely resolve the conflict and the ordinary note is right.

    Fails to (), never raises: a lookup error must degrade to the existing "conflicting" note
    rather than lose the PR from the digest entirely. An unreadable answer and "nothing is
    deleted" would otherwise be indistinguishable, which is the failure shape this whole check
    exists to fix.
    """
    base_branch = pr.get("base")
    base = (
        text_or(base_branch.get("ref") if isinstance(base_branch, dict) else None)
        or "master"
    )
    try:
        files = as_object_list(
            get("repos/%s/pulls/%d/files?per_page=100" % (repo, n)), "files of #%d" % n
        )
    except Exception as exc:
        log("dead_paths: could not list files for #%d: %s" % (n, exc))
        return ()
    if not files:
        return ()
    gone = []
    for f in files:
        path = f.get("filename")
        if not isinstance(path, str) or not path:
            continue
        try:
            get("repos/%s/contents/%s?ref=%s" % (repo, path, base))
        except Exception:
            gone.append(path)
            continue
        # The file still exists on base: an ordinary conflict, resolvable by rebase.
        return ()
    return tuple(gone)


def autoclosed_candidates(repo: str, now: datetime) -> list[JsonObject]:
    """Full pull payloads for Renovate PRs autoclosed inside the lookback window.

    One search query bounded by close date, then one detail call per hit for `head.ref`, which
    search results do not carry. A page of the closed-pulls list does not cover the window:
    this repo merges about 68 PRs a day, so the 100 most recently updated closed PRs span
    about a day and a half, and an autoclose would drop out of the report while its update
    still waits. `find_autoclosed` re-applies every condition, so the query only narrows.
    """
    since = (now - timedelta(days=AUTOCLOSED_LOOKBACK_DAYS)).date().isoformat()
    query = (
        "repo:%s is:pr is:closed is:unmerged author:%s in:title autoclosed "
        "closed:>=%s" % (repo, renovate_identity.GH_AUTHOR, since)
    )
    hits = as_object(
        get("search/issues?q=%s&per_page=100" % urllib.parse.quote(query)), "search"
    )
    return [
        as_object(
            get(
                "repos/%s/pulls/%d"
                % (repo, as_int(hit.get("number"), "search hit number"))
            ),
            "autoclosed pull",
        )
        for hit in as_object_list(hits.get("items", []), "search.items")
    ]


def discord(webhook: str, content: str) -> bool:
    """Post the digest via the shared host_lib.discord_post.

    See there for the Cloudflare-1010 User-Agent + 2xx-only-success contract the dedupe
    fingerprint gates on. Failure returns False so the digest is retried on the next daily run.
    """
    return discord_post(webhook, content, "renovate-notify", log=log)


def read_state(path: str) -> str:
    try:
        with open(path) as fh:
            return fh.read().strip()
    except FileNotFoundError:
        return ""


def write_state(path: str, fp: str) -> None:
    atomic_write(path, fp)  # torn-write-safe temp+rename, see host_lib


def read_pending_seen(path: str) -> dict[str, float]:
    """The {branch: first-seen epoch} map for pending dashboard items.

    Any unreadable or malformed file degrades to an empty map, which restarts every clock at
    the current run rather than raising: a corrupt state file must delay this check, never take
    the daily digest down with it.
    """
    try:
        with open(path) as fh:
            data = json.load(fh)
    except OSError, ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: float(v) for k, v in data.items() if isinstance(v, (int, float))}


def pending_state_lost(seen_path: str, last_run_path: str) -> bool:
    """True when the dwell state is unusable on a host that has already completed a run.

    `stale_pending` treats an item with no first-seen entry as first seen now — deliberately,
    so the first run after the feature ships does not page for the whole section at once. A
    LOST state file hands it the same input, so every clock silently restarts at zero and the
    check can find nothing for up to soak + grace. This is the one signal that tells the two
    cases apart, and it needs a witness that the notifier has run here before: `last_run` is
    written on every clean non-dry run, so its absence is a genuine bootstrap.

    Reads the file itself rather than calling `read_pending_seen`, which degrades a corrupt
    file to `{}` — the same value a legitimately empty section writes. `{}` with `last_run`
    present is a healthy quiet day, never a loss.
    """
    if not os.path.exists(last_run_path):
        return False
    try:
        with open(seen_path) as fh:
            data = json.load(fh)
    except OSError, ValueError:
        return True
    return not isinstance(data, dict)


def write_pending_seen(path: str, seen: dict[str, float]) -> None:
    """Persist the first-seen map on every run that read the dashboard — NOT behind Discord delivery.

    The `last_notified` fingerprint beside it is written only on a confirmed post, because a
    failed post must be retried. This map is the opposite: it is a clock, and most runs post
    nothing. Gating it on delivery would reset every item's dwell on each quiet day and the
    check could never reach its threshold.
    """
    atomic_write(path, json.dumps(seen, sort_keys=True))


def get_open(repo: str, kind: str) -> list[JsonObject]:
    """Return every open item of `kind` ("pulls" or "issues"), paging newest first.

    One page misses the oldest items once more than 100 are open, and the oldest are the
    stuck PRs. Stops at a short page or MAX_OPEN_PAGES.
    """
    items: list[JsonObject] = []
    for page in range(1, MAX_OPEN_PAGES + 1):
        batch = as_object_list(
            get("repos/%s/%s?state=open&per_page=100&page=%d" % (repo, kind, page)),
            "open %s page %d" % (kind, page),
        )
        items += batch
        if len(batch) < 100:
            break
    return items


def renovate_issues(repo: str) -> list[JsonObject]:
    """Renovate's open issues and PRs, oldest first, in one request: the dashboard's source.

    Not a walk of every open issue: the dashboard is the oldest open item, so it sits on the
    last page, and closures between two page reads shift it onto a page already read. Only
    Renovate's own open PRs share the creator filter, and oldest-first puts the dashboard at
    the top of the one page.
    """
    return as_object_list(
        get(
            "repos/%s/issues?state=open&creator=%s&sort=created&direction=asc&per_page=100"
            % (repo, urllib.parse.quote(renovate_identity.BOT_LOGIN))
        ),
        "renovate issues",
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parses the notifier's flags, exiting non-zero on an unknown one."""
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").strip().split("\n\n")[0], allow_abbrev=False
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="log what would be posted; persist nothing",
    )
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    """Fetch open Renovate PRs and the dashboard, and post a digest on a fingerprint change.

    With `--dry-run`, logs what it would post instead of calling Discord and does not persist
    the fingerprint or the liveness marker. A fetch failure raises rather than returning
    non-zero, so the OnFailure alert unit pages on it. Otherwise always returns 0.
    """
    dry = parse_args(argv).dry_run
    c = cfg()
    repo = c["REPO"]
    # Authenticate the REST calls when a token is configured. Unauthenticated GitHub is 60 req/hr/IP,
    # and each open Renovate PR costs ~3 calls (detail + check-runs + status) on top of the two list
    # calls, so a large backlog (~19+ PRs) can exhaust the limit in one run -> the fetch 403s, main()
    # raises, the OnFailure alert unit fires a *false* page, and that day's digest is skipped. A
    # fine-grained read-only PAT lifts the ceiling to 5000/hr. No token = stay unauthenticated.
    global _token
    _token = github_token(c, subprocess.run)
    state_dir = c.get("STATE_DIR", "/var/lib/renovate-notify")
    state_file = os.path.join(state_dir, "last_notified")

    pulls = get_open(repo, "pulls")
    heads = [(RenovatePR.from_rest(p), p) for p in pulls]
    prs = [
        build_pr(repo, p)
        for head, p in heads
        if head.is_renovate or head.on_renovate_branch
    ]
    items = actionable(prs)

    # Fail-loud backstop: Renovate rewrites its Dependency Dashboard issue every run, so a
    # stale/missing dashboard means Renovate itself stopped (broken App or renovate.json) —
    # a state with NO PRs, which the digest alone would read as a healthy "backlog cleared".
    # Fold it into the fingerprint so it notifies on transition, not every daily tick.
    issues = renovate_issues(repo)
    stale = dashboard_stale(find_dashboard(issues))
    # Repository Problems get no PR and do not touch dashboard staleness. Problem strings enter the
    # fingerprint so a NEW problem re-pages.
    problems = find_dashboard_problems(issues)
    # Updates past minimumReleaseAge with no PR: the dashboard keeps updating and no Repository
    # Problem is raised, so the checks above miss them.
    body = dashboard_body(issues)
    unparseable = body is not None and (
        dashboard_headers_unrecognized(body) or pending_section_unreadable(body)
    )
    pending = parse_pending(body or "")
    now = time.time()
    seen_file = os.path.join(state_dir, "pending_seen.json")
    run_file = os.path.join(state_dir, "last_run")
    # A lost dwell file restarts every clock at zero, like first-run bootstrap; report the reset
    # instead of healthy.
    pending_reset = pending_state_lost(seen_file, run_file)
    seen = update_pending_seen(read_pending_seen(seen_file), pending, now)
    stuck_pending = stale_pending(seen, pending, now)
    # A tag re-pushed faster than its soak + grace resets the dwell forever; the branch clock is the
    # floor.
    churning = churning_pending(seen, pending, now)
    now_dt = datetime.fromtimestamp(now, timezone.utc)
    autoclosed = find_autoclosed(
        autoclosed_candidates(repo, now_dt),
        {head.head_ref for head, _ in heads},
        body or "",
        now=now_dt,
    )
    cur_fp = (
        fingerprint(items)
        + ("|dashboard-stale" if stale else "")
        + ("|dashboard-unparseable" if unparseable else "")
        + ("|problems:" + problems_fingerprint(problems) if problems else "")
        + ("|pending:" + pending_fingerprint(stuck_pending) if stuck_pending else "")
        + ("|pending-churn:" + churn_fingerprint(churning) if churning else "")
        + ("|autoclosed:" + autoclosed_fingerprint(autoclosed) if autoclosed else "")
        # Keyed on the date the clocks become usable, so one loss pages once; expect one follow-up
        # digest next day.
        + ("|pending-reset:" + pending_reset_fingerprint(now) if pending_reset else "")
    )
    prev_fp = read_state(state_file)
    notify, kind = should_notify(prev_fp, cur_fp)
    log(
        "actionable=%d dashboard_stale=%s problems=%d pending=%d stuck_pending=%d "
        "churning=%d autoclosed=%d unparseable=%s pending_reset=%s fp=%r prev=%r -> %s"
        % (
            len(items),
            stale,
            len(problems),
            len(pending),
            len(stuck_pending),
            len(churning),
            len(autoclosed),
            unparseable,
            pending_reset,
            cur_fp,
            prev_fp,
            kind,
        )
    )

    if notify:
        parts = []
        if stale:
            parts.append(DASHBOARD_STALE_MSG % repo)
        if unparseable:
            parts.append(DASHBOARD_UNPARSEABLE_MSG % repo)
        if pending_reset:
            parts.append(render_pending_reset(now, repo))
        if problems:
            parts.append(render_problems(problems))
        if stuck_pending:
            parts.append(render_pending(stuck_pending))
        if churning:
            parts.append(render_churning(churning))
        if autoclosed:
            parts.append(render_autoclosed(autoclosed))
        if parts or kind != "cleared":
            content = compose_message(parts, items)
        else:
            content = CLEARED_MSG
        if dry:
            log("--- DRY RUN, would post ---\n%s" % content)
        else:
            # Persist the dedupe fingerprint only on confirmed delivery, else retry next run.
            if discord(c.get("DISCORD_WEBHOOK", ""), content):
                write_state(state_file, cur_fp)

    if not dry:
        # Written every run regardless of delivery; a run with no dashboard parsed no items and
        # would restart every clock.
        if body is not None:
            write_pending_seen(seen_file, seen)
        # Liveness marker for monitor-bridge — only on a clean completion (a fetch
        # exception propagates and skips this, so a broken notifier goes stale). Atomic
        # (via write_state) so a torn read can't false-page Renovate Notifier — Alive.
        write_state(os.path.join(state_dir, "last_run"), str(time.time()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
