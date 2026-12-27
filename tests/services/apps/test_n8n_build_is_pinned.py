"""Guard: the npm package both n8n images install is pinned, and Renovate can read each pin.

An unpinned `npm install -g` in `k8s/roles/n8n/templates/Dockerfile.j2`, or an unpinned
`pnpm add` in `Dockerfile-runners.j2`, takes whatever npm serves on each rebuild, and nothing
records which version a pod carries. Two halves here: each Dockerfile carries an exact version,
and the renovate.json regex manager over both files extracts it, so a bump arrives as a PR
rather than as a silent change on the next rebuild. The first half
reads the RENDERED build text; the second stays on the source, because that is the file Renovate
itself reads.

Run: uv run pytest tests/services/apps/test_n8n_build_is_pinned.py
"""

import json
import re

import pytest

from _helpers import K8S_ROLES, REPO
from _k8s_render import rendered_build_text

# The source template, for the Renovate half alone: Renovate reads the file on disk, braces
# intact, so asserting its matchString against a render would claim something false about the
# real system. The pin halves read the rendered build text.
DOCKERFILES = (
    K8S_ROLES / "n8n" / "templates" / "Dockerfile.j2",
    K8S_ROLES / "n8n" / "templates" / "Dockerfile-runners.j2",
)
RENOVATE = REPO / "renovate.json"

_NPM_INSTALL = re.compile(r"^\s*RUN\s+npm\s+install\s+-g\s+(.+?)\s*$", re.MULTILINE)
# A comment line is skipped: the Dockerfile's prose names the command it explains.
_PNPM_ADD = re.compile(
    r"^(?!\s*#)[^\n]*?\bpnpm\s+add\s+(.+?)\s*(?:&&|\\|;|$)", re.MULTILINE
)
_PINNED = re.compile(r"^[@A-Za-z0-9._/-]+@\d+\.\d+\.\d+$")


def npm_packages(dockerfile: str) -> list[str]:
    """Every package an `npm install -g` or a `pnpm add` names, with its version."""
    return [
        package
        for pattern in (_NPM_INSTALL, _PNPM_ADD)
        for packages in pattern.findall(dockerfile)
        for package in packages.split()
        if not package.startswith("-")
    ]


def _fuzzball_manager() -> dict:
    managers = json.loads(RENOVATE.read_text())["customManagers"]
    matches = [m for m in managers if m.get("depNameTemplate") == "fuzzball"]
    assert len(matches) == 1, (
        "renovate.json needs exactly one regex manager for fuzzball"
    )
    return matches[0]


@pytest.mark.parametrize("template", ["Dockerfile.j2", "Dockerfile-runners.j2"])
def test_every_npm_package_is_pinned_exactly(template: str) -> None:
    packages = npm_packages(rendered_build_text("n8n", template))
    assert any(p.startswith("fuzzball@") for p in packages), packages
    assert not [p for p in packages if not _PINNED.match(p)]


def test_renovate_reads_the_pin_from_the_dockerfile() -> None:
    manager = _fuzzball_manager()
    assert manager["datasourceTemplate"] == "npm"
    pattern = manager["managerFilePatterns"][0].strip("/")
    (match_string,) = manager["matchStrings"]
    # Renovate's JS named group `(?<v>` is Python's `(?P<v>`; the same rewrite
    # scripts/tests/test_renovate_managers.py applies to every manager. A non-capturing
    # `(?:` passes through unchanged.
    match_re = re.compile(match_string.replace("(?<", "(?P<"))
    for dockerfile in DOCKERFILES:
        assert re.search(pattern, dockerfile.relative_to(REPO).as_posix()), (
            f"the manager's file pattern does not name {dockerfile.name}"
        )
        m = match_re.search(dockerfile.read_text())
        assert m, f"the manager's matchString finds no pin in {dockerfile.name}"
        assert re.fullmatch(r"\d+\.\d+\.\d+", m.group("currentValue"))


@pytest.mark.parametrize(
    ("line", "package"),
    [
        pytest.param("RUN npm install -g fuzzball\n", "fuzzball", id="bare-npm"),
        pytest.param(
            "RUN cd /opt/runners/extra-js \\\n    && /usr/local/bin/pnpm add fuzzball \\\n"
            "    && ln -s a b\n",
            "fuzzball",
            id="bare-pnpm-in-a-multi-line-run",
        ),
        pytest.param(
            "RUN npm install -g fuzzball@^2.2.0\n", "fuzzball@^2.2.0", id="range"
        ),
    ],
)
def test_a_floating_install_is_flagged(line: str, package: str) -> None:
    assert npm_packages(line) == [package]
    assert not _PINNED.match(package)
