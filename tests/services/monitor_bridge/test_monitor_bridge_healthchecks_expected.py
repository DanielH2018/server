"""monitor-bridge's Healthchecks.io expectations agree with the crons that ping each slug.

`monitor_bridge_healthchecks_expected` is what checks/healthchecks.py holds the live console to.
It is a literal because the cron variables live in other roles' and components' defaults, which
the deploy play cannot read from monitor-bridge's templates. This guard is what stops the
literal drifting from its sources: each slug's period or cron expression must equal what the
deadman-cadences fragment assembles from the cron variables. The deadman-graces fragment of
docs/monitoring/alerting/healthchecks-io-deadman.md renders each slug's schedule type and grace from the same
literal, so the doc cannot differ from it.

Run: uv run pytest tests/services/monitor_bridge/test_monitor_bridge_healthchecks_expected.py
"""

import json
import re

from _helpers import REPO
from _k8s_render import rendered_role_docs
from docs.fragment_renderers import deadman_crons
from docs.gen_doc_fragments import deadman_inputs
from lib.estate import role_defaults

BRIDGE_ROLE = REPO / "k8s/roles/monitor-bridge"

# The census the comparisons below must cover, so an empty list cannot pass them vacuously.
WIRED_SLUGS = frozenset(
    {
        "longhorn-backup-health",
        "daniel-box-disk-health",
        "alertmanager-watchdog",
        "etcd-snapshot-offbox",
        "weekly-reboot-daniel-box",
        "weekly-reboot-daniel-server",
        "weekly-reboot-daniel-pi",
        "weekly-reboot-daniel-pi5",
        "daniel-box-worktree-sweep",
        "daniel-server-worktree-sweep",
        "airflow-warehouse-fresh",
    }
)

_EVERY_N_MINUTES = re.compile(r"^\*/(\d+) \* \* \* \*$")
# A sender that is not a cron, such as Alertmanager's Watchdog repeat, pings every N seconds.
_EVERY_N_SECONDS = re.compile(r"^every (\d+)s$")


def _expected() -> dict[str, dict]:
    rows = role_defaults(BRIDGE_ROLE)["monitor_bridge_healthchecks_expected"]
    return {r["slug"]: r for r in rows}


def _crons() -> dict[str, str]:
    rows = deadman_crons(deadman_inputs())
    return {slug: cron for slug, cron, _ in rows}


def cron_mismatches(expected: dict[str, dict], crons: dict[str, str]) -> list[str]:
    """Every slug whose expected period or cron expression differs from its cron variable.

    A Simple check fed by a `*/N` minute cron must have a period of exactly N minutes. One fed
    `every <N>s` must have a period above N, so a single late send cannot page; its period is
    the slug's `timeout`, not N.
    """
    out = []
    for slug, want in expected.items():
        cron = crons.get(slug)
        if want["kind"] == "simple":
            if m := _EVERY_N_SECONDS.match(cron or ""):
                if int(m.group(1)) >= want["timeout"]:
                    out.append(
                        "%s: Simple %ss against a send every %ss"
                        % (slug, want["timeout"], m.group(1))
                    )
                continue
            m = _EVERY_N_MINUTES.match(cron or "")
            if not m or int(m.group(1)) * 60 != want["timeout"]:
                out.append(
                    "%s: Simple %ss against cron %r" % (slug, want["timeout"], cron)
                )
        elif want["schedule"] != cron:
            out.append("%s: Cron %r against cron %r" % (slug, want["schedule"], cron))
    return out


def test_the_expectations_cover_exactly_the_wired_slugs():
    assert set(_expected()) == WIRED_SLUGS
    assert set(_crons()) == WIRED_SLUGS


def test_every_expectation_matches_the_cron_that_pings_it_is_clean():
    assert cron_mismatches(_expected(), _crons()) == []


def test_a_send_every_n_seconds_under_the_period_is_clean():
    # The live row: the Watchdog repeats every 60s against the check's 600s period.
    assert _crons()["alertmanager-watchdog"] == "every 60s"
    assert (
        cron_mismatches(
            {"alertmanager-watchdog": _expected()["alertmanager-watchdog"]}, _crons()
        )
        == []
    )


def test_a_send_every_n_seconds_at_the_period_is_flagged():
    expected = {"alertmanager-watchdog": _expected()["alertmanager-watchdog"]}
    assert cron_mismatches(expected, {"alertmanager-watchdog": "every 600s"}) == [
        "alertmanager-watchdog: Simple 600s against a send every 600s"
    ]


def test_a_cron_moved_without_the_expectation_is_flagged():
    expected = _expected()
    expected["etcd-snapshot-offbox"] = dict(
        expected["etcd-snapshot-offbox"], schedule="15 3 * * *"
    )
    assert cron_mismatches(expected, _crons()) == [
        "etcd-snapshot-offbox: Cron '15 3 * * *' against cron '45 2 * * *'"
    ]


def test_every_cron_slug_is_expected_in_utc():
    expected = None
    for _role, _tpl, doc in rendered_role_docs("monitor-bridge"):
        if doc.get("kind") == "Deployment":
            env = doc["spec"]["template"]["spec"]["containers"][0].get("env", [])
            raw = next(
                (e["value"] for e in env if e["name"] == "HEALTHCHECKS_EXPECTED"), None
            )
            expected = json.loads(raw) if raw else expected
    assert expected, "the render carried no HEALTHCHECKS_EXPECTED"
    tzs = {r["slug"]: r.get("tz") for r in expected if r["kind"] == "cron"}
    assert set(tzs.values()) == {"UTC"}
