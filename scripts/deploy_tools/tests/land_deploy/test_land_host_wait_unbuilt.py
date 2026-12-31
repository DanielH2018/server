"""`wait_for_hosts` does not defer on a host's updater when the builder never published it.

The builder's series are served through `HostReads.fetch`, the Prometheus boundary the wait
already crosses: `homelab_repo_published_info{package,sha,version}` and
`homelab_builder_unbuilt_since_timestamp_seconds{reason,sha}`, the series `probe.py builder`
reads from daniel-box's textfiles. The fake matches a query by the metric name it contains, so
any selector or aggregation over those series gets the samples.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_host_wait_unbuilt.py
"""

import json
import urllib.parse
from dataclasses import replace
from types import SimpleNamespace

from _land_fakes import make_landing
from deploy_tools.land_lib import host_wait
from deploy_tools.land_lib.host_wait import HostReads, HostTarget
from deploy_tools.land_lib.ledger import result_line
from deploy_tools.land_lib.outcome import Outcome, Verdict
from diagnostics.probe_lib.builder import fetch_deadline_s
from test_land_host_wait import MERGE, _at, _pi

BEFORE = "c" * 12  # an ancestor of MERGE: what the host runs and the stale publish
AFTER = "d" * 12  # a descendant of MERGE
SCRAPE = {"origin": "daniel-box", "instance": "daniel-box:9100", "job": "node"}


def _git(*args, cwd=None, check=True):
    """`merge-base --is-ancestor MERGE <sha>` holds only for AFTER and MERGE itself."""
    descends = args[0] == "merge-base" and args[-1] in (AFTER, MERGE[:12], MERGE)
    return SimpleNamespace(returncode=0 if descends else 1, stdout="")


def _published(package: str, sha: str) -> dict:
    labels = {"package": package, "sha": sha, "version": f"0.6283+g{sha}"}
    return {"metric": SCRAPE | labels, "value": [0, "1"]}


def _fetch(published: list[dict], reason: str = "build", reconcile_ok: str = "1"):
    """Prometheus: daniel-pi0 applied BEFORE, and the builder published `published`."""
    host = {"host": "daniel-pi0"}
    series = {
        host_wait.APPLIED: [{"metric": host | {"sha": BEFORE}, "value": [0, "1"]}],
        host_wait.RECONCILE_OK: [{"metric": host, "value": [0, reconcile_ok]}],
        host_wait.LAST_SUCCESS: [{"metric": host, "value": [0, str(_at(3, 6))]}],
        "homelab_repo_published_info": published,
        "homelab_builder_unbuilt_since_timestamp_seconds": [
            {
                "metric": SCRAPE | {"reason": reason, "sha": BEFORE},
                "value": [0, str(_at(18, 25))],
            }
        ],
    }

    def fetch(url: str, timeout: float) -> bytes:
        promql = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["query"][0]
        result = [s for name, rows in series.items() if name in promql for s in rows]
        return json.dumps({"status": "success", "data": {"result": result}}).encode()

    return fetch


def _clock(*times: float):
    """A clock that reads each of `times` in turn, then keeps reading the last."""
    seen = list(times)

    def clock() -> float:
        return seen.pop(0) if len(seen) > 1 else seen[0]

    return clock


def _wait(target: HostTarget, fetch, clock) -> tuple[Outcome, str, int]:
    """The outcome the wait ends on, its `LAND-RESULT:` line and how often it slept."""
    ln, _ = make_landing()
    sleeps = []
    reads = HostReads(fetch=fetch, git=_git, clock=clock, sleep=sleeps.append)
    try:
        host_wait.wait_for_hosts(ln, [target], MERGE, reads=reads)
    except Outcome as outcome:
        return outcome, result_line(ln.ledger, outcome), len(sleeps)
    raise AssertionError("the host wait ended without an outcome")


# A target with no enable link defers on the first query, so the builder is asked at once.
UNARMED = _pi(armed=False)


def _ends_with(published: list[dict], reason: str = "build") -> Outcome:
    return _wait(UNARMED, _fetch(published, reason), _clock(_at(12, 0)))[0]


def test_a_publish_predating_the_merge_is_not_deferred_and_one_containing_it_is():
    stale = _ends_with([_published("homelab-daniel-pi0", BEFORE)])
    assert stale.verdict != Verdict.DEFERRED
    assert stale.verdict in {v.value for v in Verdict}

    for sha in (MERGE[:12], AFTER):
        built = _ends_with([_published("homelab-daniel-pi0", sha)])
        assert (built.verdict, built.rc) == ("deferred", 75)
        assert "no timer is armed" in built.detail


def test_another_host_package_published_at_the_merge_does_not_count_for_the_pi():
    outcome = _ends_with(
        [
            _published("homelab-daniel-box", MERGE[:12]),
            _published("homelab-daniel-pi0", BEFORE),
        ]
    )
    assert outcome.verdict != Verdict.DEFERRED


def test_a_host_past_its_deadline_with_nothing_published_is_not_deferred():
    outcome, _, _ = _wait(
        _pi(),
        _fetch([_published("homelab-daniel-pi0", BEFORE)]),
        _clock(_at(12, 0), _at(12, 30), _at(12, 32)),
    )
    assert outcome.verdict != Verdict.DEFERRED
    assert f"0.6283+g{BEFORE}" in outcome.detail


def test_a_healthy_builder_that_has_not_reached_the_merge_stays_deferred():
    for reason in ("ok", "canary", "no-green"):
        outcome = _ends_with([_published("homelab-daniel-pi0", BEFORE)], reason=reason)
        assert (outcome.verdict, outcome.rc) == ("deferred", 75)


