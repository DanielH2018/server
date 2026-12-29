"""Read which hosts a Prometheus rule can fire for, when it takes `service` from `origin`.

A host is not a workload, so a rule about several hosts names each firing alert's service with
`HOST_SERVICE`. The hosts a rule reaches are then those its `job` and `origin` matchers admit.
`validate/validate_lib/host_rules.py` holds the rules to the inventory, and
`renderer/renderer_lib/soak.py` reads `HOST_SERVICE` to keep a host's rule out of every deploy's
wait.
"""

import re
from collections.abc import Iterable, Iterator, Mapping
from typing import NamedTuple

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES

HOST_SERVICE = "{{ $labels.origin }}"
HOST_TABLE = K8S_ROLES / "observability" / "defaults" / "main.yml"

_SELECTOR = re.compile(r"(?P<metric>[A-Za-z_:][\w:]*)\{(?P<matchers>[^{}]*)\}")
_MATCHER = re.compile(r'(\w+)\s*(=~|!~|!=|=)\s*"((?:[^"\\]|\\.)*)"')
_ABSENT = re.compile(r"\babsent(?:_over_time)?\(\s*$")


class Selector(NamedTuple):
    """One vector selector with a label matcher, and whether `absent` wraps it."""

    metric: str
    matchers: tuple[tuple[str, str, str], ...]
    absent: bool

    def value(self, label: str) -> str | None:
        """What an equality matcher sets `label` to, or None."""
        return next((v for k, op, v in self.matchers if (k, op) == (label, "=")), None)

    def hosts(self, jobs: Mapping[str, str]) -> set[str]:
        """The hosts of `jobs` (host to scrape job) its `job` and `origin` matchers admit.

        A selector with neither matcher names no host.
        """
        narrowing = [m for m in self.matchers if m[0] in ("job", "origin")]
        if not narrowing:
            return set()
        return {
            host
            for host, job in jobs.items()
            if all(
                _admits(op, value, job if label == "job" else host)
                for label, op, value in narrowing
            )
        }


def _admits(op: str, value: str, found: str) -> bool:
    matched = bool(re.fullmatch(value, found)) if "~" in op else value == found
    return matched != op.startswith("!")


def selectors(expr: str) -> Iterator[Selector]:
    """Each vector selector of `expr` that carries a label matcher."""
    for match in _SELECTOR.finditer(expr):
        yield Selector(
            match["metric"],
            tuple(_MATCHER.findall(match["matchers"])),
            bool(_ABSENT.search(expr, 0, match.start())),
        )


def rule_hosts(expr: str, jobs: Mapping[str, str]) -> set[str]:
    """Every host of `jobs` that some selector of `expr` admits."""
    return set().union(*(s.hosts(jobs) for s in selectors(expr)))


def per_host(rules: Iterable[dict]) -> list[dict]:
    """`rules`, with each rule that takes `service` from `origin` once for each host it reaches.

    Each copy carries the host as a literal `service` and the rule's own expression, so a reader
    of one label set per alert needs no case for a host rule.
    """
    jobs = host_jobs()
    found = []
    for rule in rules:
        labels = rule.get("labels") or {}
        if labels.get("service") != HOST_SERVICE:
            found.append(rule)
            continue
        found += [
            {**rule, "labels": {**labels, "service": host}}
            for host in sorted(rule_hosts(str(rule["expr"]), jobs))
        ]
    return found


def host_jobs() -> dict[str, str]:
    """Each host of `observability_expected_hosts`, with the job that scrapes its node exporter."""
    defaults = as_object(yaml_fast.safe_load(HOST_TABLE.read_text()), HOST_TABLE.name)
    table = as_object(defaults["observability_expected_hosts"], "host table")
    return {host: str(as_object(entry, host)["job"]) for host, entry in table.items()}
