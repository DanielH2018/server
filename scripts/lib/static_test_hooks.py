"""The prek hooks that run the repo's static tests at commit, read from `prek.toml`.

`dev/repo_guards.py` runs the tests they name before a PR opens, and the fan-out review
pipeline skips the hooks by id while a daniel-server implementer writes code. Both read the
list here, so a new sibling hook reaches both.
"""

import tomllib
from pathlib import Path

ID_PREFIX = "static-ratchet-tests"


def static_test_hooks(repo: Path) -> dict[str, str]:
    """Each `static-ratchet-tests*` hook in `repo`'s `prek.toml`: its id, and its entry."""
    config = tomllib.loads((repo / "prek.toml").read_text())
    return {
        hook["id"]: hook["entry"]
        for section in config["repos"]
        for hook in section.get("hooks", [])
        if hook["id"].startswith(ID_PREFIX)
    }
