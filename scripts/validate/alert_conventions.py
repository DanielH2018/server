"""Hold the observability role's Prometheus rule files to the conventions promtool cannot check.

promtool accepts a rule that pages nobody useful, and a rule file that never reaches
Prometheus. `rule_problems` holds the role's rule files to these conventions:

- every rule file parses, and holds one group named like the file;
- the stems in `files/rules/`, `observability_rule_groups` and the rendered `prometheus-rules`
  ConfigMap's keys are one set, because a file the list does not name never reaches the
  ConfigMap. `GROUP_FLOOR` names the groups the run must find;
- every alert carries a literal `severity` from `SEVERITIES`, and `shadow` is absent or
  `"true"`;
- every alert carries a `service` from one of two sources:
    - a literal label;
    - the join shape (`service_from_mapping`): a `group_left(service)` join to a recording rule
      that maps a workload or a scrape job to its service, with a `label_replace` that maps
      what the join misses to `service="unmapped"`.
  A literal label may be `lib.host_alerts.HOST_SERVICE`, which renders the alerting series'
  `origin`, so a case that asserts any host asserts it, or `TARGET_SERVICE`, which renders the
  `service` a probe target sets. `validate_lib.host_rules` holds both templates;
- exactly one rule is named `Watchdog`, in `alerting-meta`, with the expression `vector(1)`.
  The C7 health gate excludes that name, so a second one would be hidden from every gate, and
  with none nothing pings the `alertmanager-watchdog` check on Healthchecks.io. Every other
  alert's expression names a metric (`names_a_metric`), because a constant expression fires
  forever;
- no rule, rule test or Alertmanager template source holds `${`. The rendered
  `alertmanager.yml` is outside this, because it carries placeholders by design;
- a test case fires every alert, and one asserts each rule's own `service` and `severity`. A
  rule also passes on the case of a rule that shares its name and its `rule_shape`, such as the
  copy for another host. The cases of `<stem>.test.yaml` and of any `<stem>.<part>.test.yaml`
  count together (`rule_test_stem`). One limit: `FluxControllerDown`
  and `GhcrMirrorPullNotReporting` each have two rules that
  share name, service and severity, so an edit to one of such a pair can still pass;
- no test group costs more than `MAX_GROUP_EVALUATIONS` rule evaluations, its steps times its
  rule file's rules (`evaluation_problems`);
- each test file whose rule file holds an alert has a case with no input series that fires an
  alert other than the Watchdog. A family whose series vanish otherwise evaluates to nothing
  and stays quiet, and the Watchdog fires on any input, so it proves nothing about the family.
  A file in `ZERO_SERIES_COVER` has no such case; the alert the table names, in another file,
  fires on no input in its place.

`scripts/validate/alert_rules.py` runs `rule_problems` before its tool phase, with the rule
groups and the ConfigMap keys it reads from the role's render. This module renders nothing.
"""

import re
from collections.abc import Mapping
from pathlib import Path

import yaml

from lib import prom_duration, yaml_fast
from lib.host_alerts import HOST_SERVICE, TARGET_SERVICE
from lib.repo_paths import K8S_ROLES
from validate.validate_lib.rule_test_parts import group_cost

ROLE_DIR = K8S_ROLES / "observability"
RULES_DIR = ROLE_DIR / "files" / "rules"
RULE_TESTS_DIR = ROLE_DIR / "tests" / "rules"

# The other member a run must find is the one `Watchdog`, which `watchdog_problems` requires.
RULES_CONFIGMAP = "prometheus-rules"
GROUP_FLOOR = frozenset({"alerting-meta"})
RULE_TEST_SUFFIX = ".test.yaml"
# Rule evaluations per test group: 35-70s of promtool on four CPUs of daniel-server.
MAX_GROUP_EVALUATIONS = 250_000

SEVERITIES = frozenset({"critical", "warning", "info"})

# The join takes `service` from a mapping's recording rule, with a fallback for an alert whose
# workload or scrape job the mapping misses; without it the alert is dropped.
SERVICE_JOIN = re.compile(
    r"group_left\s*\(\s*service\s*\)[\s(]*"
    r"homelab:(?:cronjob|deployment|daemonset|pod|scrape_job)_service:info\b"
)
SERVICE_FALLBACK = re.compile(r'"service"\s*,\s*"unmapped"\s*,\s*""\s*,\s*""')
WATCHDOG = "Watchdog"
WATCHDOG_GROUP = "alerting-meta"
WATCHDOG_EXPR = "vector(1)"
# The rule files with no alert that fires on no input, each with the rule file and alert that
# do it for them. A lost host takes its expected-check list with it, so CheckNotReporting fires
# as a critical and names the host.
ZERO_SERIES_COVER = {
    "hosts": ("expected-checks", "CheckNotReporting"),
    "scrape-targets": ("expected-checks", "CheckNotReporting"),
    "smart": ("expected-checks", "CheckNotReporting"),
}

