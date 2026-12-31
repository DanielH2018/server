"""configarr's rules read the Jobs the role renders and the lines configarr logs, at its age limit.

`pod-producers.yaml` judges each Job's exit code, and loki-homelab's `homelab-logs.yaml` judges
its log. Both rule files are plain YAML, so the Job-name pattern, the line pattern and the age
limit are literals that mirror the role. A renamed CronJob would leave the
rules reading no Job and staying quiet, a retuned age default would leave a rule at the old
limit, and an unanchored line pattern would fire on the `Error CFs: 0` summary of a clean sync.
test_loki_stream_labels.py holds the log rule's container to the one the CronJob declares.

Run: uv run pytest tests/services/alert_rules/test_pod_producer_rule_literals.py
"""

import re

import pytest
from _helpers import K8S_ROLES
from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object

RULES = K8S_ROLES / "observability" / "files" / "rules" / "pod-producers.yaml"
LOG_RULES = K8S_ROLES / "loki-homelab" / "files" / "rules" / "homelab-logs.yaml"
DEFAULTS = K8S_ROLES / "configarr" / "defaults" / "main.yml"
FAILED = "ConfigarrSyncFailed"
STALE = "ConfigarrSyncStale"
LOGGED = "ConfigarrSyncLoggedError"
JOB_NAME = re.compile(r'job_name=~"([^"]+)"')
LOG_FILTER = re.compile(r"\} \|~ `([^`]+)` \[(\d+)h\](?: offset (\d+)h)?")
# configarr's own line shapes, read from a live sync's log.
ERROR_LINES = (
    "ERROR [10:30:06.662]: Failed syncing CustomFormats",
    "FATAL [10:30:06.662]: Unhandled error",
)
CLEAN_LINES = (
    "INFO  [10:30:06.662]: Created CFs: 0, Updated CFs: 0, Untouched CFs: 35, Error CFs: 0",
    "INFO  [21:48:04.703]: Execution Summary (success/failure/skipped) instances: "
    "SONARR: (1/0/0) - RADARR: (1/0/0)",
)


def rules_by_name(text: str) -> dict[str, dict]:
    doc: dict = as_object(yaml_fast.safe_load(text), "rules")
    [group] = doc["groups"]
    return {rule["alert"]: rule for rule in group["rules"]}


def log_rule_problems(expr: str, limit_s: int) -> list[str]:
    """What in the log rule's expr misses the role's age limit or configarr's line shapes."""
    windows = LOG_FILTER.findall(expr)
    if len(windows) != 2 or windows[0][0] != windows[1][0]:
        return [f"{LOGGED}: expr has no two hour ranges over one line filter"]
    (pattern, hours, _), (_, _, offset) = windows
    limit_h = limit_s // 3600
    problems = []
    if int(hours) != limit_h:
        problems.append(f"{LOGGED}: counts over {hours}h, not {limit_h}h")
    if offset != str(limit_h):
        problems.append(
            f"{LOGGED}: the day before starts {offset}h back, not {limit_h}h"
        )
    problems += [
        f"{LOGGED}: {pattern} misses {line!r}"
        for line in ERROR_LINES
        if not re.search(pattern, line)
    ]
    problems += [
        f"{LOGGED}: {pattern} matches {line!r}"
        for line in CLEAN_LINES
        if re.search(pattern, line)
    ]
    return problems


def configarr_problems(rules: dict[str, dict], log_rules: dict[str, dict]) -> list[str]:
    """Each rule literal that disagrees with the CronJob and age limit the role renders."""
    docs: list[dict] = [
        as_object(d, "cronjob.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template("configarr", "cronjob.yaml")
        )
        if d
    ]
    [cronjob] = [d for d in docs if d["kind"] == "CronJob"]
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
    defaults: dict = as_object(yaml_fast.safe_load(DEFAULTS.read_text()), DEFAULTS.name)
    limit = int(defaults["configarr_k8s_max_age_hours"]) * 3600
    if f"> {limit}" not in rules[STALE]["expr"]:
        problems.append(f"{STALE}: expr lacks `> {limit}`")
    return problems + log_rule_problems(log_rules[LOGGED]["expr"], limit)


def test_the_configarr_rules_name_what_the_role_renders_is_clean():
    # fact: k8s/roles/configarr/CLAUDE.md#How the role runs: a nightly CronJob, a gate Job per revision, and the alert rules that judge the sync
    assert (
        configarr_problems(
            rules_by_name(RULES.read_text()), rules_by_name(LOG_RULES.read_text())
        )
        == []
    )


@pytest.mark.parametrize(
    ("old", "new", "alert"),
    [
        ("> 93600", "> 86400", STALE),
        ("configarr-([0-9]+|", "configarr-([0-9]+|health-[0-9]+|", FAILED),
        ("configarr-([0-9]+|deploy-gate-", "configarr-(.+|deploy-gate-", STALE),
        ("[26h]", "[24h]", LOGGED),
        ("offset 26h", "offset 50h", LOGGED),
        (r"^[^\w]*(error|fatal)\b", r"(error|fatal)", LOGGED),
    ],
)
def test_a_renamed_job_or_retuned_limit_is_flagged(old, new, alert):
    path = LOG_RULES if alert == LOGGED else RULES
    text = path.read_text()
    # Replace only inside the named rule, so a literal shared by two rules cannot hide it.
    head, _, tail = text.partition(f"- alert: {alert}\n")
    body, sep, rest = tail.partition("      - alert:")
    assert old in body, (alert, old)
    mutated = rules_by_name(
        head + f"- alert: {alert}\n" + body.replace(old, new) + sep + rest
    )
    rules = rules_by_name(RULES.read_text())
    log_rules = rules_by_name(LOG_RULES.read_text())
    if alert == LOGGED:
        log_rules = mutated
    else:
        rules = mutated
    assert configarr_problems(rules, log_rules)
