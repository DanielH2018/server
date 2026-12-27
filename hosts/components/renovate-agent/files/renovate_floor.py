"""The paths a Renovate PR may change only with the operator's approval, and its exceptions.

Renovate's content is app-authored version bumps, so approving every PR
would block routine updates. A PR needs the operator's approval of its head only when it
changes a path on the T2 approval floor other than by a digest-only image bump or a routine
change, or when anyone but `renovate[bot]` pushed to its branch. The lander also refuses a soak
status that `renovate[bot]` did not post.

A routine change (operator ruling 2026-12-22) is judged on what the changed file holds, never on
the PR's title, labels or branch name, and one path that is not routine makes the whole PR need
approval. `Routine` holds the two kinds: Python development tools that have been public for
`SOAK_DAYS`, and a digest bump of homelab-mcp's base image that Docker Hub has served for
`BASE_IMAGE_SOAK_DAYS`. The floor file does not name them, so a lander that reads that file
through `land_lib/policy.py` gets no exemption.

Stdlib only, like the rest of the agent. The lander reads every input: GitHub API answers with
the operator's token, at the head SHA it pins land.sh to, and Docker Hub's answer for a base
image's tag.
"""

import json
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import PurePosixPath

from ci_verdict import CommitStatus
from renovate_identity import BOT_LOGIN, is_renovate, is_renovate_login, login

# The T2 approval floor this component ships, which every T2 lander reads (A5a).
FLOOR_FILE = "/usr/lib/homelab/t2-approval-floor"
SOAK_CONTEXT = "renovate/stability-days"
# The only shape the digest-only exception admits: a host component's defaults.
_DIGEST_FILE = "hosts/components/*/defaults/main.yml"
_IMAGE_LINE = re.compile(r"^\s*[A-Za-z0-9_]+_image:\s")
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}")
_PYTHON_FILES = ("uv.lock", "pyproject.toml")
_BASE_IMAGE_FILE = "k8s/roles/homelab-mcp/templates/Dockerfile.j2"
_FROM_LINE = re.compile(
    r"^FROM python:([A-Za-z0-9_][A-Za-z0-9_.-]*)@(sha256:[0-9a-f]{64})$"
)
# How long Docker Hub must have served a base image's digest. renovate.json's rule for Docker Hub
# base-image digests holds the same number.
BASE_IMAGE_SOAK_DAYS = 3
# How long every file of a changed package must have been on PyPI: a hijacked release is usually
# pulled within days. renovate.json's pep621 rule and pyproject.toml's `exclude-newer` hold the
# same number, so a PR carries no younger package.
SOAK_DAYS = 7
_PYPI = {"registry": "https://pypi.org/simple"}
_PYPI_FILES = "https://files.pythonhosted.org/"
_EXACT_PIN = re.compile(
    r"(([A-Za-z0-9._-]+)(?:\[[A-Za-z0-9,._-]+\])?)==[A-Za-z0-9.+!]+"
)