# These files must hold no `${`: Flux's substitution would rewrite it, so the rendered ConfigMap
# would differ from what promtool checked.
TEMPLATES_FILE = ROLE_DIR / "files" / "alertmanager" / "homelab.tmpl"
FLUX_PLACEHOLDER = "${"

PROMQL_STRING = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'|`[^`]*`')
PROMQL_BRACES = re.compile(r"\{[^}]*\}")
PROMQL_RANGE = re.compile(r"\[[^\]]*\]")
PROMQL_LABEL_LIST = re.compile(
    r"\b(?:by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)"
)
PROMQL_IDENTIFIER = re.compile(r"(?<![\w.:])([A-Za-z_:][\w:]*)(\s*\()?")
PROMQL_KEYWORDS = frozenset(
    {
        "and",
        "or",
        "unless",
        "bool",
        "offset",
        "by",
        "without",
        "on",
        "ignoring",
        "group_left",
        "group_right",
        "inf",
        "nan",
        "atan2",
    }
)


def names_a_metric(expr: str) -> bool:
    """Whether a PromQL expression names a metric, read lexically.

    An identifier that is not a keyword and is not followed by `(` is a metric name once the
    string literals, label matchers, ranges and label lists are gone. The read can miss a
    constant expression written in an unusual form; the Watchdog check does not depend on it,
    because that one matches the rule's name exactly.
    """
    text = PROMQL_STRING.sub(" ", expr)
    text = PROMQL_BRACES.sub(" ", text)
    text = PROMQL_RANGE.sub(" ", text)
    text = PROMQL_LABEL_LIST.sub(" ", text)
    return any(
        not call and name.lower() not in PROMQL_KEYWORDS
        for name, call in PROMQL_IDENTIFIER.findall(text)
    )


def service_from_mapping(expr: str) -> str | None:
    """Why an alert with no literal `service` fails to take one from its expression, or None.

    Read lexically, like `names_a_metric`: the expression must join a service mapping's
    recording rule with `group_left(service)` and map what the join misses to
    `service="unmapped"`.
    """
    if not SERVICE_JOIN.search(expr):
        return "carries no service label, so no health gate reads it"
    if not SERVICE_FALLBACK.search(expr):
        return (
            'takes service from a mapping join with no service="unmapped" '
            "fallback, so a missing mapping silences it"
        )
    return None


JOB_MATCHER = re.compile(r'(?<![\w.])job\s*(=~|!~|!=|=)\s*"((?:[^"\\]|\\.)*)"')


def rule_shape(rule: Mapping) -> tuple[str, str, str, str]:
    """What one alerting rule does, apart from the service and the jobs it does it for.

    Two copies of one rule for different services or hosts have equal shapes, so a test of one
    covers the other. An `origin` that is not the rule's own service stays in the shape, and so
    does a negative `job` matcher.

    Returns:
        The normalised expression, `for`, `keep_firing_for` and `severity`.
    """
    labels = rule.get("labels") or {}
    numbers = {}

    def number_job(match: re.Match[str]) -> str:
        operator, value = match.groups()
        if operator.startswith("!"):
            return match[0]
        return f"job=<{numbers.setdefault(value, len(numbers) + 1)}>"

    expr = JOB_MATCHER.sub(number_job, " ".join(str(rule.get("expr", "")).split()))
    if service := labels.get("service"):
        expr = expr.replace(service, "<service>")
    return (
        expr,
        str(rule.get("for", "")),
        str(rule.get("keep_firing_for", "")),
        str(labels.get("severity", "")),
    )


def _load_yaml(path: Path) -> tuple[object, str | None]:
    """The parsed file, or None and the parse error."""
    try:
        return yaml_fast.safe_load(path.read_text()), None
    except yaml.YAMLError as err:
        return None, f"{path.name}: does not parse: {err}"


def _rules(doc: object) -> list[tuple[str | None, dict]]:
    """Every rule, alerting and recording, in a parsed rule file, as (group name, rule) pairs."""
    groups = doc.get("groups") if isinstance(doc, dict) else None
    return [
        (group.get("name"), rule)
        for group in groups or []
        if isinstance(group, dict)
        for rule in group.get("rules") or []
        if isinstance(rule, dict)
    ]


