#!/usr/bin/env python3
"""Refuse a PR that moves a forward-only cluster pin the wrong way (H1.1f).

After H1, merging a Longhorn or MetalLB pin is the upgrade, and neither upgrade can run
backwards. This check compares each pin's value at the PR's base and head and refuses three
shapes:

- **A decrease.** Any pin whose head value is lower than its base value, so a revert PR of a
  bump fails CI. A pin moves back in a forward PR that keeps the version, never a revert.
- **A skipped Longhorn minor.** Longhorn upgrades one minor release at a time, so
  `v1.12.1` to `v1.14.0` is refused, and `v1.12.1` to `v1.13.0` or `v1.12.2` is not. A major
  release counts as a skip too: the version numbers cannot say which minor it follows, so a
  major bump is a decision for the operator, not for this check.
- **A bump that shares its PR.** A PR that bumps a pin may change only the role directory
  that holds the pin, which carries its vendored file, and docs. A second pin's bump counts
  as sharing too. `land.sh`'s land gate (H1.1g) relies on this: it gates one bump per PR.

A pin changes when its value changes. The check reads each pin from whichever file under
`k8s/roles/` holds the key at each SHA, so a PR that moves the key into another role at
the same version is no bump, and neither the decrease nor the alone check applies to it.

The key set anywhere else under `k8s/` or in a vars file is refused: a vars file, play vars, `include_role`
vars and `set_fact` override a role default, so a pin there would move the deployed version
while the role file stays put. That scan matches the key at any indent, as YAML `key:` or flow
`{key: v}`, in every YAML file under `k8s/` and `estate/`, in `hosts/vars.yml` and in each
`hosts/<host>/vars.yml`. A `-e` passed at run time is outside its reach.

There is no bypass. docs/deploy/landing/landing.md, *A cluster pin moves forward, one step, alone in
its PR*, says what to do with a refused PR.

- **A k3s version without its binary sums.** `k3s_binary_sha256_amd64` and
  `k3s_binary_sha256_arm64` sit beside `k3s_version`. The `system-upgrade-verify` Jobs compare
  each amd64 node's k3s binary with the first, the `k3s` line of the release's
  `sha256sum-amd64.txt`. daniel-pi5's upgrade Job compares the binary it installs with the
  second, the `k3s-arm64` line of `sha256sum-arm64.txt`. A move of the version that keeps an old
  sum would fail those Jobs, so it is refused (H6.3e). So is a sum that is not 64 lowercase hex
  digits, whether or not the version moved. A sum may move alone.

- **A k3s downgrade.** `k3s_version` is a forward-only pin of its own kind (H6.3c). A decrease
  is refused unless `k3s_downgrade_acknowledged` in the same file equals the new pin, and a
  raise must leave that key absent. The acknowledged decrease is the H6.6 rollback, which
  lowers the pin after a hand downgrade. `k3s_version` is not in PINS because a bump of it
  legitimately changes the vendored schemas and other roles, which the alone rule would refuse.

Exit codes: 0 clean; 1 refused; 2 a pin could not be read, so the check could not judge.

Run: uv run python scripts/validate/cluster_pins.py --base origin/master
     uv run pytest scripts/validate/tests/pins/test_validate_cluster_pins.py
"""

import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

from lib import yaml_fast
from lib.cli_help import ArgumentParser
from lib.cluster_pin import (
    PINS,
    ROLES,
    VARS_YAML,
    Pin,
    Unjudged,
    files_setting,
    pins_at,
    version,
)
from lib.git import git, git_stdout
from lib.path_kinds import is_doc
from lib.repo_paths import REPO

CLEAN, REFUSED, UNJUDGED = 0, 1, 2

K3S_DEFAULTS = "k8s/roles/system-upgrade/defaults/main.yml"
K3S_KEY, K3S_ACK_KEY = "k3s_version", "k3s_downgrade_acknowledged"
K3S_VERSION = re.compile(r"v(\d+)\.(\d+)\.(\d+)\+k3s(\d+)")
# Each sum's key, and where its value comes from.
K3S_SUMS = {
    "k3s_binary_sha256_amd64": "the `k3s` line of that release's sha256sum-amd64.txt",
    "k3s_binary_sha256_arm64": "the `k3s-arm64` line of that release's sha256sum-arm64.txt",
}
K3S_SUM = re.compile(r"[0-9a-f]{64}")


class K3sPin(NamedTuple):
    """The k3s keys of one side of a PR, each None where the file or the key is absent.

    Attributes:
        version: `k3s_version`.
        ack: `k3s_downgrade_acknowledged`.
        sums: The value of each key in `K3S_SUMS`.
    """

    version: str | None
    ack: str | None
    sums: Mapping[str, str | None]


