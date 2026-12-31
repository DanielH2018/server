"""Every alert that cites a runbook page links it as a `runbook_url` on the docs site.

The alert plane (ADR-0026) sets `runbook_url` wherever a runbook exists, and
`files/alertmanager/homelab.tmpl` prints it as the notification's `Runbook:` line. A
description that names `docs/<page>.md` gives a reader on a phone a path they cannot open, so
each such alert also carries the URL. A URL may name a section as `<page>/#<anchor>`, and the
anchor must be a heading on the page.

Every critical rule links a runbook. Every alert's description fits DESCRIPTION_CAP, warnings
included: a warning reaches Discord and, through `WarningUnresolved` after 48 hours, a phone.
The notification says what to do first, and the runbook (most often `docs/monitoring/alerting/alert-runbooks.md`)
holds the edge cases.

Every alert's summary reads `<service or host>: <what is wrong>`. The notification prints one
summary per alert, so a reader scanning a list finds the thing that broke in the same place on
every line. The subject is the rule's own `service` label, an inventory host, or the firing
series' labels (`{{ $labels.namespace }}/{{ $labels.pod }}`) where one of them names the thing
more exactly than the rule's `service` does. Every summary also fits SUMMARY_CAP once
rendered. The cap measures the text a promtool test's `exp_annotations` expects the alert to
render, because a `{{ with query ... }}` template runs to hundreds of characters of source and
renders one short line. A summary with no template, or one no test renders, is measured as
its source.

DECIDED: runbook_url is a public URL (`docs.<domain>`, never `docs.local.<domain>`, which does not
resolve off the LAN) and a literal one in each rule, because the rule files are plain YAML that
Jinja never renders.

This module pins the literal to `domain` in `estate/vars.yml`.

Run: uv run pytest tests/services/alert_rules/test_alert_runbook_urls.py
"""

import re

import pytest
from lib.estate import shared_vars
from _doc_anchors import anchors
from _helpers import K8S_ROLES
from lib import yaml_fast
from lib.host_alerts import HOST_SERVICE
from lib.inventory_lists import host_names
from lib.json_types import as_object
from lib.repo_paths import REPO

# The shipped rules of every role, Prometheus' and loki-homelab's ruler alike.
RULE_FILES = sorted(K8S_ROLES.glob("*/files/rules/*.yaml"))
RULE_TESTS = sorted(K8S_ROLES.glob("*/tests/rules/*.test.yaml"))
# Past this the notification turns into an essay on a phone; edge cases belong in the runbook.
DESCRIPTION_CAP = 300
# The query template that prints a failed check's homelab_check_detail words, and its longest
# rendering of one word, which is what a reader gets.
CAUSE = re.compile(
    r'\{\{ with printf "homelab_check_detail.*?\}\}Cause: .*?\. \{\{ end -?\}\} ?'
)
CAUSE_RENDERED = "Cause: unexplained-changes. "
# The query template that prints a failed unit's `about:` line, and the choice after it, of which
# a reader gets the branch that names the unit.
UNIT_ABOUT = re.compile(
    r'\{\{ with printf "homelab_check_info\{unit=.*?\{\{ end \}\}\{\{ end \}\}'
)
UNIT_CHOICE = re.compile(
    r"\{\{ with \$labels\.unit \}\}(.*?)\{\{ else \}\}.*?\{\{ end \}\}"
)
# The longest rendered summary, in characters: one line of a notification listing many alerts.
SUMMARY_CAP = 120
# Non-vacuity: alerts whose summary source is a query template over SUMMARY_CAP.
TEMPLATED = frozenset({"K3sNodeVersionSkew", "FluxNotReady"})
# Non-vacuity: critical rules the census must find, one of them loki-homelab's.
CRITICAL = frozenset(
    {"WANUnreachable", "HostFilesystemRemountedReadOnly", "PublicAddressUnreachable"}
)
DOCS = REPO / "docs"
# Archived design docs explain why a rule exists; they are not where a paged reader goes.
CITED_PAGE = re.compile(r"(?<![\w/.-])docs/((?!archive/)[\w/-]+)\.md\b")
_LABEL = r"\{\{ \$labels\.\w+ \}\}"
# A summary's subject and the `: ` that ends it: one name, or label values joined by `/`.
SUBJECT = re.compile(rf"(?:(?P<name>[\w.-]+)|{_LABEL}(?:/{_LABEL})*): \S")


