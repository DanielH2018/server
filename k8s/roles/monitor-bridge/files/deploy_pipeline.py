"""The deploy-pipeline exporter: seven gauges on the `promote` workflow's state, for Prometheus.

`promote` keeps its state in GitHub and GHCR, where nothing pages: the repository variables
DEPLOY_HOLD and PROD_DIGEST, master's green CI runs, and the `prod` and `last-good` tags. Each cycle `collect`
reads that state, and `Exposition` serves the result to observability's `deploy-pipeline`
scrape job, whose rule group pages on it:

- `homelab_deploy_hold_active` reads 1 while DEPLOY_HOLD reads anything but `none`.
- `homelab_deploy_hold_age_seconds` is the time since DEPLOY_HOLD was last written while a hold
  stands, and 0 when none does.
- `homelab_deploy_unpromoted_age_seconds` is the time since the oldest green master commit that
  `prod`'s commit does not contain went green, and 0 when there is none.
- `homelab_deploy_prod_digest_match` reads 1 when `prod`'s digest in GHCR equals PROD_DIGEST.
  While PROD_DIGEST reads `none` and no `prod` tag exists, nothing has moved `prod`, so it
  reads 1 then too.
- `homelab_deploy_reboot_window_active` reads 1 inside the weekly reboot's no-promotion window,
  where `promote.py decide` defers every promotion, so PromotionStalled stays quiet there. It
  reads no remote state, only the `WEEKLY_REBOOT_*` schedule.
- `homelab_deploy_read_timestamp_seconds` is the epoch second the cycle measured the ages to.
  No rule reads it. The deploy page reads it beside the unpromoted age, because every scrape
  until the next cycle re-reads the same body, so a scrape's own time is later than the read.
- `homelab_deploy_last_good_pushed_timestamp_seconds` is the epoch second `last-good`'s commit
  was pushed to master, from its green run's `created_at`. `promote` moves `last-good` only
  after a soak passes, and master is linear, so `last-good` contains every commit pushed
  before it. No rule reads it: the deploy page reads it to clear a landing whose soak failed.
  It has no series while `last-good` does not exist or its commit is not on the runs page.

This family serves gauges of its own beside the check verdicts. It reads no Prometheus,
so no reachability gate applies to it, and it runs after every check has run.

Per cycle it sends three GETs to api.github.com (the variables, master's green CI runs, one
compare) and three to ghcr.io (an anonymous pull token, the `prod` and `last-good` manifests). Each api.github.com
GET carries the ETag of its URL's last answer, and GitHub answers an unchanged read with a 304
that its primary rate limit does not count, so a cycle with nothing new spends no core calls.
It sends no other method, so it changes nothing even with a token that could. A read that fails, and a variable
that does not exist, export no series for the gauges they feed rather than a 0, and
DeployPipelineExporterAbsent pages each gauge it names that stays missing.

Design: docs/archive/deploy/d2-first-leaf.md, *The deploy-pipeline exporter and its
alerts*.
"""

import hashlib
import json
import threading
import urllib.error
from collections.abc import Mapping
from datetime import UTC, datetime

import bridge.common
from bridge.config import Config
from bridge.sources import Sources
from bridge.types import JsonValue, as_object, as_object_list

# The pod carries each scripts/deploy_tools/ module below at /app/deploy_tools/.
from deploy_tools import forge_state, promotion_window
from deploy_tools.artifact_retention import LAST_GOOD_TAG, PROD_TAG
from lib.check_exporter import MetricsEndpoint

CI_RUNS = (
    forge_state.API + "/actions/workflows/ci.yml/runs"
    "?branch=master&event=push&status=success&exclude_pull_requests=true&per_page=%d"
)
# 20 runs answer in 0.75-1.92s and 50 in 3.2-6.7s against HTTP_TIMEOUT's 10s. With over 20 green
# commits waiting `prod`'s run falls off the page and the gauge under-reads;
# PromotionStalled fires at 2 hours, and 20 merges in 2 hours has not happened.
RUNS_PER_PAGE = 20