def _alerts(doc: object) -> list[tuple[str | None, dict]]:
    """Every alerting rule in a parsed rule file, as (group name, rule) pairs."""
    return [(group, rule) for group, rule in _rules(doc) if "alert" in rule]


def group_list_problems(
    stems: set[str],
    groups: list[str],
    keys: set[str],
    floor: frozenset[str] = GROUP_FLOOR,
    list_name: str = "observability_rule_groups",
    configmap: str = RULES_CONFIGMAP,
    rules_path: str = "files/rules",
) -> list[str]:
    """A problem for each group the rule directory, the list and the ConfigMap disagree on.

    The defaults describe the observability role's Prometheus rules. `alert_rules.py` passes
    the loki-homelab ruler's names for its LogQL rules.

    Args:
        stems: The rule files' names without `.yaml`.
        groups: The role default that lists the groups, such as `observability_rule_groups`.
        keys: The rendered rules ConfigMap's data keys.
        floor: The groups the run must find.
        list_name: The role default's name, for the messages.
        configmap: The rules ConfigMap's name, for the messages.
        rules_path: The rule directory, for the messages.
    """
    problems = [
        f"rule group {group}: no {rules_path}/{group}.yaml, so nothing checks the group "
        "a monitoring slice plan requires"
        for group in sorted(floor - stems)
    ]
    rendered = {key.removesuffix(".yaml") for key in keys}
    for stem in sorted(stems - set(groups)):
        problems.append(
            f"{rules_path}/{stem}.yaml: {list_name} does not name it, so it never "
            f"reaches the {configmap} ConfigMap. Add the group to the list."
        )
    for group in sorted(set(groups) - stems):
        problems.append(
            f"{list_name} names {group}, and {rules_path}/{group}.yaml does not exist"
        )
    for group in sorted((stems & set(groups)) ^ rendered):
        problems.append(
            f"rule group {group}: the rendered {configmap} ConfigMap and "
            f"{list_name} disagree on it"
        )
    return problems


def rule_file_problems(stem: str, doc: object) -> list[str]:
    """A problem for each convention one parsed rule file breaks on its own.

    Args:
        stem: The rule file's name without `.yaml`.
        doc: The parsed rule file.
    """
    groups = doc.get("groups") if isinstance(doc, dict) else None
    names = [g.get("name") for g in groups or [] if isinstance(g, dict)]
    problems = []
    if names != [stem]:
        problems.append(
            f"files/rules/{stem}.yaml: holds the groups {names}, not one group named {stem}"
        )
    for _group, rule in _alerts(doc):
        name = rule["alert"]
        labels = rule.get("labels") or {}
        if labels.get("severity") not in SEVERITIES:
            problems.append(
                f"{stem}/{name}: severity is {labels.get('severity')!r}, not a literal one of "
                f"{sorted(SEVERITIES)}"
            )
        if not labels.get("service") and (
            reason := service_from_mapping(str(rule.get("expr", "")))
        ):
            problems.append(f"{stem}/{name}: {reason}")
        if "shadow" in labels and labels["shadow"] != "true":
            problems.append(
                f'{stem}/{name}: shadow is {labels["shadow"]!r}; it is absent or "true"'
            )
        if name != WATCHDOG and not names_a_metric(str(rule.get("expr", ""))):
            problems.append(
                f"{stem}/{name}: the expression {rule.get('expr')!r} names no metric, so the "
                f"alert fires forever. Only the one {WATCHDOG} may do that."
            )
    return problems


def watchdog_problems(docs: Mapping[str, object]) -> list[str]:
    """A problem unless exactly one rule is the Watchdog, in its group, as `vector(1)`.

    Args:
        docs: Each parsed rule file, by stem.
    """
    found = [
        (stem, group, rule)
        for stem, doc in docs.items()
        for group, rule in _alerts(doc)
        if rule["alert"] == WATCHDOG
    ]
    if not found:
        return [
            f"no rule is named {WATCHDOG}, so nothing pings the alertmanager-watchdog check on "
            f"Healthchecks.io. It belongs in the {WATCHDOG_GROUP} group as {WATCHDOG_EXPR!r}."
        ]
    if len(found) > 1:
        return [
            f"{len(found)} rules are named {WATCHDOG}, in {sorted(s for s, _, _ in found)}. "
            "The health gate excludes that name, so every one but the real Watchdog would be "
            "hidden from it."
        ]
    return [
        f"{stem}/{WATCHDOG}: must sit in the {WATCHDOG_GROUP} group with the expression "
        f"{WATCHDOG_EXPR!r}, not in {group} with {str(rule.get('expr')).strip()!r}"
        for stem, group, rule in found
        if group != WATCHDOG_GROUP or str(rule.get("expr")).strip() != WATCHDOG_EXPR
    ]


