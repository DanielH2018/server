"""Which dotfiles updates may land without the operator: small version bumps, and nothing else.

The operator ruled on 2026-12-27 that every small update lands unattended: CI actions, test-only
packages, container images and the tools installed on the machines. A major version, or a change
that is more than a version number, needs the operator's approval of the PR's head.

The judgement reads what each changed line holds, never the PR's title, labels or branch name.
An image digest is also dated at Docker Hub, because its passed soak status shows no wait.
"""

import re
from collections.abc import Callable
from datetime import datetime

from renovate_floor import TagPush, changed_lines, digest_age_problem

# The dotfiles renovate.json's `minimumReleaseAge` holds the same number.
DIGEST_SOAK_DAYS = 7

# Every file the dotfiles renovate.json pins a version in. A PR that changes another file needs
# approval, so a pin file missing here costs an approval and never an unchecked landing.
PIN_FILES = (
    re.compile(r"\.github/workflows/[^/]+\.yml"),
    re.compile(r"\.pre-commit-config\.yaml"),
    re.compile(r"package(-lock)?\.json"),
    re.compile(r"home/\.chezmoidata/tools\.toml"),
    re.compile(
        r"home/\.chezmoiscripts/os-linux/run_onchange_after_install-tmux\.sh\.tmpl"
    ),
    re.compile(r"home/claude-otel/docker-compose\.yml"),
    re.compile(r"home/private_dot_claude/hooks/artifact-server/Dockerfile"),
)
# A version's suffix, such as `-alpine` or `-rc1`, stays outside the match, so a change of variant
# or a pre-release is more than a version bump.
_PIN = re.compile(
    r"(?P<digest>@sha256:[0-9a-f]{64})"
    r"|(?P<commit>@[0-9a-f]{40})\b"
    r"|(?P<integrity>sha512-[A-Za-z0-9+/]{86}==)"
    r"|(?<![\w.])(?P<version>v?\d+(?:\.\d+)+[a-z]?|v\d+)(?!\w|\.\d)"
)
_NUMBERS = re.compile(r"\d+")


def _shape(line: str) -> str:
    """`line` with each version, digest, commit and integrity hash replaced by its kind."""
    return _PIN.sub(lambda pin: f"<{pin.lastgroup}>", line)


def _pins(line: str, kind: str) -> list[str]:
    return [m[0] for m in _PIN.finditer(line) if m.lastgroup == kind]


def _order(version: str) -> tuple[list[int], str]:
    numbers = [int(n) for n in _NUMBERS.findall(version)]
    return numbers, version[-1] if version[-1].isalpha() else ""


def _line_problem(old: str, new: str) -> str:
    if _shape(old) != _shape(new):
        return "changes more than version numbers"
    versions = list(zip(_pins(old, "version"), _pins(new, "version"), strict=True))
    for was, now in versions:
        if _order(was)[0][0] != _order(now)[0][0]:
            return f"moves {was} to {now}, a major version"
        if _order(now) < _order(was):
            return f"goes back from {was} to {now}"
    if _pins(old, "commit") != _pins(new, "commit") and all(
        a == b for a, b in versions
    ):
        return "moves an action's commit with no new version"
    return ""


def pin_problems(
    files: list[dict], tag_push: Callable[[str], TagPush], now: datetime
) -> list[str]:
    """Why the PR's REST pulls-files listing is more than small version bumps; empty when it is not.

    Every removed line pairs, in order, with an added line that differs from it only in its
    versions and hashes. A file GitHub sends no patch for is a problem, because nothing shows
    what it changes. `tag_push` is what Docker Hub serves for a `python` tag, and raises
    ValueError when that cannot be read.
    """
    problems = [] if files else ["GitHub listed no changed file"]
    for entry in files:
        path, patch = str(entry.get("filename") or ""), entry.get("patch")
        if not any(shape.fullmatch(path) for shape in PIN_FILES):
            problems.append(f"{path} is not a file of version pins")
            continue
        if entry.get("status") != "modified" or not isinstance(patch, str):
            problems.append(f"{path} is not shown as edited in place")
            continue
        removed, added = changed_lines(patch)
        if not removed or len(removed) != len(added):
            problems.append(f"{path} adds or removes lines")
            continue
        found = [
            _line_problem(old, new)
            or (
                digest_age_problem(new, tag_push, now, DIGEST_SOAK_DAYS)
                if _pins(old, "digest") != _pins(new, "digest")
                else ""
            )
            for old, new in zip(removed, added, strict=True)
        ]
        problems += [f"{path} {why}" for why in dict.fromkeys(found) if why]
    return problems
