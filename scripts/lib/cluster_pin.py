"""The forward-only cluster pins, read from whichever role file holds each one at a SHA.

`validate/cluster_pins.py` judges a PR's pin moves with this reader, and `land.sh`'s pin gate
and `promote`'s forward-only rule read the same pins through it.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from lib import yaml_fast
from lib.git import git, git_stdout
from lib.repo_paths import REPO

# Whether a bump may move the pin by at most one minor release; MetalLB has no such rule upstream.
PINS: Mapping[str, bool] = {
    "k3s_longhorn_version": True,
    "k3s_metallb_version": False,
}
# YAML only: a role's CLAUDE.md or template can quote `<key>: v1.2.3` at a line start.
VARS_YAML = (
    ":(glob)k8s/**/*.yml",
    ":(glob)k8s/**/*.yaml",
    ":(glob)estate/**/*.yml",
    "hosts/vars.yml",
    ":(glob)hosts/*/vars.yml",
)
ROLES = "k8s/roles/"
VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


class Unjudged(Exception):
    """A pin's file or value cannot be read, so no verdict is possible."""


@dataclass(frozen=True)
class Pin:
    """One pin's value at one SHA, and the file that holds it."""

    path: str
    value: str

    @property
    def role_dir(self) -> str:
        """The role directory holding the pin, `k8s/roles/<role>/`."""
        return "/".join(self.path.split("/")[:3]) + "/"


def version(pin: Pin) -> tuple[int, int, int]:
    """The pin's value as `(major, minor, patch)`; anything but `vX.Y.Z` is unjudged."""
    match = VERSION.fullmatch(pin.value)
    if not match:
        raise Unjudged(f"{pin.path}: {pin.value!r} is not a vX.Y.Z version")
    major, minor, patch = (int(g) for g in match.groups())
    return major, minor, patch


def files_setting(key: str, sha: str, repo: Path = REPO) -> list[str]:
    """Every YAML file under `k8s/` or a vars file that sets `key` at the top level at `sha`."""
    hits = git(
        "grep", "-l", "-E", f"^{key}:", sha, "--", *VARS_YAML, cwd=repo, check=False
    )
    if hits.returncode not in (0, 1):
        raise Unjudged(f"git grep for {key} at {sha[:9]} failed: {hits.stderr}")
    return [line.split(":", 1)[1] for line in hits.stdout.splitlines()]


def pins_at(sha: str, repo: Path = REPO) -> dict[str, Pin | None]:
    """Each key in PINS mapped to its pin at `sha`, read from whichever role file holds it."""
    found: dict[str, Pin | None] = {}
    for key in PINS:
        files = [f for f in files_setting(key, sha, repo) if f.startswith(ROLES)]
        if len(files) > 1:
            raise Unjudged(f"{key} is set in {len(files)} files at {sha[:9]}: {files}")
        if not files:
            found[key] = None
            continue
        data = yaml_fast.safe_load(git_stdout("show", f"{sha}:{files[0]}", cwd=repo))
        value = data.get(key) if isinstance(data, dict) else None
        if not isinstance(value, str):
            raise Unjudged(f"{files[0]}: {key} is not a string at {sha[:9]}")
        found[key] = Pin(files[0], value)
    return found
