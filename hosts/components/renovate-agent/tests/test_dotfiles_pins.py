"""Only small version bumps of the dotfiles' pin files land without the operator.

The accepted changes are lines Renovate wrote in real dotfiles PRs.

Run: uv run pytest hosts/components/renovate-agent/tests/test_dotfiles_pins.py
"""

from datetime import UTC, datetime, timedelta

import dotfiles_pins
import pytest
from renovate_floor import TagPush

TOOLS = "home/.chezmoidata/tools.toml"
CI = ".github/workflows/ci.yml"
IMAGE = "home/private_dot_claude/hooks/artifact-server/Dockerfile"
OTEL = "home/claude-otel/docker-compose.yml"
NOW = datetime(2026, 12, 27, tzinfo=UTC)


def _problems(files, served="1", age_days=7):
    push = TagPush(f"sha256:{served * 64}", NOW - timedelta(days=age_days))
    return dotfiles_pins.pin_problems(files, lambda tag: push, NOW)


def _image(name="python:3.15-alpine"):
    lines = [f"FROM {name}@sha256:{digit * 64}" for digit in "01"]
    return _file(IMAGE, lines[:1], lines[1:])


def _file(path, removed, added, status="modified"):
    lines = [f"-{line}" for line in removed] + [f"+{line}" for line in added]
    patch = "\n".join(["@@ -1 +1 @@", " unchanged", *lines])
    return {"filename": path, "status": status, "patch": patch}


def _action(commit, version):
    return f"      - uses: actions/checkout@{commit * 40} # {version}"


@pytest.mark.parametrize(
    "path, removed, added",
    [
        (
            IMAGE,
            [f"FROM python:3.15-alpine@sha256:{'0' * 64}"],
            [f"FROM python:3.15-alpine@sha256:{'1' * 64}"],
        ),
        (
            TOOLS,
            [
                'uv = "0.13.17"',
                'starship = { repo = "starship/starship", tag = "v1.28.0" }',
            ],
            [
                'uv = "0.14.0"',
                'starship = { repo = "starship/starship", tag = "v1.28.1" }',
            ],
        ),
        (CI, [_action("a", "v4.4.0")], [_action("b", "v4.5.0")]),
        (
            OTEL,
            ["    image: grafana/loki:3.7.9"],
            ["    image: grafana/loki:3.7.10"],
        ),
        (
            "package-lock.json",
            ['"version": "9.1.0",', f'"integrity": "sha512-{"A" * 86}=="'],
            ['"version": "9.1.1",', f'"integrity": "sha512-{"B" * 86}=="'],
        ),
    ],
    ids=["image digest", "machine tools", "CI action", "image tag", "test package"],
)
def test_a_small_version_bump_needs_no_approval(path, removed, added):
    assert _problems([_file(path, removed, added)]) == []


@pytest.mark.parametrize(
    "entry, names",
    [
        (_file(TOOLS, ['rg = "15.2.0"'], ['rg = "16.0.0"']), "a major version"),
        (
            _file(
                TOOLS, ['a = "1.2.3"', 'b = "1.2.3"'], ['a = "1.2.4"', 'b = "2.0.0"']
            ),
            "a major version",
        ),
        (_file(TOOLS, ['a = "1.2.3 3.1"'], ['a = "1.2.4 4.0"']), "a major version"),
        (_file(TOOLS, ['uv = "0.14.0"'], ['uv = "0.13.9"']), "goes back"),
        (_file(TOOLS, ['uv = "0.13.9"'], ['uv = "0.14.0-rc1"']), "more than version"),
        (
            _file(OTEL, ["image: a/loki:3.7.9"], ["image: b/loki:3.7.10"]),
            "more than version",
        ),
        (
            _file(CI, [_action("a", "v4.4.0")], [_action("b", "v4.4.0")]),
            "no new version",
        ),
        (_file(TOOLS, ['uv = "0.13.9"'], ['uv = "0.14.0"', "x = 1"]), "adds or remove"),
        (_file("bin/land", ["v=1.2.3"], ["v=1.2.4"]), "not a file of version pins"),
        (
            _file("home/package.json", ["1.2.3"], ["1.2.4"]),
            "not a file of version pins",
        ),
        (_file(TOOLS, [], ['uv = "0.14.0"'], status="added"), "edited in place"),
        ({"filename": TOOLS, "status": "modified"}, "edited in place"),
    ],
    ids=[
        "major",
        "major on a later line",
        "major later on the line",
        "downgrade",
        "pre-release",
        "another image",
        "commit moved under one version",
        "extra line",
        "another file",
        "a pin file's name in another directory",
        "new file",
        "no patch shown",
    ],
)
def test_anything_more_than_a_small_bump_is_named(entry, names):
    small = _file(IMAGE, ["FROM python:3.15.2"], ["FROM python:3.15.3"])
    [problem] = _problems([small, entry])
    assert names in problem


def test_an_empty_listing_is_no_small_bump():
    assert _problems([]) != []


@pytest.mark.parametrize(
    "entry, served, age_days, names",
    [
        (_image(), "1", 6, "too new until"),
        (_image(), "2", 30, "does not serve the new digest"),
        (_image("ghcr.io/a/b:1.2"), "1", 30, "no Docker Hub python tag dates"),
    ],
    ids=["too new", "not the served digest", "a registry with no date"],
)
def test_a_digest_docker_hub_does_not_show_to_be_old_is_named(
    entry, served, age_days, names
):
    [problem] = _problems([entry], served, age_days)
    assert names in problem
