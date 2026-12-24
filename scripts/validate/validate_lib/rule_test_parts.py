"""Split a promtool rule-test file into parts that `promtool test rules` can run at once.

promtool runs a file's test groups one after another, and each group evaluates every rule at
every `evaluation_interval` step up to its last `eval_time`. host-checks.test.yaml's 57 groups
took 121s in one call on 2026-11-08, one 175h group 56s of it. Each group gets its own
storage and shares nothing with the others, so the same groups spread over several files and
run in parallel check exactly what the one file does.

A part names copies of the rule files, cut to the rules its groups can observe
(`observable_rules`). A 26h group of host-checks.test.yaml asserts one alert, and evaluating
the file's other 121 rules at each of its 1,680 steps was over 95% of its cost. A cut can lose
one thing, a rule that fails to evaluate on the input of a group that asserts another alert, so
`every_rule` keeps the rule files whole for the nightly run.

A part keeps each group's text byte for byte, so promtool parses what it would have parsed in
the source. Groups that name the same YAML anchor, by `&name` or `*name`, stay in one part in
their source order, because an alias resolves only against an anchor earlier in its own file.
A name that only looks like an anchor, inside a string, merges groups that need not be merged,
which costs time and nothing else. The part's header is the source's other top-level keys,
with `rule_files` made absolute, because promtool resolves them against the test file's own
directory and a part is written somewhere else.

A cut rule file keeps each rule's text byte for byte too. It is parsed again and compared with
the rules it must hold, and the whole file stands in for a cut that differs.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import yaml

from lib import prom_duration, yaml_fast
from lib.json_types import JsonObject, JsonValue, as_list, as_object, as_object_list

TESTS_KEY = "tests:\n"
GROUP_START = "  - "
ANCHOR_NAME = re.compile(r"[&*]([A-Za-z0-9_-]+)")
RULE_START = re.compile(r" *- (?:alert|record): ")
METRIC_NAME = re.compile(r"[A-Za-z_:][A-Za-z0-9_:]*")
# A rule or expression naming one of these can read a series any rule writes.
READS_ANY_RULE = frozenset({"ALERTS", "ALERTS_FOR_STATE", "__name__"})
# What starting promtool once costs, in rule evaluations.
START_COST = 1000


def _group_starts(lines: list[str], count: int) -> list[int] | None:
    """The line index of each test group, or None when the text does not show `count` of them.

    Each group must open with a `  - ` line under a top-level `tests:` that no later top-level
    key follows.
    """
    if TESTS_KEY not in lines:
        return None
    after = lines.index(TESTS_KEY) + 1
    if any(line[:1] not in ("", " ", "#", "\n") for line in lines[after:]):
        return None
    starts = [i for i in range(after, len(lines)) if lines[i].startswith(GROUP_START)]
    return starts if len(starts) == count else None


def group_cost(group: object) -> float:
    """A group's latest `eval_time` in seconds, which sets how many steps promtool evaluates."""
    if not isinstance(group, dict):
        return 0.0
    checks = [
        *(group.get("alert_rule_test") or []),
        *(group.get("promql_expr_test") or []),
    ]
    return max(
        (
            prom_duration.seconds(str(c.get("eval_time", ""))) or 0.0
            for c in checks
            if isinstance(c, dict)
        ),
        default=0.0,
    )


def anchor_clusters(blocks: list[str]) -> list[list[int]]:
    """The indices of `blocks`, grouped so that blocks naming a common anchor share a group.

    Returns:
        Each cluster's indices in ascending order, the clusters ordered by their first index.
    """
    owner = list(range(len(blocks)))

    def root(i: int) -> int:
        while owner[i] != i:
            owner[i] = owner[owner[i]]
            i = owner[i]
        return i

    first_named = {}
    for i, block in enumerate(blocks):
        for name in ANCHOR_NAME.findall(block):
            j = first_named.setdefault(name, i)
            owner[root(i)] = root(j)
    clusters = {}
    for i in range(len(blocks)):
        clusters.setdefault(root(i), []).append(i)
    return sorted(clusters.values())


def _strings(value: JsonValue) -> Iterator[str]:
    """Every string in a parsed YAML value, its mapping keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _names(value: JsonValue) -> set[str]:
    """Every word in a parsed YAML value that could be a metric's name."""
    return {name for text in _strings(value) for name in METRIC_NAME.findall(text)}


def observable_rules(group: JsonObject, rules: list[JsonObject]) -> frozenset[int]:
    """The indices of the `rules` that can change `group`'s verdict.

    Those are the rules of each `alertname` the group checks, each recording rule its
    `promql_expr_test` names, and each recording rule one of those names in turn. A name counts
    wherever a rule holds it, annotations included, so the set can be larger than it must be and
    never smaller. A name in `READS_ANY_RULE` brings in every rule, and so does a group that
    checks no rule here.
    """
    every = frozenset(range(len(rules)))
    checks = as_object_list(group.get("alert_rule_test"), "alert_rule_test")
    alerts = [check.get("alertname") for check in checks]
    names = _names(group.get("promql_expr_test"))
    found = {i for i, rule in enumerate(rules) if rule.get("alert") in alerts}
    unread = set(found)
    while True:
        for i in unread:
            names |= _names(rules[i])
        if names & READS_ANY_RULE:
            return every
        unread = {
            i for i, rule in enumerate(rules) if rule.get("record") in names
        } - found
        if not unread:
            return frozenset(found) or every
        found |= unread