def problems(
    base: Mapping[str, Pin | None],
    head: Mapping[str, Pin | None],
    paths: Iterable[str],
) -> list[str]:
    """Each refusal for one PR, as `<path>: <reason>` lines.

    Args:
        base: each key in PINS mapped to its pin at the base, or None where no file holds it.
        head: the same at the head.
        paths: the paths the PR adds, modifies or deletes.

    Raises:
        Unjudged: a pin's value is not a version.
    """
    found: list[str] = []
    bumped: dict[str, Pin] = {}
    for key, minor_steps in PINS.items():
        old, new = base.get(key), head.get(key)
        if new is None:
            if old is not None:
                found.append(
                    f"{old.path}: {key} is gone at the head, so no later PR can be "
                    "checked against it"
                )
            continue
        if old is None or old.value == new.value:
            continue
        was, now = version(old), version(new)
        if now < was:
            found.append(
                f"{new.path}: {key} decreases from {old.value} to {new.value}. "
                "Move the pin back in a forward PR instead"
            )
            continue
        bumped[key] = new
        if minor_steps and (now[0] != was[0] or now[1] - was[1] > 1):
            found.append(
                f"{new.path}: {key} moves from {old.value} to {new.value}, which skips a "
                "minor release. Bump one minor at a time"
            )
    if len(bumped) > 1:
        found.append(
            f"{next(iter(bumped.values())).path}: {' and '.join(bumped)} both move in one "
            "PR. Bump each pin in a PR of its own"
        )
    for key, pin in bumped.items():
        allowed = {pin.role_dir}
        if (old := base.get(key)) is not None:
            allowed.add(old.role_dir)
        for path in sorted(paths):
            if not is_doc(path) and not any(path.startswith(d) for d in allowed):
                found.append(
                    f"{path}: the PR bumps {key}, so it may change only "
                    f"{' and '.join(sorted(allowed))} and docs"
                )
    return found


def k3s_problems(base: K3sPin, head: K3sPin) -> list[str]:
    """Each refusal for the k3s keys moving from `base` to `head`.

    Raises:
        Unjudged: the head holds a version and no sum, or a version that moved is not
            `vX.Y.Z+k3sN`.
    """
    old, new = base.version, head.version
    if new is None:
        if old is None:
            return []
        return [
            f"{K3S_DEFAULTS}: {K3S_KEY} is gone at the head, so no later PR can be "
            "checked against it"
        ]
    found = []
    for key, source in K3S_SUMS.items():
        digest = head.sums.get(key)
        if digest is None:
            raise Unjudged(f"{K3S_DEFAULTS}: {key} is absent at the head")
        if not K3S_SUM.fullmatch(digest):
            found.append(f"{K3S_DEFAULTS}: {key} is not 64 lowercase hex digits")
        if old not in (None, new) and digest == base.sums.get(key):
            found.append(
                f"{K3S_DEFAULTS}: {K3S_KEY} moved {old} -> {new} and {key} did not. "
                f"Take {source}."
            )
    if old is None or old == new:
        return found
    parsed = []
    for value in (old, new):
        match = K3S_VERSION.fullmatch(value)
        if not match:
            raise Unjudged(f"{K3S_DEFAULTS}: {value!r} is not a vX.Y.Z+k3sN version")
        parsed.append(tuple(int(g) for g in match.groups()))
    if parsed[1] < parsed[0]:
        if head.ack != new:
            found.append(
                f"{K3S_DEFAULTS}: {K3S_KEY} decreases from {old} to {new}. SUC's "
                f"upgrade.sh refuses an older binary, so set {K3S_ACK_KEY}: {new} in the "
                "same file after the hand downgrade "
                "(docs/recovery/upgrades/k3s-upgrade.md, Rollback)"
            )
    elif head.ack is not None:
        found.append(
            f"{K3S_DEFAULTS}: {K3S_KEY} rises from {old} to {new} while {K3S_ACK_KEY} "
            "is set. Remove the key in the bump"
        )
    return found


def k3s_values_at(sha: str, repo: Path = REPO) -> K3sPin:
    """The k3s keys at `sha`."""
    shown = git("show", f"{sha}:{K3S_DEFAULTS}", cwd=repo, check=False)
    if shown.returncode != 0:
        return K3sPin(None, None, {})
    data = yaml_fast.safe_load(shown.stdout)
    if not isinstance(data, dict):
        raise Unjudged(f"{K3S_DEFAULTS} is not a mapping at {sha[:9]}")
    values = []
    for key in (K3S_KEY, K3S_ACK_KEY):
        value = data.get(key)
        if value is not None and not isinstance(value, str):
            raise Unjudged(f"{K3S_DEFAULTS}: {key} is not a string at {sha[:9]}")
        values.append(value)
    sums = {key: None if data.get(key) is None else str(data[key]) for key in K3S_SUMS}
    return K3sPin(values[0], values[1], sums)


# A quote opens a scalar after whitespace or `{[,:`; a quote inside a bare word, as in `x's`,
# opens none.
QUOTE_OPENERS = " \t{[,:"
# What may precede a quoted scalar once whitespace is skipped; `-` and `?` are block indicators.
SCALAR_STARTERS = "{[,:"
# A tag, an anchor or a flow `?` explicit-key indicator, which sit between a collection
# indicator and the scalar they apply to.
NODE_PROPERTY = re.compile(r"(^|[\s{\[,])([!&]\S*|\?)$")


