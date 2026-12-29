"""`pods.yaml` names the objects the roles render, and its CronJob rules fit every CronJob.

The rule file is plain YAML, so each `check` label and Deployment name is a literal that mirrors
a rendered manifest or a constant in a script. A Deployment that changed name would leave a rule
reading an object that no longer exists and staying quiet. The CronJob rules read every
CronJob, so each rendered one must run daily, end inside the hold, and map to its role.
`test_pod_producer_rule_literals.py` does the same for `pod-producers.yaml`.

Run: uv run pytest tests/services/alert_rules/test_pods_rule_literals.py
"""

import re

import pytest
from _helpers import K8S_ROLES
from _k8s_render import render_role_template, rendered_docs
from lib import yaml_fast
from lib.json_types import as_object

RULES = K8S_ROLES / "observability" / "files" / "rules" / "pods.yaml"
AUTOFIX = K8S_ROLES / "autofix-bridge" / "files" / "autofix.py"
MAPPING = K8S_ROLES / "observability" / "files" / "rules" / "workload-service.yaml"
MUST_FIND = frozenset(
    {"karakeep-archive-pruner", "longhorn-seed", "n8n-export", "zot-tagger"}
)


def rules_by_name(text: str) -> dict[str, dict]:
    doc: dict = as_object(yaml_fast.safe_load(text), "rules")
    [group] = doc["groups"]
    return {rule["alert"]: rule for rule in group["rules"]}


def rendered(role: str, template: str) -> list[dict]:
    return [
        as_object(d, template)
        for d in yaml_fast.safe_load_all(render_role_template(role, template))
        if d
    ]


def expr(rules: dict[str, dict], alert: str) -> str:
    return " ".join(str(rules[alert]["expr"]).split())


def object_problems(rules: dict[str, dict]) -> list[str]:
    """Each rule fragment that disagrees with the role, manifest or script it mirrors."""
    problems = []

    def need(alert: str, fragments: list[str]) -> None:
        problems.extend(
            f"{alert}: expr lacks `{f}`"
            for f in fragments
            if f not in expr(rules, alert)
        )

    # autofix-bridge: the `check` label autofix.py exports, and the scrape job the entry renders.
    [check] = re.findall(r'^CHECK = "([a-z-]+)"', AUTOFIX.read_text(), flags=re.M)
    for alert in ("ArrAutoBlockFailing",):
        need(alert, [f'check="{check}"', 'job="autofix-bridge"'])
    for alert in ("AutofixBridgeDown", "AutofixBridgeStale"):
        need(alert, ['job="autofix-bridge"'])

    # cloudflare-ddns: the Deployment, by the name the builder renders.
    [updater] = [
        d["metadata"]["name"]
        for d in rendered("cloudflare-ddns", "deployment.yaml")
        if d["kind"] == "Deployment"
    ]
    need("CloudflareDdnsUnavailable", [f'deployment="{updater}"'])

    return problems


def hold_seconds(hold: str) -> int:
    """Seconds in a `for:` duration of one `<n>s`, `<n>m` or `<n>h` term."""
    found = re.fullmatch(r"(\d+)([smh])", hold)
    assert found, hold
    number, unit = found.groups()
    return int(number) * {"s": 1, "m": 60, "h": 3600}[unit]


def rendered_cronjobs() -> dict[str, tuple[str, dict]]:
    """Each CronJob the roles render, by name, with its role and spec."""
    return {
        doc["metadata"]["name"]: (role, doc["spec"])
        for role, _, doc in rendered_docs()
        if doc.get("kind") == "CronJob"
    }