def _base_url() -> str:
    return f"https://docs.{shared_vars()['domain']}/"


def _alerts() -> list[tuple[str, dict]]:
    """Each alert rule as (its file's name, the rule)."""
    found: list[tuple[str, dict]] = []
    for path in RULE_FILES:
        doc: dict = as_object(yaml_fast.safe_load(path.read_text()), path.name)
        for group in doc["groups"]:
            found.extend(
                (path.name, rule) for rule in group["rules"] if "alert" in rule
            )
    return found


def _rendered_summaries() -> dict[str, list[str]]:
    """Each summary a promtool test expects an alert to render, by alert name."""
    rendered: dict[str, list[str]] = {}
    for path in RULE_TESTS:
        doc: dict = as_object(yaml_fast.safe_load(path.read_text()), path.name)
        for case in doc["tests"]:
            for check in case.get("alert_rule_test") or []:
                for alert in check.get("exp_alerts") or []:
                    summary = (alert.get("exp_annotations") or {}).get("summary")
                    if summary is not None:
                        rendered.setdefault(check["alertname"], []).append(summary)
    return rendered


def summary_length_problems(
    alerts: list[tuple[str, dict]], rendered: dict[str, list[str]]
) -> list[str]:
    """Why an alert's summary runs past SUMMARY_CAP, or nothing.

    Args:
        alerts: (file name, rule) for each alert rule.
        rendered: The rendered summaries of each alert a test renders, by alert name. A
            rule shares them with every rule of its name, so they stand in only for a
            templated summary; a plain one is its own render and is measured as written.
    """
    problems = []
    for name, rule in alerts:
        source = (rule.get("annotations") or {}).get("summary", "")
        templated = "{{" in source
        for summary in rendered.get(rule["alert"], [source]) if templated else [source]:
            if len(summary) > SUMMARY_CAP:
                problems.append(
                    f"{name}/{rule['alert']}: the summary {summary!r} is {len(summary)} "
                    f"characters, over the {SUMMARY_CAP} cap"
                )
    return problems


def runbook_problems(alerts: list[tuple[str, dict]], base: str) -> list[str]:
    """Why an alert's runbook link is wrong or missing, or nothing.

    Args:
        alerts: (file name, rule) for each alert rule.
        base: The docs site's URL, ending in `/`.
    """
    problems = []
    for name, rule in alerts:
        where = f"{name}/{rule['alert']}"
        annotations = rule.get("annotations") or {}
        url = annotations.get("runbook_url")
        cited = set(CITED_PAGE.findall(annotations.get("description", "")))
        if url is None:
            if cited:
                problems.append(
                    f"{where}: the description cites docs/{sorted(cited)[0]}.md but the "
                    f"alert sets no runbook_url; add {base}{sorted(cited)[0]}/"
                )
            continue
        path, _, anchor = url.partition("#")
        page = path.removeprefix(base).removesuffix("/")
        if not (path.startswith(base) and path.endswith("/")):
            problems.append(
                f"{where}: runbook_url {url} is not {base}<page>/[#<anchor>]"
            )
        elif not (DOCS / f"{page}.md").is_file():
            problems.append(f"{where}: runbook_url {url} names no docs/{page}.md")
        elif anchor and anchor not in anchors(DOCS / f"{page}.md"):
            problems.append(
                f"{where}: runbook_url {url} names no heading of docs/{page}.md"
            )
        elif cited and page not in cited:
            problems.append(
                f"{where}: runbook_url links {page}, but the description cites "
                f"{sorted(cited)}"
            )
    return problems


def _longest_about() -> str:
    """The longest `about:` line a host component writes."""
    lines = []
    for path in REPO.glob("hosts/components/*/component.yml"):
        doc = as_object(yaml_fast.safe_load(path.read_text()), str(path))
        checks = as_object(doc.get("checks") or {}, str(path))
        lines += [as_object(check, str(path))["about"] for check in checks.values()]
    return max((str(line) for line in lines), key=len)