@dataclass(frozen=True)
class RuleFile:
    """One file of `rule_files`, read once for all the parts that cut it.

    Attributes:
        path: Its absolute path.
        text: Its content.
        doc: Its parsed content.
        rules: Its rules in evaluation order.
    """

    path: Path
    text: str
    doc: JsonObject
    rules: list[JsonObject]

    @classmethod
    def read(cls, path: Path) -> RuleFile | None:
        """The rule file at `path`, or None when it is not one promtool would load."""
        try:
            text = path.read_text()
            doc = as_object(yaml_fast.safe_load(text), path.name)
            rules = [
                rule
                for group in as_object_list(doc.get("groups"), "groups")
                for rule in as_object_list(group.get("rules"), "rules")
            ]
        except OSError, yaml.YAMLError, ValueError:
            return None
        return cls(path, text, doc, rules)

    def cut(self, keep: frozenset[int]) -> str:
        """The file's text with only the rules whose indices are in `keep`.

        It is the whole text when the rules do not each open with an `alert:` or `record:`
        line, or when anything but the dropped rules would differ.
        """
        lines = self.text.splitlines(keepends=True)
        starts = [i for i, line in enumerate(lines) if RULE_START.match(line)]
        if not starts or len(starts) != len(self.rules):
            return self.text
        text = "".join(lines[: starts[0]]) + "".join(
            "".join(lines[start:end])
            for index, (start, end) in enumerate(
                zip(starts, [*starts[1:], len(lines)], strict=True)
            )
            if index in keep
        )
        groups: list[JsonValue] = []
        position = 0
        for group in as_object_list(self.doc["groups"], "groups"):
            rules = as_object_list(group.get("rules"), "rules")
            kept: list[JsonValue] = [
                rule for i, rule in enumerate(rules, position) if i in keep
            ]
            groups.append({**group, "rules": kept or None})
            position += len(rules)
        try:
            same = yaml_fast.safe_load(text) == {**self.doc, "groups": groups}
        except yaml.YAMLError:
            same = False
        return text if same else self.text


def _pack(
    clusters: list[list[int]],
    steps: list[float],
    observed: list[frozenset[int]],
    parts: int,
) -> list[list[int]]:
    """Share `clusters` of test groups out over parts, so that promtool evaluates little.

    A part costs its groups' steps times the rules they observe between them. The clusters go
    costliest first, each to the part it adds least to, or to a new one where starting promtool
    again costs less. No part takes a cluster that brings it over an even share of the groups'
    own costs.
    """

    def cost(members: list[int]) -> float:
        rules = frozenset[int]().union(*(observed[i] for i in members))
        return START_COST + sum(steps[i] for i in members) * len(rules)

    share = sum(cost([i]) - START_COST for i in range(len(steps))) / parts
    packed: list[list[int]] = []
    for cluster in sorted(clusters, key=lambda c: -cost(c)):
        added = [
            (cost([*part, *cluster]) - cost(part), n)
            for n, part in enumerate(packed)
            if cost([*part, *cluster]) <= START_COST + share
        ]
        if added and min(added)[0] <= cost(cluster):
            packed[min(added)[1]].extend(cluster)
        else:
            packed.append(list(cluster))
    return [sorted(part) for part in packed]


def split_rule_test(
    source: Path, parts: int, out_dir: Path, every_rule: bool = False
) -> list[tuple[Path, list[int]]]:
    """Write `source`'s test groups into files under `out_dir`, each with the rules it needs.

    Args:
        source: A promtool rule-test file.
        parts: How many of the files run at once. No file holds more than this share of the
            work, unless one anchor cluster does.
        out_dir: An existing directory the parts are written to.
        every_rule: Evaluate every rule in every group, not only the ones it can observe.

    Returns:
        Each file to run and the 0-based indices of the `tests:` groups it holds. `source`
        comes back alone, holding every group, when its groups cannot be matched one for one
        against its parsed `tests:` list or a rule file it names cannot be read.
    """
    text = source.read_text()
    doc = yaml_fast.safe_load(text)
    if not isinstance(doc, dict) or not isinstance(doc.get("tests"), list):
        return [(source, [])]
    groups = as_object_list(doc["tests"], "tests")
    lines = text.splitlines(keepends=True)
    starts = _group_starts(lines, len(groups))
    files = [
        RuleFile.read((source.parent / str(name)).resolve())
        for name in as_list(doc.get("rule_files") or [], "rule_files")
    ]
    readable = [file for file in files if file]
    if not starts or len(readable) != len(files):
        return [(source, list(range(len(groups))))]
    blocks = [
        "".join(lines[start:end]).rstrip("\n") + "\n"
        for start, end in zip(starts, [*starts[1:], len(lines)], strict=True)
    ]
    rules = [rule for file in readable for rule in file.rules]
    observed = [
        frozenset(range(len(rules))) if every_rule else observable_rules(group, rules)
        for group in groups
    ]
    interval = prom_duration.seconds(str(doc.get("evaluation_interval", "1m"))) or 60
    steps = [group_cost(group) / interval for group in groups]
    stem = source.name.removesuffix(".test.yaml")
    written = []
    for part, indices in enumerate(
        _pack(anchor_clusters(blocks), steps, observed, parts)
    ):
        needed = frozenset[int]().union(*(observed[i] for i in indices))
        rule_files = []
        position = 0
        for number, file in enumerate(readable):
            keep = frozenset(
                i - position
                for i in needed
                if position <= i < position + len(file.rules)
            )
            position += len(file.rules)
            path = file.path
            if len(keep) < len(file.rules):
                path = out_dir / f"{stem}.part{part}.rules{number}.yaml"
                path.write_text(file.cut(keep))
            rule_files.append(str(path))
        header = {key: value for key, value in doc.items() if key != "tests"}
        path = out_dir / f"{stem}.part{part}.test.yaml"
        path.write_text(
            yaml.safe_dump({**header, "rule_files": rule_files}, sort_keys=False)
            + TESTS_KEY
            + "".join(blocks[i] for i in indices)
        )
        written.append((path, indices))
    return written
