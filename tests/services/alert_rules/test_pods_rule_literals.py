"""`pods.yaml` names the objects the B7 roles render, at the limit their schedule implies.

The rule file is plain YAML, so each `check` label, Deployment name, ConfigMap name, CronJob name
and age limit is a literal that mirrors a role default, a rendered manifest or a constant in a
script (M1 convention 1). A role that renamed its verdict ConfigMap, a Deployment that changed
name, or a retuned schedule would leave a shadow rule reading an object that no longer exists
and staying quiet. M6 batch B7. `test_pod_producer_rule_literals.py` does the same for B6b's
`pod-producers.yaml`.

Run: uv run pytest tests/services/alert_rules/test_pods_rule_literals.py
"""

import re

import pytest
from _helpers import K8S_ROLES
from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object

RULES = K8S_ROLES / "observability" / "files" / "rules" / "pods.yaml"
AUTOFIX = K8S_ROLES / "autofix-bridge" / "files" / "autofix.py"
PERIODS = (
    3  # one missed run is slow, two is hung, the third is the first that is not noise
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


def daily_period_seconds(schedule: str) -> int:
    """Seconds between runs of a `M H * * *` schedule, the only shape pi-peer-backup uses."""
    minute, hour, *rest = schedule.split()
    assert minute.isdigit() and hour.isdigit() and rest == ["*"] * 3, schedule
    return 86400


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

    # cloudflare-ddns: both Deployments, by the names the builder renders.
    deployments = sorted(
        d["metadata"]["name"]
        for template in ("deployment-direct.yaml", "deployment-proxied.yaml")
        for d in rendered("cloudflare-ddns", template)
        if d["kind"] == "Deployment"
    )
    need("CloudflareDdnsUnavailable", [f'deployment="{name}"' for name in deployments])
    if not re.search(
        r'deployment=~"cloudflare-ddns-\(direct\|proxied\)"',
        expr(rules, "CloudflareDdnsUnavailable"),
    ):
        problems.append(
            "CloudflareDdnsUnavailable: the regex arm names neither Deployment"
        )

    # pi-peer-backup: the verdict ConfigMap, the CronJob and its age limit.
    [cronjob] = [
        d for d in rendered("pi-peer-backup", "cronjob.yaml") if d["kind"] == "CronJob"
    ]
    [configmap] = rendered("pi-peer-backup", "verdict-configmap.yaml")
    env = {
        e["name"]: e["value"]
        for e in cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"][
            "containers"
        ][0]["env"]
        if "value" in e
    }
    name = configmap["metadata"]["name"]
    if env.get("VERDICT_CONFIGMAP") != name:
        problems.append(
            "pi-peer-backup: the script writes a ConfigMap the role does not render"
        )
    limit = PERIODS * daily_period_seconds(cronjob["spec"]["schedule"])
    need(
        "PiPeerBackupFailed",
        [f'configmap="{name}"', 'annotation_homelab_check_verdict="down"'],
    )
    need(
        "PiPeerBackupNotReporting",
        [
            f'cronjob="{cronjob["metadata"]["name"]}"',
            f"> {limit}",
            f"[{limit // 3600}h]",
        ],
    )

    # n8n-export: the CronJob and its age limit.
    [export] = [
        d for d in rendered("n8n", "cronjob-export.yaml") if d["kind"] == "CronJob"
    ]
    limit = PERIODS * daily_period_seconds(export["spec"]["schedule"])
    need(
        "N8nExportNotReporting",
        [
            f'cronjob="{export["metadata"]["name"]}"',
            f"> {limit}",
            f"[{limit // 3600}h]",
        ],
    )

    # karakeep-archive-pruner: the CronJob, its age limit, and a Failed hold past its deadline.
    [pruner] = [
        d
        for d in rendered("karakeep", "cronjob-archive-pruner.yaml")
        if d["kind"] == "CronJob"
    ]
    selector = f'cronjob="{pruner["metadata"]["name"]}"'
    limit = PERIODS * daily_period_seconds(pruner["spec"]["schedule"])
    need("KarakeepArchivePrunerFailed", [selector])
    need(
        "KarakeepArchivePrunerNotReporting",
        [selector, f"> {limit}", f"[{limit // 3600}h]"],
    )
    deadline = pruner["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"]
    hold = rules["KarakeepArchivePrunerFailed"]["for"]
    if hold_seconds(hold) <= deadline:
        problems.append(
            f"KarakeepArchivePrunerFailed: hold {hold} does not outlast the "
            f"{deadline}s deadline"
        )

    # longhorn-seed: the CronJob in its namespace, and a Failed hold past one run's deadline.
    [seed] = [
        d for d in rendered("longhorn-seed", "cronjob.yaml") if d["kind"] == "CronJob"
    ]
    need(
        "LonghornSeedFailed",
        [
            f'namespace="{seed["metadata"]["namespace"]}", '
            f'cronjob="{seed["metadata"]["name"]}"'
        ],
    )
    deadline = seed["spec"]["jobTemplate"]["spec"]["activeDeadlineSeconds"]
    hold = rules["LonghornSeedFailed"]["for"]
    if hold_seconds(hold) <= deadline:
        problems.append(
            f"LonghornSeedFailed: hold {hold} does not outlast the {deadline}s deadline"
        )
    return problems