def placeholder_problems(paths: list[Path]) -> list[str]:
    """A problem for each source file that holds `${`."""
    return [
        f"{path.relative_to(path.parents[2])}: holds `{FLUX_PLACEHOLDER}`. PromQL, promtool "
        "tests and Go templates have no such syntax, and Flux's substitution would rewrite it."
        for path in paths
        if FLUX_PLACEHOLDER in path.read_text()
    ]


def unasserted_rules(
    rules: list[dict], asserted: set[tuple[str, str, str]]
) -> list[dict]:
    """The rules whose own service and severity no test case asserts, for them or a twin.

    A twin is a rule with the same name and the same `rule_shape`.

    Args:
        rules: The alerting rules of one rule file.
        asserted: The (alert name, service, severity) of each `exp_alerts` entry that lists both
            labels.
    """

    def is_asserted(rule: dict) -> bool:
        labels = rule.get("labels") or {}
        service = labels.get("service")
        return any(
            (name, severity) == (rule["alert"], labels.get("severity"))
            and (
                service in (None, found)
                or (service in (HOST_SERVICE, TARGET_SERVICE) and found)
            )
            for name, found, severity in asserted
        )

    covered = {(rule["alert"], rule_shape(rule)) for rule in rules if is_asserted(rule)}
    return [rule for rule in rules if (rule["alert"], rule_shape(rule)) not in covered]


def zero_series_alerts(tests: object) -> set[str]:
    """The alerts, bar the Watchdog, that a case with no input series fires."""
    cases = (tests.get("tests") if isinstance(tests, dict) else None) or []
    return {
        check.get("alertname")
        for case in cases
        if isinstance(case, dict) and not case.get("input_series")
        for check in case.get("alert_rule_test") or []
        if check.get("exp_alerts")
    } - {WATCHDOG}


def zero_series_cover_problems(
    tests: Mapping[str, object], cover: Mapping[str, tuple[str, str]]
) -> list[str]:
    """A problem for each `ZERO_SERIES_COVER` row that does not hold, or is not needed.

    Args:
        tests: Each rule file's cases by stem. A row whose stem is not here is skipped.
        cover: Each exempt stem with the stem and alert that fire on no input for it.
    """
    problems = []
    for stem, (other, alert) in cover.items():
        if stem not in tests:
            continue
        if zero_series_alerts(tests[stem]):
            problems.append(
                f"tests/rules/{stem}{RULE_TEST_SUFFIX}: fires an alert on no input, so delete "
                "its ZERO_SERIES_COVER row"
            )
        if alert not in zero_series_alerts(tests.get(other)):
            problems.append(
                f"ZERO_SERIES_COVER[{stem!r}]: {other}/{alert} has no case with empty "
                f"input_series that fires it, so nothing covers {stem}'s lost series"
            )
    return problems


def rule_test_problems(stem: str, rules: list[dict], tests: object) -> list[str]:
    """A problem for each alert no case fires or asserts, and for no zero-series case.

    Args:
        stem: The rule file's name without `.yaml`.
        rules: The alerting rules that rule file holds.
        tests: The cases of every test file for `stem`, under `tests`, or None when it has none.
    """
    if not rules:
        return []
    if tests is None:
        return [
            f"files/rules/{stem}.yaml holds alerts and tests/rules/{stem}{RULE_TEST_SUFFIX} "
            "does not exist"
        ]
    cases = [
        case
        for case in (tests.get("tests") if isinstance(tests, dict) else None) or []
        if isinstance(case, dict)
    ]
    fired = set()
    asserted = set()
    for case in cases:
        for check in case.get("alert_rule_test") or []:
            expected = check.get("exp_alerts") or []
            if not expected:
                continue
            fired.add(check.get("alertname"))
            for alert in expected:
                labels = alert.get("exp_labels") or {}
                if {"service", "severity"} <= set(labels):
                    asserted.add(
                        (check.get("alertname"), labels["service"], labels["severity"])
                    )
    alerts = [rule["alert"] for rule in rules]
    problems = [
        f"{stem}/{name}: no test case fires it" for name in alerts if name not in fired
    ]
    problems += [
        f"{stem}/{rule['alert']} for service "
        f"{(rule.get('labels') or {}).get('service', 'from its expression')}: no firing case "
        "asserts both its service and severity labels, and no tested rule of that name differs "
        "from it only in service and job"
        for rule in unasserted_rules(rules, asserted)
        if rule["alert"] in fired
    ]
    if not zero_series_alerts(tests) and stem not in ZERO_SERIES_COVER:
        problems.append(
            f"tests/rules/{stem}{RULE_TEST_SUFFIX}: no case with empty input_series fires an "
            f"alert other than the {WATCHDOG}. A family whose series vanish otherwise "
            "evaluates to nothing and stays quiet."
        )
    return problems


