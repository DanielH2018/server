"""Where each secret lives, and the ciphertext it has there.

Each secret has one file of its own under `secrets/values/`, named for it. Every reader of a
secret's name or ciphertext asks this module, so none parses a file itself. Nothing here
decrypts, and a name is read from the file's name without opening it.

A file has one of two formats, and its suffix says which:

- `<name>.sops.env`, a SOPS dotenv holding the one key `<name>`. Flux substitutes such a value
  into the manifests, and a host reads it too;
- `<name>.sops.bin`, SOPS's binary format: a JSON object whose `data` is the ciphertext of the
  whole value. It carries any bytes, line breaks and all-digit values among them, which a
  substitution cannot. A role that names the secret in a `render_sops_manifests` entry gets it
  as one field of a Secret.

The files are read under a `secrets/` directory the caller may replace, or out of a past
revision through the caller's git runner (`sealed_at`).
"""

import hashlib
import json
from collections.abc import Callable, Iterator
from pathlib import Path

from lib.repo_paths import SECRETS

VALUES_NAME = "values"
SUFFIX = ".sops.env"
WHOLE_SUFFIX = ".sops.bin"
# The one key of a binary-format file.
WHOLE_KEY = "data"


def whole_file(name: str, secrets_dir: Path = SECRETS) -> Path:
    """The path `name`'s file has in the binary format, whether or not it exists."""
    return secrets_dir / VALUES_NAME / f"{name}{WHOLE_SUFFIX}"


def value_file(name: str, secrets_dir: Path = SECRETS) -> Path:
    """The path of `name`'s file, or the dotenv path it would have when it has none."""
    whole = whole_file(name, secrets_dir)
    return whole if whole.is_file() else whole.with_name(f"{name}{SUFFIX}")


def value_key(name: str, secrets_dir: Path = SECRETS) -> str:
    """The key that holds `name`'s value in its file, as `sops --extract` takes it."""
    return WHOLE_KEY if whole_file(name, secrets_dir).is_file() else name


def name_of(path: str) -> str | None:
    """The secret the file at `path` is named for, or None when its suffix is no secret's."""
    filename = path.rpartition("/")[2]
    for suffix in (SUFFIX, WHOLE_SUFFIX):
        if filename.endswith(suffix):
            return filename.removesuffix(suffix)
    return None


def dotenv_form(text: str, label: str) -> str:
    """The text of the value file `label`, as the dotenv SOPS would write for it.

    One set of readers and checks then takes both formats. In the binary format, `data`
    becomes the line `<name>=`, and each metadata field the `sops_` line SOPS gives it. A key
    the JSON repeats becomes a repeated line. A dotenv is returned as it is.

    Raises:
        ValueError: The text of a binary-format file is not a JSON object.
    """
    if not label.endswith(WHOLE_SUFFIX):
        return text
    # The hook keeps a repeated key, and tells an object, a tuple, from an array, a list.
    pairs = json.loads(text, object_pairs_hook=tuple)
    if not isinstance(pairs, tuple):
        raise ValueError(f"{label} is not a JSON object")
    lines: list[str] = []
    for key, value in pairs:
        if key == "sops" and isinstance(value, tuple):
            for field, held in value:
                lines += _flat(f"sops_{field}", held)
        else:
            lines += _flat(name_of(label) if key == WHOLE_KEY else key, value)
    return "".join(f"{line}\n" for line in lines)


def _flat(prefix: str | None, value: object) -> Iterator[str]:
    """The `key=value` lines SOPS flattens a JSON value into, under `prefix`."""
    if isinstance(value, tuple):
        for key, held in value:
            yield from _flat(f"{prefix}__map_{key}", held)
    elif isinstance(value, list):
        for index, held in enumerate(value):
            yield from _flat(f"{prefix}__list_{index}", held)
    else:
        yield f"{prefix}={value}".replace("\n", "\\n")


def names(secrets_dir: Path = SECRETS) -> list[str]:
    """Every secret's name, sorted."""
    found = (name_of(path.name) for path in (secrets_dir / VALUES_NAME).glob("*"))
    return sorted({name for name in found if name})


def whole_names(secrets_dir: Path = SECRETS) -> frozenset[str]:
    """The names whose file is in the binary format."""
    return frozenset(
        name for name in names(secrets_dir) if whole_file(name, secrets_dir).is_file()
    )


def value_texts(secrets_dir: Path = SECRETS) -> dict[str, str]:
    """Each secret mapped to its file's text, in name order."""
    return {
        name: value_file(name, secrets_dir).read_text() for name in names(secrets_dir)
    }


def ciphertext(text: str, name: str) -> str:
    """The `ENC[...]` string of `name` in `text`, its file in `dotenv_form`.

    Raises:
        ValueError: `text` holds no such key.
    """
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key == name:
            return value
    raise ValueError(f"the file of {name} holds no key of that name")


def digests(secrets_dir: Path = SECRETS) -> dict[str, str]:
    """Each secret mapped to the SHA-256 of its ciphertext, in name order.

    Every restart digest hashes these, so a rotated secret restarts what reads it.

    Raises:
        ValueError: A file holds no key of its own name.
    """
    out = {}
    # DECIDED: the digest is of the ciphertext, not a keyed hash of the value. A new recipient
    # key therefore restarts every reader and re-runs every verify Job.
    for name in names(secrets_dir):
        path = value_file(name, secrets_dir)
        out[name] = digest(ciphertext(dotenv_form(path.read_text(), path.name), name))
    return out


def digest(ciphertext: str) -> str:
    """The SHA-256 hex digest of one `ENC[...]` string."""
    return hashlib.sha256(ciphertext.encode()).hexdigest()


def sealed_at(git: Callable[..., str], rev: str, path: str) -> str:
    """The value file at the repo path `path` as the revision `rev` holds it, in `dotenv_form`.

    `git(*args)` returns stdout and raises on failure.
    """
    return dotenv_form(git("show", f"{rev}:{path}"), path)