def read_floor(path: str = FLOOR_FILE) -> tuple[str, ...]:
    """The entries in the floor file at `path`, without blank lines and `#` comments.

    Raises:
        OSError: the file cannot be read.
        ValueError: the file names no entry. An empty floor would approve every path, so it
            is refused rather than read as "nothing needs approval".
    """
    with open(path, encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    entries = tuple(
        s for s in (line.strip() for line in lines) if s and not s.startswith("#")
    )
    if not entries:
        raise ValueError(f"{path} names no path")
    return entries


def on_floor(path: str, floor: tuple[str, ...]) -> bool:
    """Whether `path` is under an entry of `floor`.

    A plain entry is a path prefix. An entry holding `*` is a glob over the whole path, where
    `**` spans directories. `land_lib/policy.py:approval_hits` matches the same way.
    """
    for entry in floor:
        if "*" in entry:
            if PurePosixPath(path).full_match(entry):
                return True
        elif path.startswith(entry):
            return True
    return False


def changed_lines(patch: str) -> tuple[list[str], list[str]]:
    """The lines a REST `patch` removes and the lines it adds, in order."""
    removed = [line[1:] for line in patch.splitlines() if line.startswith("-")]
    added = [line[1:] for line in patch.splitlines() if line.startswith("+")]
    return removed, added


def digest_only(entry: dict) -> bool:
    """Whether a REST pulls-files `entry` changes only `@sha256:` digests of `*_image:` lines.

    Every removed line pairs, in order, with an added line that differs from it only in its
    digest. A file GitHub sends no patch for is not digest-only, because nothing shows what
    it changes.
    """
    path = entry.get("filename") or ""
    patch = entry.get("patch")
    if entry.get("status") != "modified" or not isinstance(patch, str):
        return False
    if not PurePosixPath(path).full_match(_DIGEST_FILE):
        return False
    return _only_digests_move(patch, _IMAGE_LINE)


def _only_digests_move(patch: str, line_shape: re.Pattern[str]) -> bool:
    removed, added = changed_lines(patch)
    if not removed or len(removed) != len(added):
        return False
    for old, new in zip(removed, added, strict=True):
        if not (line_shape.match(old) and line_shape.match(new)):
            return False
        if old == new or _DIGEST.sub("", old) != _DIGEST.sub("", new):
            return False
        if len(_DIGEST.findall(old)) != 1 or len(_DIGEST.findall(new)) != 1:
            return False
    return True


def floor_hits(files: list[dict], floor: tuple[str, ...]) -> list[str]:
    """Each changed path on the floor that is not a digest-only bump, in order.

    A rename is checked under its old path too, so a rename out of a floor path counts.
    """
    hits: list[str] = []
    for entry in files:
        for name in (entry.get("filename"), entry.get("previous_filename")):
            if (
                name
                and name not in hits
                and on_floor(name, floor)
                and not digest_only(entry)
            ):
                hits.append(name)
    return hits


def _is_project(entry: dict) -> bool:
    return entry["source"] == {"editable": "."}


def runtime_closure(lock: dict) -> set[str]:
    """The packages `[project] dependencies` pull in, by the parsed `uv.lock`.

    `promote.yml` runs them beside its tokens, the renderer writes every cluster manifest and
    host package with them, and `bootstrap-host.sh` runs them as root. An extra's packages count
    whether or not the extra is asked for.

    Raises:
        ValueError: the lock names no runtime dependency.
        KeyError: an entry lacks a field, or a dependency has no entry.
    """
    entries: dict[str, list[dict]] = {}
    for entry in lock["package"]:
        entries.setdefault(entry["name"], []).append(entry)
    pending = [
        dep["name"]
        for entry in lock["package"]
        if _is_project(entry)
        for dep in entry["dependencies"]
    ]
    if not pending:
        raise ValueError("uv.lock names no runtime dependency")
    closure: set[str] = set()
    while pending:
        name = pending.pop()
        if name in closure:
            continue
        closure.add(name)
        for entry in entries[name]:
            extras = entry.get("optional-dependencies", {}).values()
            for group in (entry.get("dependencies", []), *extras):
                pending += [dep["name"] for dep in group]
    return closure


def _outside_dev(lock: dict) -> list:
    """What `lock` holds besides packages and the project's dependency groups."""
    kept: list = [{k: v for k, v in lock.items() if k != "package"}]
    for entry in filter(_is_project, lock["package"]):
        metadata = entry.get("metadata", {})
        kept.append(
            {
                k: v
                for k, v in entry.items()
                if k not in ("dev-dependencies", "metadata")
            }
        )
        kept.append({k: v for k, v in metadata.items() if k != "requires-dev"})
    return kept


def _package_problem(entry: dict, closure: set[str], now: datetime) -> str:
    name = f"{entry['name']} {entry.get('version', '')}".strip()
    if entry["name"] in closure:
        return f"{name} runs with the deploy's privileges"
    files = [*entry.get("wheels", []), *filter(None, [entry.get("sdist")])]
    if entry["source"] != _PYPI or not all(
        file["url"].startswith(_PYPI_FILES) for file in files
    ):
        return f"{name} does not come from PyPI"
    if not files:
        return f"{name} names no file"
    newest = max(datetime.fromisoformat(file["upload-time"]) for file in files)
    ready = newest + timedelta(days=SOAK_DAYS)
    return f"{name} is too new until {ready:%Y-%m-%d %H:%M} UTC" if ready > now else ""


def lock_problems(base: dict, head: dict, now: datetime) -> list[str]:
    """Why the change from lock `base` to lock `head` is not routine; empty when it is.

    Every package entry that is new or differs must come from PyPI, sit outside the runtime
    closure of both locks, and hold only files uploaded `SOAK_DAYS` before `now`.
    """
    closure = runtime_closure(base) | runtime_closure(head)
    problems = []
    if _outside_dev(base) != _outside_dev(head):
        problems.append("uv.lock changes more than development packages")
    for entry in head["package"]:
        if not _is_project(entry) and entry not in base["package"]:
            problems.append(_package_problem(entry, closure, now))
    return [problem for problem in problems if problem]


def pyproject_problems(base: dict, head: dict, closure: set[str]) -> list[str]:
    """Why the change to `pyproject.toml` is not routine; empty when it is.

    Only the version of an exact `name==version` pin in a dependency group may differ, so a
    build backend, a package source, a tool's settings or a new package needs approval.
    """

    def without_version(item: object) -> object:
        pin = _EXACT_PIN.fullmatch(item) if isinstance(item, str) else None
        if pin and re.sub(r"[-_.]+", "-", pin[2]).lower() not in closure:
            return (pin[1],)
        return item

    def masked(doc: dict) -> dict:
        groups = doc.get("dependency-groups", {}).items()
        masked_groups = {name: [without_version(i) for i in g] for name, g in groups}
        return {**doc, "dependency-groups": masked_groups}

    if masked(base) == masked(head):
        return []
    return ["pyproject.toml changes more than the version of a development tool"]


@dataclass(frozen=True)
class TagPush:
    """What a Docker Hub tag serves: its digest, and when that was pushed."""

    digest: str
    pushed: datetime


def parse_tag_push(payload: str) -> TagPush:
    """The `TagPush` in Docker Hub's JSON answer for one tag.

    Raises:
        ValueError: the answer is not an object with a `digest` and a zoned `tag_last_pushed`.
    """
    found = json.loads(payload)
    if not isinstance(found, dict):
        raise ValueError("Docker Hub's answer is not an object")
    digest, stamp = found.get("digest"), found.get("tag_last_pushed")
    if not isinstance(digest, str) or not isinstance(stamp, str):
        raise ValueError("Docker Hub named no digest or no push time")
    pushed = datetime.fromisoformat(stamp)
    if pushed.tzinfo is None:
        raise ValueError(f"Docker Hub's push time {stamp!r} has no zone")
    return TagPush(digest, pushed)


def digest_age_problem(
    line: str, tag_push: Callable[[str], TagPush], now: datetime, soak_days: int
) -> str:
    """Why the digest on a Dockerfile's `FROM` line is not `soak_days` old; empty when it is.

    A passed soak status does not date a digest, so the age is read from Docker Hub.
    """
    found = _FROM_LINE.fullmatch(line)
    if not found:
        return "moves a digest that no Docker Hub python tag dates"
    tag, digest = found.groups()
    try:
        push = tag_push(tag)
    except ValueError as exc:
        return f"python:{tag} cannot be aged: {exc}"
    if push.digest != digest:
        return f"Docker Hub's python:{tag} does not serve the new digest"
    ready = push.pushed + timedelta(days=soak_days)
    if ready > now:
        return f"python:{tag} is too new until {ready:%Y-%m-%d %H:%M} UTC"
    return ""


@dataclass(frozen=True)
class Routine:
    """The changes to a floor path that need no approval, for one PR.

    Attributes:
        read: the text of a repo path at the PR's merge base and at its head, in that order.
            It raises ValueError when either cannot be read.
        now: the time the soak is measured at.
        soaked: whether Renovate posted a passed soak status on the head.
        tag_push: what Docker Hub serves for a `python` tag. It raises ValueError when that
            cannot be read.
    """

    read: Callable[[str], tuple[str, str]]
    now: datetime
    soaked: bool
    tag_push: Callable[[str], TagPush]

    def problems(self, files: list[dict], hits: list[str]) -> list[str]:
        """Why the floor paths in `hits` need approval; empty when each change is routine.

        `files` is the PR's REST listing. Anything unreadable or of an unexpected shape is a
        problem, never a pass.
        """
        modified = {
            f.get("filename"): f for f in files if f.get("status") == "modified"
        }
        problems = []
        for path in hits:
            if path == _BASE_IMAGE_FILE and path in modified:
                problems += self._base_image(modified[path])
            elif path not in _PYTHON_FILES or path not in modified:
                problems.append(f"{path} is on the approval floor")
        if any(path in modified for path in hits if path in _PYTHON_FILES):
            problems += self._python()
        return problems

    def _base_image(self, entry: dict) -> list[str]:
        patch = entry.get("patch")
        if (
            not isinstance(patch, str)
            or not _only_digests_move(patch, _FROM_LINE)
            or len(changed_lines(patch)[1]) != 1
        ):
            return [f"{_BASE_IMAGE_FILE} changes more than its base image's digest"]
        if not self.soaked:
            return [f"{_BASE_IMAGE_FILE} has no passed soak status"]
        (added,) = changed_lines(patch)[1]
        problem = digest_age_problem(
            added, self.tag_push, self.now, BASE_IMAGE_SOAK_DAYS
        )
        return [problem] if problem else []

    def _python(self) -> list[str]:
        try:
            (old_lock, lock), (old_project, project) = (
                [tomllib.loads(text) for text in self.read(path)]
                for path in _PYTHON_FILES
            )
            closure = runtime_closure(old_lock) | runtime_closure(lock)
            return [
                *lock_problems(old_lock, lock, self.now),
                *pyproject_problems(old_project, project, closure),
            ]
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return [f"uv.lock cannot be judged: {type(exc).__name__}: {exc}"]


def soak_passed(statuses: list[CommitStatus]) -> bool:
    """Whether the head carries Renovate's own passed soak status; an absent one is False."""
    return _has_soak(statuses) and not soak_problem(statuses)


def soak_kept(refused: list[CommitStatus], rebuilt: list[CommitStatus]) -> bool:
    """Whether a rebuilt head's soak status allows a retry of the head it replaced.

    A status the rebuilt head carries must be Renovate's own passed one. An absent one is allowed
    only when the refused head carried none either.
    """
    if _has_soak(refused) or _has_soak(rebuilt):
        return soak_passed(rebuilt)
    return True


def _has_soak(statuses: list[CommitStatus]) -> bool:
    return any(status.context == SOAK_CONTEXT for status in statuses)


def pusher_problem(events: list[dict], head: str) -> str:
    """Why the branch's pushes are not all `renovate[bot]`'s up to `head`; empty when they are.

    `events` is the repository activity API's answer for the branch's ref, newest first.
    Renovate reuses branch names, so only the events since the newest `branch_creation` count.
    It fails closed when no creation is in the API's window.
    """
    since: list[dict] = []
    for event in events:
        since.append(event)
        if event.get("activity_type") == "branch_creation":
            break
    else:
        return "no branch creation is in the activity the API returned"
    others = sorted(
        {
            login(e.get("actor")) or "an unknown account"
            for e in since
            if not is_renovate(e.get("actor"))
        }
    )
    if others:
        return f"{', '.join(others)} pushed to the branch"
    if since[0].get("after") != head:
        return f"the newest push is not the head {head[:8]}"
    return ""


def soak_problem(statuses: list[CommitStatus]) -> str:
    """Why the soak status does not pass; empty when it is absent or `renovate[bot]`'s success.

    `statuses` is the commit statuses API's answer for the head, newest first, so the first
    one with the soak context is its current state. A status any other account posted counts
    as a failure, because the soak is Renovate's own.
    """
    for status in statuses:
        if status.context != SOAK_CONTEXT:
            continue
        if not is_renovate_login(status.creator):
            return (
                f"its {SOAK_CONTEXT} status was posted by "
                f"{status.creator}, not {BOT_LOGIN}"
            )
        if status.state != "success":
            return f"its {SOAK_CONTEXT} status has not passed"
        return ""
    return ""