def notification_problems(alerts: list[tuple[str, dict]]) -> list[str]:
    """Why a critical rule has no runbook, or any alert runs past DESCRIPTION_CAP, or nothing."""
    problems = []
    longest_host = max(host_names(), key=len)
    longest_about = _longest_about() + " "
    for name, rule in alerts:
        where = f"{name}/{rule['alert']}"
        annotations = rule.get("annotations") or {}
        critical = (rule.get("labels") or {}).get("severity") == "critical"
        if critical and "runbook_url" not in annotations:
            problems.append(f"{where}: a critical rule with no runbook_url")
        # A host rule's placeholder reaches a reader as a host name, so it counts as the longest.
        described = CAUSE.sub(
            CAUSE_RENDERED, annotations.get("description", "")
        ).replace(HOST_SERVICE, longest_host)
        described = UNIT_ABOUT.sub(lambda _: longest_about, described)
        described = UNIT_CHOICE.sub(r"\1", described)
        length = len(described)
        if length > DESCRIPTION_CAP:
            problems.append(
                f"{where}: the description is {length} characters, over the "
                f"{DESCRIPTION_CAP} cap; move the edge cases to the runbook"
            )
    return problems


def summary_problems(
    alerts: list[tuple[str, dict]], hosts: tuple[str, ...]
) -> list[str]:
    """Why an alert's summary is not `<service or host>: <what is wrong>`, or nothing.

    Args:
        alerts: (file name, rule) for each alert rule.
        hosts: The inventory hosts a summary may name as its subject.
    """
    problems = []
    for name, rule in alerts:
        where = f"{name}/{rule['alert']}"
        summary = (rule.get("annotations") or {}).get("summary", "")
        service = (rule.get("labels") or {}).get("service")
        subject = SUBJECT.match(summary)
        if subject is None:
            problems.append(
                f"{where}: the summary {summary!r} does not open with its service or host "
                "and `: `"
            )
        elif subject["name"] not in (None, service, *hosts):
            problems.append(
                f"{where}: the summary's subject {subject['name']!r} is neither the rule's "
                f"service {service!r} nor an inventory host"
            )
    return problems


def test_every_critical_rule_links_a_runbook_and_every_alert_fits_the_cap_is_clean():
    alerts = _alerts()
    critical = {
        rule["alert"]
        for _name, rule in alerts
        if (rule.get("labels") or {}).get("severity") == "critical"
    }
    assert CRITICAL <= critical, sorted(CRITICAL - critical)
    assert notification_problems(alerts) == []


def test_a_critical_rule_with_no_runbook_url_is_flagged():
    rule = {"alert": "X", "labels": {"severity": "critical"}, "annotations": {}}
    assert notification_problems([("x.yaml", rule)]) == [
        "x.yaml/X: a critical rule with no runbook_url"
    ]


def test_a_warning_description_over_the_cap_is_flagged():
    rule = {
        "alert": "X",
        "labels": {"severity": "warning"},
        "annotations": {"description": "a" * (DESCRIPTION_CAP + 1)},
    }
    assert notification_problems([("x.yaml", rule)]) == [
        f"x.yaml/X: the description is {DESCRIPTION_CAP + 1} characters, over the "
        f"{DESCRIPTION_CAP} cap; move the edge cases to the runbook"
    ]


def test_a_unit_about_query_counts_as_the_longest_about_line():
    query = '{{ with printf "homelab_check_info{unit=x}" | query }}{{ with . }}{{ end }}{{ end }}'
    text = "a" * (DESCRIPTION_CAP - len(_longest_about()))
    rule = {"alert": "X", "annotations": {"description": query + text}}
    assert notification_problems([("x.yaml", rule)]) == [
        f"x.yaml/X: the description is {DESCRIPTION_CAP + 1} characters, over the "
        f"{DESCRIPTION_CAP} cap; move the edge cases to the runbook"
    ]


def _summarised(
    summary: str, service: str | None = "longhorn"
) -> list[tuple[str, dict]]:
    rule = {"alert": "X", "annotations": {"summary": summary}}
    if service is not None:
        rule["labels"] = {"service": service}
    return [("x.yaml", rule)]


HOSTS = ("daniel-box",)


def test_every_alert_summary_opens_with_its_service_or_host_is_clean():
    # fact: k8s/roles/observability/CLAUDE.md#A summary reads `<service or host>: <what is wrong>` and fits its cap once rendered
    alerts = _alerts()
    assert CRITICAL <= {rule["alert"] for _name, rule in alerts}
    assert summary_problems(alerts, host_names()) == []


