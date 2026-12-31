"""Hold the observability rules about hosts to the inventory.

A rule about several hosts takes `service` from `origin` (`lib.host_alerts.HOST_SERVICE`). Its
alert carries a `# hosts:` comment above one of its rules, naming the hosts it must reach:

- `all`: every inventory host;
- `[daniel-box, ...]`: the hosts named;
- `{job: node}`: the hosts scraped by that job;
- `{component: aide-scan}`: the hosts whose `hosts/<host>/package.yml` lists the component;
- `{host_var: k3s_node_static_link}`: the hosts whose host_vars set the variable, or every
  variable of a list.

A rule of one literal host carries the comment too when a selector like those picked the host, so
a second host that matches is flagged.

A problem comes back for:

- an inventory host that `observability_expected_hosts` does not list;
- a `service` template other than `HOST_SERVICE`, or a rule with it and no `# hosts:` comment.
  `TARGET_SERVICE` is allowed where every selector reads a blackbox probe job;
- a metric the alert reads for fewer hosts than the comment names. An `absent` arm counts on its
  own, one host at a time, because it cannot name a host it was not written for;
- a `device` matcher that differs from the host's link variable;
- a `HostUpdateStale` threshold that differs from the host's `limit_seconds`;
- a `HOST_SERVICE` rule whose join or aggregation drops `origin`, which would let one host's
  series answer for another's;
- two rules of one alert, each with a host as its `service`, that differ only in the host they
  name, which one rule taking `service` from `origin` replaces.
"""

import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

from lib import estate, host_alerts, yaml_fast
from lib.inventory_lists import host_names
from lib.json_types import as_object, as_object_list, object_or_empty
from lib.repo_paths import REPO

UPDATE_STALE = "HostUpdateStale"
_DIRECTIVE = re.compile(r"^\s*# hosts: (.+)$")
_RULE = re.compile(r"^\s*- (?:alert|record):\s*(\S+)\s*$")
_GROUPING = re.compile(r"\b(on|by|without)\s*\(([^)]*)\)")
_THRESHOLD = re.compile(r">\s*(\d+)\b")
_PROBE_JOBS = ("blackbox-ingress", "blackbox-extra")


class Host(NamedTuple):
    """What a `# hosts:` comment can select a host by."""

    job: str
    limit_seconds: int | None
    components: frozenset[str]
    host_vars: dict[str, object]


def inventory_hosts(repo: Path = REPO) -> dict[str, Host]:
    """Each host of the host table, with the facts the comments select by."""
    defaults = as_object(
        yaml_fast.safe_load(host_alerts.HOST_TABLE.read_text()), "defaults/main.yml"
    )
    hosts = {}
    for name, raw in as_object(
        defaults["observability_expected_hosts"], "hosts"
    ).items():
        entry = as_object(raw, name)
        package = repo / "hosts" / name / "package.yml"
        listed = object_or_empty(
            yaml_fast.safe_load(package.read_text()) if package.exists() else None
        ).get("components")
        limit = entry.get("limit_seconds")
        hosts[name] = Host(
            str(entry["job"]),
            None if limit is None else int(str(limit)),
            frozenset(str(c) for c in (listed if isinstance(listed, list) else [])),
            dict(estate.host_vars(name)),
        )
    return hosts


def jobs_of(hosts: Mapping[str, Host]) -> dict[str, str]:
    """Each host with the job that scrapes its node exporter."""
    return {name: host.job for name, host in hosts.items()}


def select(selector: object, hosts: dict[str, Host]) -> set[str] | None:
    """The hosts a `# hosts:` value names, or None when it is no selector."""
    if selector == "all":
        return set(hosts)
    if isinstance(selector, list):
        named = {str(name) for name in selector}
        return named if named <= hosts.keys() else None
    if isinstance(selector, dict) and len(selector) == 1:
        [(kind, want)] = selector.items()
        if kind == "job":
            return {name for name, host in hosts.items() if host.job == want}
        if kind == "component":
            return {name for name, host in hosts.items() if want in host.components}
        if kind == "host_var":
            wanted = want if isinstance(want, list) else [want]
            return {
                name
                for name, host in hosts.items()
                if all(host.host_vars.get(str(v)) for v in wanted)
            }
    return None


def directives(text: str) -> dict[str, list[str]]:
    """Each rule name of a rule file's text, with the `# hosts:` values commented above it."""
    found: dict[str, list[str]] = {}
    pending: list[str] = []
    for line in text.splitlines():
        if comment := _DIRECTIVE.match(line):
            pending.append(comment[1].strip())
        elif rule := _RULE.match(line):
            found.setdefault(rule[1], []).extend(pending)
            pending = []
        elif not line.lstrip().startswith("#"):
            pending = []
    return found


def _coverage(
    rules: Iterable[dict], jobs: dict[str, str]
) -> dict[tuple[str, ...], set[str]]:
    """The hosts each metric of one alert's rules is read for, `absent` arms apart."""
    covered: dict[tuple[str, ...], set[str]] = {}
    for rule in rules:
        for selector in host_alerts.selectors(str(rule.get("expr", ""))):
            found = selector.hosts(jobs)
            if not found:
                continue
            key = (selector.metric,)
            if selector.absent:
                rest = (
                    f"{k}{op}{v}"
                    for k, op, v in selector.matchers
                    if k not in ("job", "origin")
                )
                key = ("absent", selector.metric, *rest)
            covered.setdefault(key, set()).update(found)
    return covered


