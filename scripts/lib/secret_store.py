"""Where each secret lives, and the ciphertext it has there.

A secret is a key of `secrets/secrets.yml`, or the one key of its own file
`secrets/values/<name>.sops.env`, a SOPS dotenv. A name is in one of the two. Every reader of
a secret's name or ciphertext asks this module, so none parses either place itself. Nothing
here decrypts, and a name is read from a value file's name without opening it.

The files are read under a `secrets/` directory the caller may replace, or out of a past
revision through the caller's git runner (`ciphertexts_at`). `digest_lines` adds each value
file to the lines of `cluster-vars.source`, which is what every restart digest hashes.
"""

import hashlib
from collections.abc import Callable, Iterable
from pathlib import Path

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import SECRETS
from lib.role_paths import SECRETS_FILE, VALUES_PATH

STORE_NAME = "secrets.yml"
VALUES_NAME = "values"
SUFFIX = ".sops.env"


class DuplicateSecret(ValueError):
    """A name is in two places at once. The message names it."""


def value_file(name: str, secrets_dir: Path = SECRETS) -> Path:
    """The path `name`'s own file has, whether or not it exists."""
    return secrets_dir / VALUES_NAME / f"{name}{SUFFIX}"


def file_of(name: str, secrets_dir: Path = SECRETS) -> Path:
    """The file to decrypt for `name`: its own when it has one, else `secrets.yml`."""
    own = value_file(name, secrets_dir)
    return own if own.is_file() else secrets_dir / STORE_NAME


def value_names(secrets_dir: Path = SECRETS) -> frozenset[str]:
    """The names that have their own file."""
    found = (secrets_dir / VALUES_NAME).glob("*" + SUFFIX)
    return frozenset(path.name.removesuffix(SUFFIX) for path in found)


def value_texts(secrets_dir: Path = SECRETS) -> dict[str, str]:
    """Each name that has its own file, mapped to that file's text, in name order."""
    return {
        name: value_file(name, secrets_dir).read_text()
        for name in sorted(value_names(secrets_dir))
    }


def parse(text: str, label: str = SECRETS_FILE) -> dict[str, str]:
    """Each key of a SOPS YAML file, `secrets.yml` or a host's, mapped to its `ENC[...]` string."""
    data = as_object(yaml_fast.safe_load(text) or {}, label)
    return {str(key): str(value) for key, value in data.items() if key != "sops"}


def _value(text: str, name: str, label: str) -> str:
    """The `ENC[...]` string of `name` in the value file whose text is `text`."""
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key == name:
            return value
    raise ValueError(f"{label} holds no key {name}")


def _refuse_both(names: set[str]) -> None:
    if names:
        raise DuplicateSecret(
            f"{', '.join(sorted(names))}: in {SECRETS_FILE} and in {VALUES_PATH}; "
            "a secret lives in one place"
        )


def _store(secrets_dir: Path) -> dict[str, str]:
    path = secrets_dir / STORE_NAME
    return parse(path.read_text(), str(path)) if path.is_file() else {}


def names(secrets_dir: Path = SECRETS) -> list[str]:
    """Every secret's name, sorted.

    Raises:
        DuplicateSecret: A name is in `secrets.yml` and has its own file.
    """
    held, own = set(_store(secrets_dir)), value_names(secrets_dir)
    _refuse_both(held & own)
    return sorted(held | own)


def ciphertexts(secrets_dir: Path = SECRETS) -> dict[str, str]:
    """Each secret's `ENC[...]` string, from whichever place holds it.

    Raises:
        DuplicateSecret: A name is in `secrets.yml` and has its own file.
        ValueError: A value file holds no key of its own name.
    """
    held = _store(secrets_dir)
    own = {}
    for name in sorted(value_names(secrets_dir)):
        path = value_file(name, secrets_dir)
        own[name] = _value(path.read_text(), name, str(path))
    _refuse_both(set(held) & set(own))
    return held | own


def ciphertexts_at(git: Callable[..., str], rev: str) -> dict[str, str]:
    """`ciphertexts` as the revision `rev` holds it, read through `git(*args) -> stdout`.

    A place `rev` does not have is empty.

    Raises:
        subprocess.CalledProcessError: `rev` does not name a tree, as `git` raises it.
    """
    held = store_at(git, rev)
    own = {name: value_at(git, rev, name) for name in sorted(value_names_at(git, rev))}
    _refuse_both(set(held) & set(own))
    return held | own


def store_at(git: Callable[..., str], rev: str) -> dict[str, str]:
    """Each key of `secrets.yml` at `rev`, mapped to its ciphertext; empty with no such file."""
    if not git("ls-tree", "--name-only", rev, "--", SECRETS_FILE).strip():
        return {}
    return parse(git("show", f"{rev}:{SECRETS_FILE}"), f"{rev}:{SECRETS_FILE}")


def value_names_in(paths: Iterable[str]) -> frozenset[str]:
    """The names whose own file is one of the repo-relative `paths`."""
    return frozenset(
        path.removeprefix(VALUES_PATH).removesuffix(SUFFIX)
        for path in paths
        if path.startswith(VALUES_PATH) and path.endswith(SUFFIX)
    )


def value_names_at(git: Callable[..., str], rev: str) -> frozenset[str]:
    """`value_names` as the revision `rev` holds them."""
    listed = git("ls-tree", "--name-only", rev, "--", VALUES_PATH)
    return value_names_in(listed.splitlines())


def value_at(git: Callable[..., str], rev: str, name: str) -> str:
    """The `ENC[...]` string `name`'s own file holds at `rev`."""
    path = f"{VALUES_PATH}{name}{SUFFIX}"
    return _value(git("show", f"{rev}:{path}"), name, f"{rev}:{path}")


def digest(ciphertext: str) -> str:
    """The SHA-256 hex digest of one `ENC[...]` string."""
    return hashlib.sha256(ciphertext.encode()).hexdigest()


def digest_lines(source: Path) -> dict[str, str]:
    """Each key a restart digest can hash, mapped to its `<key> <sha256> [<manifest>]` line.

    The lines are those of `cluster-vars.source` at `source`, plus one for each secret that
    has its own file in the `values/` beside it, in key order. A rotation of a key moves its
    line, so a digest over the line moves with it. An absent `source` holds no line.

    Raises:
        DuplicateSecret: A key has a `.source` line and its own file.
    """
    text = source.read_text() if source.is_file() else ""
    lines = {
        fields[0]: line
        for line in text.splitlines()
        if not line.startswith("#") and len(fields := line.split()) in (2, 3)
    }
    for name in value_names(source.parent):
        if name in lines:
            raise DuplicateSecret(
                f"{name}: in {source.name} and in {VALUES_PATH}; remove the .source line"
            )
        path = value_file(name, source.parent)
        lines[name] = f"{name} {digest(_value(path.read_text(), name, str(path)))}"
    return dict(sorted(lines.items()))
