#!/usr/bin/env python3
"""Guard that Renovate pushes to a `manual —` PR at most once a week, spread over the weekdays.

A `manual —` group names a half Renovate cannot write: a ledger row, a paired checksum, a
coupled pin. Its PR is red by design until a person pushes that half, so every push Renovate
makes reruns the same red CI. Most of those pushes carry a new upstream release, not a rebase:
9 of the 10 retained pushes to the n8n and code-server branches did. So each group needs three keys.

- `schedule` limits the rule to one weekday window, or to `MONTHLY` for a group the operator chose
  to see once a month. On its own it gates only branch creation.
- `updateNotScheduled: false` makes Renovate skip updating an existing branch outside that
  window. A ticked rebase box still forces an update, so a person finishing the PR can refresh
  it any day.
- `rebaseWhen: "conflicted"` stops a rebase inside the window just because master moved. The
  top-level `"auto"` behaves this way today only because these rules do not automerge and
  master does not require up-to-date branches.

The windows are spread from Monday to Friday, and each group takes `prPriority: 1`. One window
holds few Renovate runs, and `prHourlyLimit` lets each open two PRs. With every manual group
on Monday, about thirty branches waited for those two slots, and Renovate fills them digests
and patches first, so a minor or major manual bump could wait indefinitely. The priority puts
a window's manual groups ahead of the daily digests and patches that fill every run's slots.

Each rule names its weekday, and one later rule that matches `(manual` in the group name holds
`updateNotScheduled`, `rebaseWhen`, `prPriority` and `groupSingleUpdates`, which keeps the group
name in the title of a single update. `automerge: false` is on each rule itself. On a security
update Renovate forces `groupName: null`, which hides `(manual` from the shared rule, and the
image-bump rule at the top would then automerge the PR.

The fast lane rule lifts the weekly window for the minor and patch bumps of the images it names,
which the operator chose on 2026-12-25. Most of those bumps have no half to finish, so their PR is
green and a push costs one run.

Vulnerability fixes are unaffected: Renovate applies `vulnerabilityAlerts`, whose schedule is
`at any time`, as a forced rule over every packageRule.

Run: uv run pytest tests/repo/renovate/test_renovate_manual_rules_push_weekly.py
"""

from collections import Counter

from _renovate import _PACKAGE_RULES
from _renovate_groups import group_settings

# Named rather than derived, so a renamed group fails here instead of leaving the census short.
MUST_FIND = ("n8n (manual", "code-server build pins (manual")

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday")
WINDOWS = {f"before 6am on {day}": day for day in WEEKDAYS}
MONTHLY = "before 6am on the first day of the month"

REQUIRED = {
    "updateNotScheduled": False,
    "rebaseWhen": "conflicted",
    "prPriority": 1,
    "groupSingleUpdates": True,
}


def _is_manual(rule: dict) -> bool:
    return "(manual" in rule.get("groupName", "")


def _weekday(rule: dict) -> str | None:
    schedule = rule.get("schedule", [])
    return WINDOWS.get(schedule[0]) if len(schedule) == 1 else None


def _missing_keys(rule: dict, rules: list[dict] = _PACKAGE_RULES) -> list[str]:
    once = _weekday(rule) or rule.get("schedule") == [MONTHLY]
    missing = [] if once else ["schedule"]
    # On the rule itself, not through a group-name rule, which a security update skips.
    if rule.get("automerge") is not False:
        missing.append("automerge")
    settings = group_settings(rule, rules)
    return missing + [k for k, v in REQUIRED.items() if settings.get(k) != v]


def _manual_rules() -> list[dict]:
    manual = [r for r in _PACKAGE_RULES if _is_manual(r)]
    names = [r["groupName"] for r in manual]
    missing = [m for m in MUST_FIND if not any(n.startswith(m) for n in names)]
    assert not missing, f"the manual-rule census lost {missing}"
    return manual


def test_manual_rule_without_the_weekly_keys_is_flagged() -> None:
    rule = {
        "groupName": "x (manual — finish it)",
        "schedule": ["before 6am on monday", "before 6am on friday"],
        "automerge": False,
        "rebaseWhen": "conflicted",
        "prPriority": 1,
        "groupSingleUpdates": True,
    }
    assert _is_manual(rule) and _missing_keys(rule, [rule]) == [
        "schedule",
        "updateNotScheduled",
    ]


def test_the_shared_rule_gives_a_manual_rule_every_key_but_automerge() -> None:
    rule = {
        "groupName": "x (manual — finish it)",
        "schedule": ["before 6am on thursday"],
    }
    shared = {"matchJsonata": ["$contains($string(groupName), '(manual')"], **REQUIRED}
    assert _missing_keys(rule, [rule, shared | {"automerge": False}]) == ["automerge"]
    assert not _missing_keys(
        rule | {"automerge": False}, [rule | {"automerge": False}, shared]
    )


def test_every_manual_rule_pushes_at_most_weekly_ahead_of_the_daily_queue() -> None:
    offenders = {
        r["groupName"]: _missing_keys(r) for r in _manual_rules() if _missing_keys(r)
    }
    assert not offenders, (
        f"{len(offenders)} manual rule(s) push to a red PR more than weekly or queue behind "
        f"the daily digests: {offenders}"
    )


def test_the_manual_rules_spread_over_every_weekday() -> None:
    manual = _manual_rules()
    per_day = Counter(day for r in manual if (day := _weekday(r)))
    assert set(WEEKDAYS) <= set(per_day), (
        f"a weekday window holds no manual rule: {per_day}"
    )
    assert max(per_day.values()) <= len(manual) // 3, (
        f"one weekday window holds over a third of the manual rules: {per_day}"
    )