def hold_seconds(hold: str) -> int:
    """Seconds in a `for:` duration of one `<n>s`, `<n>m` or `<n>h` term."""
    found = re.fullmatch(r"(\d+)([smh])", hold)
    assert found, hold
    number, unit = found.groups()
    return int(number) * {"s": 1, "m": 60, "h": 3600}[unit]


def test_the_rules_name_what_the_roles_and_the_script_render():
    # fact: k8s/roles/karakeep/CLAUDE.md#A failed or missing nightly pruner run pages
    assert object_problems(rules_by_name(RULES.read_text())) == []


LOKI_RULES = K8S_ROLES / "loki-homelab" / "files" / "rules" / "homelab-logs.yaml"
DDNS_LOG_RULES = {
    "CloudflareDdnsDirectUpdateSilent": "cloudflare-ddns-direct",
    "CloudflareDdnsProxiedUpdateSilent": "cloudflare-ddns-proxied",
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
        for template in ("deployment-direct.yaml", "deployment-proxied.yaml")
        for d in rendered("cloudflare-ddns", template)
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


def test_the_cloudflare_ddns_failure_rule_matches_favonia_failures_on_both_pods():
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


def test_the_rules_find_every_named_alert():
    # The named members: a rule table that lost an alert would pass an empty loop.
    assert set(rules_by_name(RULES.read_text())) == {
        "ArrAutoBlockFailing",
        "AutofixBridgeDown",
        "AutofixBridgeStale",
        "CloudflareDdnsUnavailable",
        "KarakeepArchivePrunerFailed",
        "KarakeepArchivePrunerNotReporting",
        "LonghornSeedFailed",
        "N8nExportNotReporting",
        "PiPeerBackupFailed",
        "PiPeerBackupNotReporting",
    }


@pytest.mark.parametrize(
    ("old", "new", "alert"),
    [
        ('check="arr-autoblock"', 'check="arr-auto-block"', "ArrAutoBlockFailing"),
        (
            'configmap="pi-peer-backup-verdict"',
            'configmap="pi-peer-backup-verdicts"',
            "PiPeerBackupFailed",
        ),
        ("> 259200", "> 172800", "PiPeerBackupNotReporting"),
        ("[72h]", "[48h]", "PiPeerBackupNotReporting"),
        ('cronjob="n8n-export"', 'cronjob="n8n-exports"', "N8nExportNotReporting"),
        ("> 259200", "> 172800", "N8nExportNotReporting"),
        (
            'cronjob="karakeep-archive-pruner"',
            'cronjob="karakeep-pruner"',
            "KarakeepArchivePrunerFailed",
        ),
        ("for: 1h", "for: 5m", "KarakeepArchivePrunerFailed"),
        (
            'cronjob="karakeep-archive-pruner"',
            'cronjob="karakeep-pruner"',
            "KarakeepArchivePrunerNotReporting",
        ),
        ("[72h]", "[48h]", "KarakeepArchivePrunerNotReporting"),
        (
            'cronjob="longhorn-seed"',
            'cronjob="longhorn-seeds"',
            "LonghornSeedFailed",
        ),
        ('namespace="longhorn-system"', 'namespace="homelab"', "LonghornSeedFailed"),
        ("for: 3h", "for: 5m", "LonghornSeedFailed"),
        (
            'deployment="cloudflare-ddns-proxied"',
            'deployment="cloudflare-ddns-proxy"',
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