def _device_problems(
    where: str, rules: list[dict], variable: str, hosts: dict[str, Host]
) -> list[str]:
    problems = []
    for rule in rules:
        for selector in host_alerts.selectors(str(rule.get("expr", ""))):
            device, host = selector.value("device"), selector.value("origin")
            if device is None or host not in hosts:
                continue
            want = hosts[host].host_vars.get(variable)
            if device != want:
                problems.append(
                    f"{where}: reads device {device!r} of {host}, whose {variable} is {want!r}"
                )
    return problems


def _limit_problems(where: str, rules: list[dict], hosts: dict[str, Host]) -> list[str]:
    jobs = jobs_of(hosts)
    problems = []
    for rule in rules:
        expr = str(rule.get("expr", ""))
        found = _THRESHOLD.search(expr)
        if not found:
            continue
        for name in sorted(host_alerts.rule_hosts(expr, jobs)):
            if hosts[name].limit_seconds != int(found[1]):
                problems.append(
                    f"{where}: pages {name} after {found[1]}s, whose limit_seconds is "
                    f"{hosts[name].limit_seconds}"
                )
    return problems


def _copy_problems(where: str, rules: list[dict], hosts: dict[str, Host]) -> list[str]:
    names = re.compile("|".join(map(re.escape, hosts)))
    own = [r for r in rules if (r.get("labels") or {}).get("service") in hosts]
    shapes = {names.sub("<host>", json.dumps(rule, sort_keys=True)) for rule in own}
    if len(shapes) == len(own):
        return []
    return [
        f"{where}: two of its rules differ only in the host they name; write one that "
        "takes service from origin"
    ]


def _reads_probes(expr: str) -> bool:
    found = list(host_alerts.selectors(expr))
    return bool(found) and all(s.value("job") in _PROBE_JOBS for s in found)


def alert_problems(
    stem: str, name: str, rules: list[dict], comments: list[str], hosts: dict[str, Host]
) -> list[str]:
    """What one alert's rules get wrong about the hosts it covers."""
    where = f"{stem}/{name}"
    problems = _copy_problems(where, rules, hosts)
    templated = []
    for rule in rules:
        service = str((rule.get("labels") or {}).get("service", ""))
        if service == host_alerts.HOST_SERVICE:
            templated.append(rule)
        elif "{{" in service and not (
            service == host_alerts.TARGET_SERVICE
            and _reads_probes(str(rule.get("expr", "")))
        ):
            problems.append(
                f"{where}: service is {service!r}; a rule may use "
                f"{host_alerts.HOST_SERVICE!r}, or over a blackbox probe job "
                f"{host_alerts.TARGET_SERVICE!r}"
            )
    for rule in templated:
        for keyword, labels in _GROUPING.findall(str(rule.get("expr", ""))):
            if keyword == "without" or "origin" not in re.split(r"[,\s]+", labels):
                problems.append(
                    f"{where}: `{keyword} ({labels})` drops origin, so one host's series "
                    "answers for another's and the alert has no service"
                )
    if len(set(comments)) > 1:
        return [*problems, f"{where}: its `# hosts:` comments disagree: {comments}"]
    if not comments:
        if templated:
            problems.append(
                f"{where}: takes service from origin, so it needs a `# hosts:` comment "
                "naming the hosts it covers"
            )
        return problems
    selector = yaml_fast.safe_load(comments[0])
    wanted = select(selector, hosts)
    if wanted is None:
        return [*problems, f"{where}: `# hosts: {comments[0]}` is no selector"]
    jobs = jobs_of(hosts)
    covered = _coverage(rules, jobs)
    if not covered:
        problems.append(f"{where}: no selector narrows by job or origin")
    for key, found in sorted(covered.items()):
        if missing := sorted(wanted - found):
            arm = "the absent arm of " if key[0] == "absent" else ""
            problems.append(
                f"{where}: {arm}{key[1] if arm else key[0]} is not read for "
                f"{', '.join(missing)}, which `# hosts: {comments[0]}` names"
            )
    if isinstance(selector, dict) and "host_var" in selector:
        variable = selector["host_var"]
        variable = variable[0] if isinstance(variable, list) else variable
        problems += _device_problems(where, rules, str(variable), hosts)
    if name == UPDATE_STALE:
        problems += _limit_problems(where, rules, hosts)
    return problems


def host_rule_problems(
    rules_dir: Path,
    hosts: dict[str, Host] | None = None,
    inventory: Iterable[str] | None = None,
) -> list[str]:
    """A problem for each way the rule files disagree with the inventory about hosts."""
    hosts = inventory_hosts() if hosts is None else hosts
    inventory = host_names() if inventory is None else inventory
    problems = [
        f"{host} is an inventory host and observability_expected_hosts does not list it"
        for host in sorted(set(inventory) - hosts.keys())
    ]
    for path in sorted(rules_dir.glob("*.yaml")):
        text = path.read_text()
        document = object_or_empty(yaml_fast.safe_load(text))
        alerts: dict[str, list[dict]] = {}
        for group in as_object_list(document.get("groups") or [], path.name):
            for rule in as_object_list(group.get("rules") or [], path.name):
                if "alert" in rule:
                    alerts.setdefault(str(rule["alert"]), []).append(dict(rule))
        comments = directives(text)
        for name, rules in alerts.items():
            problems += alert_problems(
                path.stem, name, rules, comments.get(name, []), hosts
            )
    return problems