def cronjob_problems(
    rules: dict[str, dict], mapping: str, cronjobs: dict[str, tuple[str, dict]]
) -> list[str]:
    """Each CronJob that a CronJob rule would judge wrongly."""
    skipped = re.search(r'cronjob!~"([^"]+)"', expr(rules, "CronJobFailed"))
    unscheduled = re.search(r'cronjob!~"([^"]+)"', expr(rules, "CronJobNeverScheduled"))
    suffix = re.search(r'"service", "\$1", "cronjob", "([^"]+)"', mapping)
    assert skipped and unscheduled and suffix, (
        "an exclusion list or the mapping regex cannot be read"
    )
    hold = hold_seconds(rules["CronJobFailed"]["for"])
    problems = []
    for name, (role, spec) in sorted(cronjobs.items()):
        daily = spec["schedule"].split()[2:] == ["*"] * 3
        if not daily and not re.fullmatch(unscheduled[1], name):
            problems.append(
                f"{name}: does not run daily, so CronJobNeverScheduled would fire"
            )
        if re.fullmatch(skipped[1], name):
            continue
        if not daily:
            problems.append(f"{name}: does not run daily, so CronJobStale would fire")
        deadline = spec["jobTemplate"]["spec"].get("activeDeadlineSeconds")
        if deadline is None or deadline >= hold:
            problems.append(
                f"{name}: deadline {deadline} is not inside the {hold}s hold"
            )
        found = re.fullmatch(suffix[1], name)
        if not found or found[1] != role:
            problems.append(f"{name}: its service is not its role {role!r}")
    return problems


def cronjob_mapping() -> str:
    doc: dict = as_object(yaml_fast.safe_load(MAPPING.read_text()), MAPPING.name)
    [rule] = [
        r
        for r in doc["groups"][0]["rules"]
        if r["record"] == "homelab:cronjob_service:info"
    ]
    return " ".join(rule["expr"].split())


def test_every_rendered_cronjob_fits_the_two_cronjob_rules():
    # fact: k8s/roles/karakeep/CLAUDE.md#A failed or missing nightly pruner run pages
    cronjobs = rendered_cronjobs()
    assert MUST_FIND <= set(cronjobs), sorted(cronjobs)
    rules = rules_by_name(RULES.read_text())
    assert cronjob_problems(rules, cronjob_mapping(), cronjobs) == []


@pytest.mark.parametrize(
    ("name", "role", "schedule", "deadline", "flagged"),
    [
        ("n8n-export", "n8n", "0 2 * * 0", 900, "does not run daily"),
        ("n8n-export", "n8n", "0 2 * * *", None, "deadline None"),
        ("n8n-export", "n8n", "0 2 * * *", 14400, "deadline 14400"),
        ("n8n-backup", "n8n", "0 2 * * *", 900, "its service is not its role"),
    ],
)
def test_a_cronjob_the_rules_would_misjudge_is_flagged(
    name, role, schedule, deadline, flagged
):
    job = {"spec": {"activeDeadlineSeconds": deadline}}
    cronjobs = {name: (role, {"schedule": schedule, "jobTemplate": job})}
    rules = rules_by_name(RULES.read_text())
    problems = cronjob_problems(rules, cronjob_mapping(), cronjobs)
    assert problems and all(flagged in p for p in problems), problems


def test_the_rules_name_what_the_roles_and_the_script_render():
    assert object_problems(rules_by_name(RULES.read_text())) == []


LOKI_RULES = K8S_ROLES / "loki-homelab" / "files" / "rules" / "homelab-logs.yaml"
DDNS_LOG_RULES = {
    "CloudflareDdnsUpdateSilent": "cloudflare-ddns",
}


def loki_ddns_rules(text: str) -> dict[str, dict]:
    doc: dict = as_object(yaml_fast.safe_load(text), "rules")
    [group] = doc["groups"]
    return {r["alert"]: r for r in group["rules"] if r["alert"] in DDNS_LOG_RULES}