def test_every_alert_summary_fits_the_cap_once_rendered_is_clean():
    # fact: k8s/roles/observability/CLAUDE.md#A summary reads `<service or host>: <what is wrong>` and fits its cap once rendered
    alerts = _alerts()
    rendered = _rendered_summaries()
    long_as_written = {
        rule["alert"]
        for _name, rule in alerts
        if len((rule.get("annotations") or {}).get("summary", "")) > SUMMARY_CAP
    }
    assert TEMPLATED <= long_as_written, sorted(TEMPLATED - long_as_written)
    assert TEMPLATED <= rendered.keys(), sorted(TEMPLATED - rendered.keys())
    assert summary_length_problems(alerts, rendered) == []


def test_a_rendered_summary_over_the_cap_is_flagged():
    summary = "longhorn: " + "a" * SUMMARY_CAP
    rendered = {"X": ["longhorn: short.", summary]}
    assert summary_length_problems(_summarised("{{ x }}"), rendered) == [
        f"x.yaml/X: the summary {summary!r} is {len(summary)} characters, over the "
        f"{SUMMARY_CAP} cap"
    ]


def test_a_plain_summary_over_the_cap_is_flagged_beside_a_short_render():
    summary = "longhorn: " + "a" * SUMMARY_CAP
    rendered = {"X": ["longhorn: short."]}
    assert summary_length_problems(_summarised(summary), rendered) == [
        f"x.yaml/X: the summary {summary!r} is {len(summary)} characters, over the "
        f"{SUMMARY_CAP} cap"
    ]


@pytest.mark.parametrize(
    ("summary", "problem"),
    [
        pytest.param(
            "Failed system units on daniel-box: a.service.",
            "the summary 'Failed system units on daniel-box: a.service.' does not open with "
            "its service or host and `: `",
            id="opens-with-the-symptom",
        ),
        pytest.param(
            "traefik: the volume is degraded.",
            "the summary's subject 'traefik' is neither the rule's service 'longhorn' nor an "
            "inventory host",
            id="names-another-service",
        ),
    ],
)
def test_a_summary_with_the_wrong_subject_is_flagged(summary, problem):
    assert summary_problems(_summarised(summary), HOSTS) == [f"x.yaml/X: {problem}"]


def test_every_alert_links_the_runbook_its_description_cites_is_clean():
    assert runbook_problems(_alerts(), _base_url()) == []


def _rule(description: str, url: str | None = None) -> list[tuple[str, dict]]:
    annotations = {"description": description}
    if url is not None:
        annotations["runbook_url"] = url
    return [("x.yaml", {"alert": "X", "annotations": annotations})]


BASE = "https://docs.example.com/"
RUNBOOKS = "monitoring/alerting/alert-runbooks"


@pytest.mark.parametrize(
    ("description", "url", "problem"),
    [
        pytest.param(
            "Read docs/deploy/host-packages.md.",
            None,
            "the description cites docs/deploy/host-packages.md but the alert sets no "
            f"runbook_url; add {BASE}deploy/host-packages/",
            id="cited-page-not-linked",
        ),
        pytest.param(
            "Read it.",
            "https://docs.local.example.com/deploy/host-packages/",
            "runbook_url https://docs.local.example.com/deploy/host-packages/ is not "
            f"{BASE}<page>/[#<anchor>]",
            id="lan-only-docs-host",
        ),
        pytest.param(
            "Read it.",
            f"{BASE}no-such-page/",
            f"runbook_url {BASE}no-such-page/ names no docs/no-such-page.md",
            id="no-such-page",
        ),
        pytest.param(
            "Read it.",
            f"{BASE}{RUNBOOKS}/#no-such-alert",
            f"runbook_url {BASE}{RUNBOOKS}/#no-such-alert names no heading of docs/{RUNBOOKS}.md",
            id="no-such-heading",
        ),
        pytest.param(
            "Read docs/recovery/upgrades/k3s-upgrade.md.",
            f"{BASE}deploy/host-packages/",
            "runbook_url links deploy/host-packages, but the description cites "
            "['recovery/upgrades/k3s-upgrade']",
            id="another-page-than-the-cited-one",
        ),
    ],
)
def test_a_broken_runbook_link_is_flagged(description, url, problem):
    assert runbook_problems(_rule(description, url), BASE) == [f"x.yaml/X: {problem}"]