def evaluation_problems(
    name: str, cases: list, interval: float, rules: int
) -> list[str]:
    """A problem for each test group costing more than `MAX_GROUP_EVALUATIONS` rule evaluations.

    The nightly `alert_rules.py --every-rule` evaluates every rule in `rule_files` at each
    `evaluation_interval` step up to a group's last eval time, and `split_rule_test` never splits
    a group, so the costliest group sets that run's wall time.

    Args:
        name: The test file's name.
        cases: Its `tests:` groups.
        interval: Its `evaluation_interval`, in seconds.
        rules: How many rules its rule file holds.
    """
    problems = []
    for index, group in enumerate(cases):
        steps = int(group_cost(group) // interval)
        if steps * rules > MAX_GROUP_EVALUATIONS:
            problems.append(
                f"tests/rules/{name}: test group {index + 1} evaluates {rules} rules at "
                f"{steps} steps, over the cap of {MAX_GROUP_EVALUATIONS} evaluations. Move a "
                "case whose deadline runs to days into a `<stem>.weekly.test.yaml` that steps "
                "once an hour."
            )
    return problems


def rule_test_stem(path: Path) -> str:
    """The stem of the rule file a test file covers.

    `host-checks.test.yaml` and `host-checks.weekly.test.yaml` both cover `host-checks`. A
    second test file exists because `evaluation_interval` is file-wide: a case with a deadline
    of days steps once an hour in its own file rather than 10,000 times at one minute.
    """
    return path.name.removesuffix(RULE_TEST_SUFFIX).split(".", 1)[0]


def rule_problems(
    groups: list[str],
    keys: set[str],
    rules_dir: Path = RULES_DIR,
    tests_dir: Path = RULE_TESTS_DIR,
    templates_file: Path = TEMPLATES_FILE,
) -> list[str]:
    """A problem for each rule convention the role's rule files and their tests break.

    Args:
        groups: `observability_rule_groups`.
        keys: The rendered `prometheus-rules` ConfigMap's data keys.
        rules_dir: The rule files.
        tests_dir: Their promtool tests.
        templates_file: The Alertmanager template source, checked for `${` with the rules.
    """
    rule_paths = sorted(rules_dir.glob("*.yaml"))
    test_paths = sorted(tests_dir.glob(f"*{RULE_TEST_SUFFIX}"))
    problems = placeholder_problems(
        [
            *rule_paths,
            *test_paths,
            *([templates_file] if templates_file.is_file() else []),
        ]
    )
    docs = {}
    for path in rule_paths:
        doc, err = _load_yaml(path)
        if err:
            problems.append(err)
        else:
            docs[path.stem] = doc
    problems += group_list_problems({p.stem for p in rule_paths}, groups, keys)
    problems += watchdog_problems(docs)
    tests = {}
    for path in test_paths:
        stem = rule_test_stem(path)
        if stem not in {p.stem for p in rule_paths}:
            problems.append(
                f"tests/rules/{path.name}: no files/rules/{stem}.yaml to test"
            )
        doc, err = _load_yaml(path)
        if err:
            problems.append(err)
        else:
            doc = doc if isinstance(doc, dict) else {}
            cases = doc.get("tests") or []
            tests.setdefault(stem, {"tests": []})["tests"] += cases
            interval = prom_duration.seconds(str(doc.get("evaluation_interval", "1m")))
            problems += evaluation_problems(
                path.name, cases, interval or 60, len(_rules(docs.get(stem)))
            )
    for stem, doc in docs.items():
        problems += rule_file_problems(stem, doc)
        rules = [rule for _group, rule in _alerts(doc)]
        problems += rule_test_problems(stem, rules, tests.get(stem))
    problems += zero_series_cover_problems(tests, ZERO_SERIES_COVER)
    return problems