GAUGES = (
    (
        "homelab_deploy_hold_active",
        "1 while the repository variable DEPLOY_HOLD holds promotion.",
    ),
    (
        "homelab_deploy_hold_age_seconds",
        "Seconds since DEPLOY_HOLD was last written while a hold stands, else 0.",
    ),
    (
        "homelab_deploy_unpromoted_age_seconds",
        "Seconds since the oldest green master commit that prod lacks went green, else 0.",
    ),
    (
        "homelab_deploy_prod_digest_match",
        "1 when the prod tag's digest in GHCR equals PROD_DIGEST.",
    ),
    (
        "homelab_deploy_reboot_window_active",
        "1 inside the weekly reboot's no-promotion window, where promote defers.",
    ),
    (
        "homelab_deploy_read_timestamp_seconds",
        "Epoch second this cycle read promote's state, which the ages are measured to.",
    ),
    (
        "homelab_deploy_last_good_pushed_timestamp_seconds",
        "Epoch second the last-good tag's commit was pushed to master.",
    ),
)


def _api_headers(cfg: Config) -> dict[str, str]:
    return {
        "Authorization": "Bearer " + cfg.DEPLOY_PIPELINE_GITHUB_TOKEN,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _time(stamp: JsonValue) -> float:
    """A GitHub API timestamp (`2026-10-15T14:31:06Z`) as seconds since the epoch."""
    return datetime.fromisoformat(str(stamp)).timestamp()


def read_variables(cfg: Config, src: Sources) -> dict[str, forge_state.Variable]:
    """The repository's Actions variables by name, from one GET."""
    return forge_state.parse_variables(
        src.get_json_cached(forge_state.VARIABLES_URL, _api_headers(cfg))
    )


def read_token(src: Sources) -> str:
    """An anonymous GHCR pull token, which reads every tag of the artifact."""
    return str(as_object(src.get_json(forge_state.token_url()), "GHCR token")["token"])


def read_tag(src: Sources, token: str, tag: str) -> tuple[str, str] | None:
    """`tag`'s `(digest, commit)` from GHCR, or None when the tag does not exist.

    The digest is the sha256 of the manifest bytes the registry serves, which is what
    `Docker-Content-Digest` reports. The commit comes from the revision annotation.

    Raises:
        ValueError: the manifest carries no `master@sha1:<40 hex>` revision.
    """
    try:
        body = src.get_bytes(
            forge_state.manifest_url(tag),
            {
                "Authorization": "Bearer %s" % token,
                "Accept": forge_state.MANIFEST_ACCEPT,
            },
        )
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    manifest = as_object(json.loads(body), "%s manifest" % tag)
    commit = forge_state.commit_of(manifest.get("annotations"))
    return "sha256:" + hashlib.sha256(body).hexdigest(), commit


def prod_contains(cfg: Config, src: Sources, commit: str, prod_commit: str) -> bool:
    """Whether `prod_commit` contains `commit`, from one compare call.

    The compare runs `commit...prod_commit`. While `prod` lacks the commit, the usual case when
    this is asked, `prod` reads `behind` or `diverged` and the response lists no commits and no
    files: 13 kB in 0.5s. The other orientation lists every commit and
    file `prod` lacks, 820 kB for 30 commits.
    """
    body = as_object(
        src.get_json_cached(
            "%s/compare/%s...%s?per_page=1" % (forge_state.API, commit, prod_commit),
            _api_headers(cfg),
        ),
        "compare",
    )
    return body.get("status") in ("ahead", "identical")


def read_green(cfg: Config, src: Sources) -> dict[str, tuple[float, float]]:
    """Each commit on the newest page of master's green CI runs, to `(pushed, went green)`.

    Master is linear, so ordering the runs by `created_at`, the push time, orders their
    commits. A commit run twice keeps its earliest push.
    """
    body = as_object(
        src.get_json_cached(CI_RUNS % RUNS_PER_PAGE, _api_headers(cfg)), "runs"
    )
    green: dict[str, tuple[float, float]] = {}
    # DECIDED: these workflow runs stay raw objects, not `ci_verdict.WorkflowRun`. The pod ships
    # no `ci_verdict`, and the read needs the push and green times that type lacks.
    for run in as_object_list(body.get("workflow_runs"), "runs.workflow_runs"):
        sha = str(run["head_sha"])
        pushed, greened = _time(run["created_at"]), _time(run["updated_at"])
        if sha not in green or pushed < green[sha][0]:
            green[sha] = (pushed, greened)
    return green


def unpromoted_age(
    cfg: Config,
    src: Sources,
    green: Mapping[str, tuple[float, float]],
    prod_commit: str | None,
    now: float,
) -> float:
    """Seconds since the oldest green master commit that `prod` lacks went green, or 0.

    The candidates are the runs in `green` pushed after `prod`'s own, or every listed run when
    `prod`'s commit is not on the page. The compare call then checks the oldest candidate
    against `prod`, so a page that misses `prod`'s run cannot report a commit `prod` already
    holds. The age runs from when the run went green and the commit became promotable,
    rather than from the commit date.
    """
    prod_run = green.get(prod_commit) if prod_commit is not None else None
    if prod_run is not None:
        candidates = {s: t for s, t in green.items() if t[0] > prod_run[0]}
    else:
        candidates = green
    if not candidates:
        return 0.0
    oldest = min(candidates, key=lambda s: candidates[s][0])
    if prod_commit is not None and prod_contains(cfg, src, oldest, prod_commit):
        return 0.0
    return max(0.0, now - candidates[oldest][1])


def in_reboot_window(cfg: Config, now: float) -> bool:
    """Whether `now` falls inside the weekly reboot's no-promotion window for the widest target.

    The exporter holds no target, so it reads the window at `VERIFY_CAP_S`, as `land-wait`
    does. The pod's `TZ` is not UTC, so the clock is read in UTC explicitly.
    """
    schedule = promotion_window.Schedule(
        minute=cfg.WEEKLY_REBOOT_MINUTE,
        hour=cfg.WEEKLY_REBOOT_HOUR,
        weekday=cfg.WEEKLY_REBOOT_WEEKDAY,
        delay_min=cfg.WEEKLY_REBOOT_SHUTDOWN_DELAY_MIN,
        recovery_min=cfg.WEEKLY_REBOOT_MUTE_RECOVERY_MIN,
    )
    clock = datetime.fromtimestamp(now, UTC)
    return (
        promotion_window.window(schedule, promotion_window.VERIFY_CAP_S, clock)
        is not None
    )


def collect(
    cfg: Config, src: Sources, now: float
) -> tuple[dict[str, float], list[str]]:
    """One cycle's gauges, and a line for each read that failed.

    A gauge is missing from the result when its read failed or its variable does not exist.
    With DEPLOY_PIPELINE_GITHUB_TOKEN empty the family reads nothing and every gauge is missing.

    Args:
      cfg: The configuration holding the token.
      src: Sends each GET.
      now: Seconds since the epoch, that the ages are measured to.

    Returns:
      `(gauges, problems)`: the value of each gauge read, keyed by metric name, and one
      operator-readable line per failed read.
    """
    if not cfg.DEPLOY_PIPELINE_GITHUB_TOKEN:
        return {}, ["DEPLOY_PIPELINE_GITHUB_TOKEN is empty, so nothing is read"]
    # Read from the schedule and the clock alone, so a failed GitHub read never drops them.
    gauges: dict[str, float] = {
        "homelab_deploy_reboot_window_active": 1.0
        if in_reboot_window(cfg, now)
        else 0.0,
        "homelab_deploy_read_timestamp_seconds": now,
    }
    problems: list[str] = []
    variables = None
    try:
        variables = read_variables(cfg, src)
    except Exception as e:
        problems.append("variables: %s" % e)
    hold_name, digest_name = forge_state.HOLD_VARIABLE, forge_state.DIGEST_VARIABLE
    if variables is not None and hold_name in variables:
        variable = variables[hold_name]
        held = not forge_state.parse_hold(variable.value).clear
        gauges["homelab_deploy_hold_active"] = 1.0 if held else 0.0
        gauges["homelab_deploy_hold_age_seconds"] = (
            max(0.0, now - variable.updated_at) if held else 0.0
        )
    elif variables is not None:
        problems.append("the variable %s does not exist" % hold_name)
    prod: tuple[str, str] | None = None
    prod_read = False
    token: str | None = None
    try:
        token = read_token(src)
        prod = read_tag(src, token, PROD_TAG)
        prod_read = True
    except Exception as e:
        problems.append("prod: %s" % e)
    last_good: tuple[str, str] | None = None
    if token is not None:
        try:
            last_good = read_tag(src, token, LAST_GOOD_TAG)
        except Exception as e:
            problems.append("last-good: %s" % e)
    if prod_read and variables is not None and digest_name in variables:
        live = forge_state.NO_HOLD if prod is None else prod[0]
        recorded = variables[digest_name].value
        gauges["homelab_deploy_prod_digest_match"] = 1.0 if recorded == live else 0.0
    elif variables is not None and digest_name not in variables:
        problems.append("the variable %s does not exist" % digest_name)
    if not (prod_read or last_good):
        return gauges, problems
    try:
        green = read_green(cfg, src)
    except Exception as e:
        problems.append("unpromoted: %s" % e)
        return gauges, problems
    if last_good is not None and last_good[1] in green:
        gauges["homelab_deploy_last_good_pushed_timestamp_seconds"] = green[
            last_good[1]
        ][0]
    if prod_read:
        try:
            gauges["homelab_deploy_unpromoted_age_seconds"] = unpromoted_age(
                cfg, src, green, None if prod is None else prod[1], now
            )
        except Exception as e:
            problems.append("unpromoted: %s" % e)
    return gauges, problems


def render(gauges: Mapping[str, float]) -> bytes:
    """The Prometheus text exposition of `gauges`, one series each, in `GAUGES` order."""
    lines = []
    for name, help_text in GAUGES:
        if name in gauges:
            lines += [
                "# HELP %s %s" % (name, help_text),
                "# TYPE %s gauge" % name,
                "%s %s" % (name, repr(float(gauges[name]))),
            ]
    return ("\n".join(lines) + "\n").encode() if lines else b""


class Exposition(MetricsEndpoint):
    """The body the scrape endpoint serves: the last cycle's gauges, and nothing else.

    No process or runtime families: the series budget prices this job at the seven gauges plus
    Prometheus's five automatic series. A thread serving `MetricsEndpoint.serve`'s listener reads
    the body while the loop's thread replaces it, so both go through one lock.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._body = b""

    def publish(self, gauges: Mapping[str, float]) -> None:
        """Replace the served body with `gauges`."""
        body = render(gauges)
        with self._lock:
            self._body = body

    def body(self) -> bytes:
        """The body a scrape receives."""
        with self._lock:
            return self._body


def refresh(cfg: Config, src: Sources, exposition: Exposition, now: float) -> None:
    """Collect one cycle's gauges, publish them, and log one line. Never raises.

    The loop calls this after every check has run, so a slow GitHub delays no check verdict.
    """
    try:
        gauges, problems = collect(cfg, src, now)
    except Exception as e:
        gauges, problems = {}, ["collect: %s" % e]
    exposition.publish(gauges)
    bridge.common.log(
        "deploy-pipeline: %s%s"
        % (
            " ".join("%s=%g" % (n, v) for n, v in sorted(gauges.items()))
            or "no series",
            "".join("; " + p for p in problems),
        )
    )
