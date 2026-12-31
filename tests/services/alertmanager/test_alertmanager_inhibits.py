"""One outage pages once: each inhibit holds the duplicate of its source alert, and nothing else.

- `B2Unreachable` holds the two classes of `LonghornBackupHealthFailed` that a B2 refusal turns
  red, `errored-backups` and `failed-jobs`. Its other classes still page.
- A failed `homelab-claude-triage-poll.service` is a `SystemdUnitsFailed`, which holds
  `ClaudeTriagePollNotReporting` on the same origin. A stopped timer fails no unit, so the
  staleness alert still pages it.

The table runs the rendered `inhibit_rules` through `inhibited`, which reads them the way
Alertmanager does: a target alert is muted while a source alert fires whose `equal` labels match
it, a label both lack counting as equal. Alertmanager inhibits before it routes, so a shadow
source would mute the only page: `fired` reads live rules alone.

Run: uv run pytest tests/services/alertmanager/test_alertmanager_inhibits.py
"""

import re

import pytest
from test_alertmanager_routing import rendered_alertmanager, rule_sets

MATCHER = re.compile(r'^(\w+)\s*(=~|!~|!=|=)\s*"([^"]*)"$')


def _matcher(matcher: str, labels: dict[str, str]) -> bool:
    found = MATCHER.match(matcher)
    if found is None:
        raise AssertionError(f"the evaluator cannot read matcher {matcher!r}; teach it")
    name, op, value = found.groups()
    actual = labels.get(name, "")
    if op == "=":
        return actual == value
    if op == "!=":
        return actual != value
    if op == "=~":
        return re.fullmatch(value, actual) is not None
    return re.fullmatch(value, actual) is None


def _selects(rule: dict, side: str, labels: dict[str, str]) -> bool:
    """Whether `labels` matches the `side` (`source` or `target`) of an inhibit rule, in
    either the `*_matchers` form or the older `*_match`/`*_match_re` maps."""
    matchers = rule.get(f"{side}_matchers", [])
    exact = rule.get(f"{side}_match", {})
    regex = rule.get(f"{side}_match_re", {})
    if not (matchers or exact or regex):
        return False
    return (
        all(_matcher(m, labels) for m in matchers)
        and all(labels.get(k, "") == v for k, v in exact.items())
        and all(re.fullmatch(v, labels.get(k, "")) for k, v in regex.items())
    )


def inhibited(target: dict[str, str], firing: list[dict[str, str]]) -> bool:
    """Whether Alertmanager mutes `target` while every alert in `firing` fires."""
    for rule in rendered_alertmanager()["inhibit_rules"]:
        if not _selects(rule, "target", target):
            continue
        for source in firing:
            if source is target or not _selects(rule, "source", source):
                continue
            if all(
                source.get(k, "") == target.get(k, "") for k in rule.get("equal", [])
            ):
                return True
    return False


def fired(file: str, key: str, **series: str) -> dict[str, str]:
    """The labels rule `key` (`<alert>/<service>`) of `file` fires with for `series`."""
    return {**rule_sets(file)[key], **series}


def unit_failed(unit: str, **labels: str) -> dict[str, str]:
    return fired(
        "host-checks.yaml",
        "SystemdUnitsFailed/daniel-box",
        check="systemd-units",
        unit=unit,
        origin="daniel-box",
        **labels,
    )


B2 = fired("bridge-exporter.yaml", "B2Unreachable/b2")


def backup_red(detail: str) -> dict[str, str]:
    return fired(
        "host-checks.yaml", "LonghornBackupHealthFailed/daniel-box", detail=detail
    )


POLL_UNIT = "homelab-claude-triage-poll.service"
POLL_STALE = fired(
    "host-checks.yaml",
    "ClaudeTriagePollNotReporting/daniel-box",
    check="claude-triage-poll",
    origin="daniel-box",
)
HELD = {
    "b2-errored-backups": (B2, backup_red("errored-backups")),
    "b2-failed-jobs": (B2, backup_red("failed-jobs")),
    "poll-failure": (unit_failed(POLL_UNIT), POLL_STALE),
}
STILL_PAGES = {
    **{
        f"b2-not-{detail}": (B2, backup_red(detail))
        for detail in ("targets", "freshness", "restore-drill")
    },
    "another-unit-failed": (
        unit_failed("homelab-claude-memory-sync.service"),
        POLL_STALE,
    ),
}


@pytest.mark.parametrize("name", [*HELD, *STILL_PAGES])
def test_each_inhibit_holds_only_its_own_duplicate(name: str):
    source, target = {**HELD, **STILL_PAGES}[name]
    assert inhibited(target, [source]) == (name in HELD)