def test_a_deferral_with_prometheus_down_stays_deferred():
    def refused(url: str, timeout: float) -> bytes:
        raise ConnectionRefusedError

    outcome = _wait(UNARMED, refused, _clock(_at(12, 0)))[0]
    assert (outcome.verdict, outcome.rc) == ("deferred", 75)


def _behind_a_trial_host(trial_reconcile_ok: str):
    """The builder's gate open at BEFORE for daniel-server, which reports `trial_reconcile_ok`."""
    base = _fetch([_published("homelab-daniel-pi0", BEFORE)], reason="canary")
    gate = {"reason": "canary", "sha": BEFORE, "host": "daniel-server"}
    answers = {
        "homelab_builder_unbuilt_since_timestamp_seconds": {
            "metric": SCRAPE | gate,
            "value": [0, "1"],
        },
        'homelab_host_reconcile_ok{host="daniel-server"}': {
            "metric": {"host": "daniel-server"},
            "value": [0, trial_reconcile_ok],
        },
    }

    def fetch(url: str, timeout: float) -> bytes:
        promql = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["query"][0]
        if promql not in answers:
            return base(url, timeout)
        data = {"result": [answers[promql]]}
        return json.dumps({"status": "success", "data": data}).encode()

    return fetch


def test_a_deferral_behind_a_failed_trial_host_names_it_and_its_held_commit():
    held = _wait(UNARMED, _behind_a_trial_host("0"), _clock(_at(12, 0)))[0]
    assert held.verdict == Verdict.DEFERRED
    assert "daniel-server reports a failed reconcile" in held.detail
    assert f"at {BEFORE}" in held.detail

    fine = _wait(UNARMED, _behind_a_trial_host("1"), _clock(_at(12, 0)))[0]
    assert "daniel-server" not in fine.detail


def _builder_runs(fetches: list[float], publishes: list[list[dict]]):
    """The red fake, with the builder's last fetch and its publishes read in turn per query."""
    stale = _fetch([_published("homelab-daniel-pi0", BEFORE)])

    def fetch(url: str, timeout: float) -> bytes:
        promql = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["query"][0]
        if "homelab_builder_fetch_timestamp_seconds" in promql:
            at = fetches.pop(0) if len(fetches) > 1 else fetches[0]
            result = [{"metric": SCRAPE, "value": [0, str(at)]}]
        elif "homelab_repo_published_info" in promql:
            result = publishes.pop(0) if len(publishes) > 1 else publishes[0]
        else:
            return stale(url, timeout)
        return json.dumps({"status": "success", "data": {"result": result}}).encode()

    return fetch


def test_a_failing_reason_fetched_before_the_merge_waits_for_the_builder_s_next_run():
    stale = [_published("homelab-daniel-pi0", BEFORE)]
    built = [_published("homelab-daniel-pi0", AFTER)]
    fixed = _builder_runs([_at(11, 58), _at(12, 2)], [stale, built])
    outcome, _, sleeps = _wait(UNARMED, fixed, _clock(_at(12, 0)))
    assert sleeps >= 1
    assert outcome.verdict == Verdict.DEFERRED

    still_failing = _builder_runs([_at(11, 58), _at(12, 2)], [stale])
    outcome, _, sleeps = _wait(UNARMED, still_failing, _clock(_at(12, 0)))
    assert sleeps >= 1
    assert outcome.verdict == Verdict.UNBUILT


def test_a_builder_that_never_fetches_again_ends_unbuilt_past_its_fetch_deadline():
    never = _builder_runs([_at(11, 58)], [[_published("homelab-daniel-pi0", BEFORE)]])
    past = _at(12, 0) + fetch_deadline_s() + 1
    outcome, _, _ = _wait(UNARMED, never, _clock(_at(12, 0), past))
    assert outcome.verdict == Verdict.UNBUILT


def test_a_deferral_naming_the_updater_s_start_command_needs_the_operator():
    built = _fetch([_published("homelab-daniel-pi0", AFTER)])
    _, line, _ = _wait(UNARMED, built, _clock(_at(12, 0)))
    assert "verdict=deferred cause=updater-not-due " in line
    assert " next=operator " in line


def test_a_held_reconcile_records_its_cause_and_needs_the_operator():
    held = _fetch([_published("homelab-daniel-pi0", AFTER)], reconcile_ok="0")
    _, line, _ = _wait(UNARMED, held, _clock(_at(12, 0)))
    assert "verdict=deploy-failed cause=reconcile-held " in line
    assert " next=operator " in line


def test_a_deferral_past_the_host_s_deadline_is_done():
    built = _fetch([_published("homelab-daniel-pi0", AFTER)])
    clock = _clock(_at(12, 0), _at(12, 30), _at(12, 32))
    _, line, _ = _wait(_pi(), built, clock)
    assert "verdict=deferred cause=- " in line
    assert " next=done " in line


def test_an_unbuilt_host_s_next_action_is_a_builder_repair():
    stale = _fetch([_published("homelab-daniel-pi0", BEFORE)])
    _, line, _ = _wait(UNARMED, stale, _clock(_at(12, 0)))
    assert "verdict=unbuilt cause=- exit=75 " in line
    assert " next=fix-builder-and-rerun " in line


def test_a_shared_package_target_is_unbuilt_on_the_shared_package_not_its_own():
    tools = replace(UNARMED, via=frozenset({"homelab-tools"}))
    stale_host = _published("homelab-daniel-pi0", BEFORE)

    def ends_with(tools_sha: str) -> Outcome:
        published = [stale_host, _published("homelab-tools", tools_sha)]
        return _wait(tools, _fetch(published), _clock(_at(12, 0)))[0]

    assert ends_with(AFTER).verdict == Verdict.DEFERRED
    unbuilt = ends_with(BEFORE)
    assert unbuilt.verdict == Verdict.UNBUILT
    assert "no homelab-tools at or after" in unbuilt.detail
