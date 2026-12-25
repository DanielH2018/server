"""Census rows over `.gitleaks.toml`, and over the written commands that open a secret.

`test_census_rows_roles.py` runs the rows. A row parses its file in its offence, and its red half
is a small document that breaks the one property the row holds.
"""

import re
import tomllib

from _row_table import Census, Subject, tracked
from lib import secret_store
from lib.repo_paths import REPO

GITLEAKS = ".gitleaks.toml"
_RUNBOOK = "docs/recovery/break-glass.md"
_ANCHORED = (
    r"^secrets/values/[^/]+\.sops\.(env|bin)$",
    r"^out/cluster/cluster-vars/[^/]+\.sops\.env$",
)
_PACKAGE_DIR = "usr/lib/homelab/secrets"


def _toml(*paths: str) -> Subject:
    return Subject(
        GITLEAKS,
        "[[allowlists]]\npaths = [" + ", ".join(f"'''{p}'''" for p in paths) + "]\n",
    )


def _allowlist_paths(subject: Subject) -> list[str]:
    return [
        p
        for allowlist in tomllib.loads(subject.text).get("allowlists", [])
        for p in allowlist.get("paths", [])
    ]


def _unanchored_paths(subject: Subject) -> list[str]:
    paths = _allowlist_paths(subject)
    found = [
        f"{p!r} lacks ^ or $"
        for p in paths
        if not (p.startswith("^") and p.endswith("$"))
    ]
    found += [
        f"no entry for {name}"
        for name in ("secrets", "cluster-vars")
        if not any(name in p for p in paths)
    ]
    return found


def _named_secrets(subject: Subject) -> list[tuple[str, str]]:
    """Each `(secret, file)` a one-line command names."""
    return [
        (name[1], path[0])
        for line in subject.text.splitlines()
        if (name := re.search(r"""'\["([a-z0-9_]+)"\]'""", line))
        and (path := re.search(r"secrets/[\w./-]+\.(yml|yaml|env|bin)", line))
    ]


def _opens_another_file(subject: Subject) -> list[str]:
    held = secret_store.names()
    return [
        f"{path} does not hold {name}"
        for name, path in _named_secrets(subject)
        if name not in held or REPO / path != secret_store.value_file(name)
    ]


def _exempts_only(marker: str, exempt: tuple[str, ...], refuse: tuple[str, ...]):
    def offence(subject: Subject) -> list[str]:
        regexes = [re.compile(p) for p in _allowlist_paths(subject) if marker in p]
        if not regexes:
            return [f"no allowlist path names {marker}"]
        covers = lambda path: any(r.search(path) for r in regexes)
        return [f"does not exempt {p}" for p in exempt if not covers(p)] + [
            f"exempts {p}" for p in refuse if covers(p)
        ]

    return offence


SECRETS_CONFIG_ROWS = (
    Census(
        name="gitleaks-allowlist-paths-are-anchored",
        reason=(
            "gitleaks searches an allowlist `paths` regex rather than matching it against the "
            "whole path. An unanchored entry for a secret's file also exempts its `.bak` and a "
            "copy under another directory, and a plaintext secret committed there goes unscanned. "
            "The SOPS-ciphertext entries matter most, because each exempts a file from every rule. "
            "Each regex starts with `^` and ends with `$`. The row also names the `secrets` and "
            "`cluster-vars` entries it must find."
        ),
        files=lambda: [GITLEAKS],
        offence=_unanchored_paths,
        red=(
            *(_toml(*_ANCHORED, bad) for bad in (r"secrets/values/", r"^a", r"a$")),
            _toml(_ANCHORED[0]),
        ),
        green=(_toml(*_ANCHORED),),
    ),
    Census(
        name="gitleaks-value-file-entries-exempt-one-secrets-own-file",
        reason=(
            "The entries for a secret's own file exempt that ciphertext file, in the tree and "
            "in a package root, and nothing beside it: not a `.bak` copy, a file without "
            "`.sops`, one in a subdirectory, or the same path under another prefix. Each is a "
            "place a plaintext secret could be committed unscanned. A package root is scanned "
            "as `gitleaks dir .`, so its paths start at `usr/`."
        ),
        files=lambda: [GITLEAKS],
        offence=_exempts_only(
            "values",
            (
                "secrets/values/a_token.sops.env",
                "secrets/values/a_key.sops.bin",
                f"{_PACKAGE_DIR}/values/a_token.sops.env",
            ),
            (
                "secrets/values/a_token.sops.env.bak",
                "secrets/values/a_token.env",
                "secrets/values/a_key.bin",
                "secrets/values/sub/a_token.sops.env",
                f"{_PACKAGE_DIR}/values/a_token.env",
                f"etc/{_PACKAGE_DIR}/values/a_token.sops.env",
            ),
        ),
        red=(
            _toml(r"secrets/values/[^/]+\.sops\.env", r"values/"),
            _toml(r"^secrets/values/[^/]+\.sops\.(env|bin)$"),
        ),
        green=(
            _toml(
                r"^secrets/values/[^/]+\.sops\.(env|bin)$",
                r"^usr/lib/homelab/secrets/values/[^/]+\.sops\.env$",
            ),
        ),
    ),
    Census(
        name="a-written-command-opens-the-file-that-holds-its-secret",
        reason=(
            "A runbook command such as `sops -d --extract '[\"<name>\"]' <file>` names one secret "
            "and one file. A rename, a retirement and a change of format each change which file "
            "that is, and the command then fails for the operator in the middle of a recovery."
        ),
        files=lambda: tracked("*.md", "*.py", "*.sh", ":!docs/archive", ":!*/tests/*"),
        offence=_opens_another_file,
        red=(
            Subject(
                _RUNBOOK,
                "sops -d --extract '[\"no_such\"]' secrets/values/no_such.sops.env\n",
            ),
            Subject(
                _RUNBOOK,
                "sops -d --extract '[\"longhorn_b2_endpoint\"]' secrets/values/x.sops.env\n",
            ),
        ),
        green=(
            Subject(_RUNBOOK),
            Subject(_RUNBOOK, "sops set '[\"$KEY\"]' secrets/x\n"),
        ),
        must_find=frozenset({_RUNBOOK}),
        count=lambda subject: len(_named_secrets(subject)),
    ),
)
