"""configarr's rules in `pod-producers.yaml` read the Jobs the role renders, at its age limit.

The rule file is plain YAML, so the Job-name pattern and the age limit are literals that mirror
the role (M1 convention 1). A renamed CronJob would leave the rules reading no Job and staying
quiet, and a retuned age default would leave the stale rule at the old limit.

Run: uv run pytest tests/services/alert_rules/test_pod_producer_rule_literals.py
"""

import re

import pytest
from _helpers import K8S_ROLES
from _k8s_render import render_role_template
from lib import yaml_fast

RULES = K8S_ROLES / "observability" / "files" / "rules" / "pod-producers.yaml"
DEFAULTS = K8S_ROLES / "configarr" / "defaults" / "main.yml"
FAILED = "ConfigarrSyncFailed"
STALE = "ConfigarrSyncStale"
JOB_NAME = re.compile(r'job_name=~"([^"]+)"')


def rules_by_name(text: str) -> dict[str, dict]:
    [group] = yaml_fast.safe_load(text)["groups"]
    return {rule["alert"]: rule for rule in group["rules"]}


def literal_problems(rules: dict[str, dict]) -> list[str]:
    """Each rule literal that disagrees with the CronJob and age limit the role renders."""
    [cronjob] = [
        d
        for d in yaml_fast.safe_load_all(
            render_role_template("configarr", "cronjob.yaml.j2")
        )
        if d and d["kind"] == "CronJob"
    ]
    name = cronjob["metadata"]["name"]
    patterns = {
        p for alert in (FAILED, STALE) for p in JOB_NAME.findall(rules[alert]["expr"])
    }
    if len(patterns) != 1:
        return [f"the configarr rules select Jobs by {len(patterns)} patterns, not one"]
    [pattern] = patterns
    problems = [
        f"{pattern} misses {job}"
        for job in (f"{name}-29938230", f"{name}-deploy-gate-8226a1fd")
        if not re.fullmatch(pattern, job)
    ]
    problems += [
        f"{pattern} matches {job}"
        for job in (f"{name}-verify-0e298cd8", f"{name}-health-29938570")
        if re.fullmatch(pattern, job)
    ]
    limit = (
        int(yaml_fast.safe_load(DEFAULTS.read_text())["configarr_k8s_max_age_hours"])
        * 3600
    )
    if f"> {limit}" not in rules[STALE]["expr"]:
        problems.append(f"{STALE}: expr lacks `> {limit}`")
    return problems


def test_the_configarr_rules_name_what_the_role_renders_is_clean():
    assert literal_problems(rules_by_name(RULES.read_text())) == []


@pytest.mark.parametrize(
    ("old", "new", "alert"),
    [
        ("> 93600", "> 86400", STALE),
        ("configarr-([0-9]+|", "configarr-([0-9]+|health-[0-9]+|", FAILED),
        ("configarr-([0-9]+|deploy-gate-", "configarr-(.+|deploy-gate-", STALE),
    ],
)
def test_a_renamed_job_or_retuned_limit_is_flagged(old, new, alert):
    text = RULES.read_text()
    # Replace only inside the named rule, so a literal shared by two rules cannot hide it.
    head, _, tail = text.partition(f"- alert: {alert}\n")
    body, sep, rest = tail.partition("      - alert:")
    assert old in body, (alert, old)
    mutated = head + f"- alert: {alert}\n" + body.replace(old, new) + sep + rest
    assert literal_problems(rules_by_name(mutated))