def log_rule_problems(rules: dict[str, dict], deployments: set[str]) -> list[str]:
    """Each cloudflare-ddns LogQL rule that is shadow or names a pod no Deployment owns."""
    problems = [f"{a}: missing" for a in DDNS_LOG_RULES if a not in rules]
    for alert, rule in rules.items():
        if "shadow" in rule["labels"]:
            problems.append(f"{alert}: shadow")
        pods = re.findall(r'pod=~"([^"]*)"', rule["expr"])
        if (
            pods != [f"{DDNS_LOG_RULES[alert]}-.*"]
            or DDNS_LOG_RULES[alert] not in deployments
        ):
            problems.append(
                f"{alert}: pod regex {pods} starts no rendered Deployment name"
            )
    return problems


def test_the_cloudflare_ddns_log_rules_page_and_name_a_rendered_deployment():
    deployments = {
        d["metadata"]["name"]
        for d in rendered("cloudflare-ddns", "deployment.yaml")
        if d["kind"] == "Deployment"
    }
    assert deployments == set(DDNS_LOG_RULES.values())
    rules = loki_ddns_rules(LOKI_RULES.read_text())
    assert log_rule_problems(rules, deployments) == []
    # The red proof: a renamed Deployment leaves the rule selecting no stream.
    assert log_rule_problems(rules, {"cloudflare-ddns-main"}) != []
    # And a rule that regains `shadow` pages nobody.
    shadowed = {
        alert: {**rule, "labels": {**rule["labels"], "shadow": "true"}}
        for alert, rule in rules.items()
    }
    assert log_rule_problems(shadowed, deployments) != []


# favonia 1.18.0's wording, from internal/setter/setter.go and internal/api/cloudflare_records.go.
DDNS_FAILED_LINES = (
    "Could not confirm update of A records for wireguard.example.org; "
    "the records might be inconsistent",
    "Failed to retrieve A records for valheim.example.org: timeout",
    "Failed to find the zone for valheim.example.org; will try again",
)
DDNS_OK_LINES = (
    "The A records for valheim.example.org are already up to date",
    "Updated an outdated A record for wireguard.example.org (ID: abc)",
    "Added a new A record for wireguard.example.org (ID: abc)",
)


def test_the_cloudflare_ddns_failure_rule_matches_favonia_failures_on_the_updater_pod():
    # fact: k8s/roles/cloudflare-ddns/CLAUDE.md#Notable
    doc: dict = as_object(yaml_fast.safe_load(LOKI_RULES.read_text()), "rules")
    [group] = doc["groups"]
    [rule] = [r for r in group["rules"] if r["alert"] == "CloudflareDdnsUpdateFailing"]
    filter_match = re.search(r"\|~ `([^`]+)`", rule["expr"])
    pod_match = re.search(r'pod=~"([^"]+)"', rule["expr"])
    assert filter_match and pod_match, rule["expr"]
    line_filter = re.compile(filter_match[1])
    assert [line for line in DDNS_FAILED_LINES if not line_filter.search(line)] == []
    assert [line for line in DDNS_OK_LINES if line_filter.search(line)] == []
    pods = re.compile(pod_match[1])
    for deployment in DDNS_LOG_RULES.values():
        assert pods.fullmatch(f"{deployment}-5d8f7c9b4-x2x7q"), deployment
    assert "shadow" not in rule["labels"]


@pytest.mark.parametrize(
    ("old", "new", "alert"),
    [
        ('check="arr-autoblock"', 'check="arr-auto-block"', "ArrAutoBlockFailing"),
        (
            'deployment="cloudflare-ddns"',
            'deployment="cloudflare-dns"',
            "CloudflareDdnsUnavailable",
        ),
    ],
)
def test_a_renamed_object_or_retuned_limit_is_flagged(old, new, alert):
    text = RULES.read_text()
    # Replace only inside the named rule, so a literal shared by two rules cannot hide it.
    head, _, tail = text.partition(f"- alert: {alert}\n")
    body, sep, rest = tail.partition("      - alert:")
    assert old in body, (alert, old)
    mutated = head + f"- alert: {alert}\n" + body.replace(old, new) + sep + rest
    problems = object_problems(rules_by_name(mutated))
    assert any(p.startswith(alert) for p in problems), problems