def opens_scalar(line: str, i: int, closed: int) -> bool:
    """Whether the quote at `line[i]` starts a quoted scalar, not text inside a plain one.

    `closed` is the index of the quote that closed the last quoted scalar, or -1.
    """
    if i == 0:
        return True
    if line[i - 1] not in QUOTE_OPENERS:
        return False
    if line[i - 1] == ":":
        # A `:` with no space after it is an indicator only behind a quoted key.
        return len(line[: i - 1].rstrip(" \t")) - 1 == closed
    before = line[:i].rstrip(" \t")
    while True:
        if not before.strip(" \t-?") or before[-1] in SCALAR_STARTERS:
            return True
        prop = NODE_PROPERTY.search(before)
        if not prop:
            return False
        before = before[: prop.start(2)].rstrip(" \t")


def code_part(line: str) -> str:
    """`line` with its comment cut off, so a key quoted in the comment is not read.

    A comment starts at an unquoted `#` that opens the line or follows a space or tab. U+00A0
    and the other characters `isspace()` takes are part of a plain scalar. A `#` inside a
    value, as in `{note: "see #1", ...}`, starts none, so an assignment after it still counts.
    An unclosed quote keeps the rest of the line, which errs toward reading an assignment.
    """
    quote, escaped, closed = "", False, -1
    for i, char in enumerate(line):
        if quote:
            # A double-quoted YAML scalar escapes with `\`, a single-quoted one with `''`.
            if escaped:
                escaped = False
            elif char == "\\" and quote == '"':
                escaped = True
            elif char == quote == "'" and line[i + 1 : i + 2] == "'":
                escaped = True
            elif char == quote:
                quote, closed = "", i
        elif char in "\"'" and opens_scalar(line, i, closed):
            quote = char
        elif char == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def assigns(key: str, line: str) -> bool:
    """Whether `line` assigns `key` at any indent: YAML `key:` or a flow `{key: v}`.

    A key quoted in the line's comment is no assignment.
    """
    return bool(re.search(rf"""(^|[\s{{,"'-]){key}["']?\s*:""", code_part(line)))


def files_assigning(key: str, sha: str, repo: Path = REPO) -> list[str]:
    """Every file a render reads vars from that assigns `key` at `sha`."""
    hits = git("grep", "-n", "-F", key, sha, "--", *VARS_YAML, cwd=repo, check=False)
    if hits.returncode not in (0, 1):
        raise Unjudged(f"git grep for {key} at {sha[:9]} failed: {hits.stderr}")
    found: dict[str, None] = {}
    for hit in hits.stdout.splitlines():
        _sha, path, _lineno, line = hit.split(":", 3)
        if assigns(key, line):
            found[path] = None
    return list(found)


def overrides(sha: str, repo: Path = REPO) -> list[str]:
    """A refusal for each file at `sha` that assigns a pin, other than the role file holding it.

    Inventory, play vars and task vars take precedence over role defaults, so a pin set there
    would move the deployed version while the role file, which `pins_at` reads, stays the same.
    """
    found: list[str] = []
    for key in PINS:
        holders = {f for f in files_setting(key, sha, repo) if f.startswith(ROLES)}
        found += [
            f"{path}: {key} is set outside the role file that holds the pin, where it "
            "would override the role's pin unchecked. Set it in that role file only"
            for path in files_assigning(key, sha, repo)
            if path not in holders
        ]
    return found


def check(base: str, head: str, repo: Path = REPO) -> int:
    """Judge `base..head` in `repo`, each side's pins read from its own tree."""
    base, head = (
        git_stdout("rev-parse", "--verify", f"{r}^{{commit}}", cwd=repo)
        for r in (base, head)
    )
    paths = git_stdout(
        "diff", "--no-renames", "--name-only", base, head, cwd=repo
    ).split()
    try:
        found = (
            overrides(head, repo)
            + problems(pins_at(base, repo), pins_at(head, repo), paths)
            + k3s_problems(k3s_values_at(base, repo), k3s_values_at(head, repo))
        )
    except Unjudged as exc:
        print(f"[FAIL] cluster-pins: cannot judge. {exc}", file=sys.stderr)
        return UNJUDGED
    for line in found:
        print(f"[FAIL] {line}", file=sys.stderr)
    if not found:
        print(f"cluster-pins: {base[:9]}..{head[:9]} moves no pin the wrong way")
    return REFUSED if found else CLEAN


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--base", required=True, help="the PR's base commit")
    parser.add_argument(
        "--head", default="HEAD", help="the PR's head commit (default HEAD)"
    )
    args = parser.parse_args(argv)
    return check(args.base, args.head)


if __name__ == "__main__":
    sys.exit(main())
