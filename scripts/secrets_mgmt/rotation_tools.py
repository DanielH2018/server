"""Every process boundary `secret_rotation.py` crosses, as one injectable object.

A test replaces one field of `RotationTools` and never a module attribute. The defaults are
the real implementations, defined HERE rather than beside their callers: `secret_rotation.py`
is the entry point, so a default imported from it would be a cycle — and, when that file runs
as `__main__`, a second copy of the module under a second name. **This module names
`secret_rotation` nowhere**, at import time or later, which is what makes it a leaf every
other module in the package can import.
"""

import datetime as dt
import os
from pathlib import Path
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from zoneinfo import ZoneInfo

import yaml


from lib import secret_store, yaml_fast
from lib.repo_paths import REPO as _REPO_PATH
from secrets_mgmt.secrets_lib.registry_model import (
    Registry,
    dump_registry,
    parse_registry,
)

# `str`, because every consumer builds paths with os.path.join.
REPO = str(_REPO_PATH)
REGISTRY_FILE = os.path.join(REPO, "secrets", "secret_rotation.yml")


def today() -> dt.date:
    """The registry's calendar day.

    Rotation dates are day-granular and the hosts, the crons and the operator all live in
    America/Chicago, so the day is pinned to that zone rather than to whichever TZ the invoking
    shell happens to carry.
    """
    return dt.datetime.now(tz=ZoneInfo("America/Chicago")).date()


def load_registry(path: str | os.PathLike = REGISTRY_FILE) -> Registry:
    """The rotation registry, parsed; an empty one when the file is absent.

    Raises:
      RegistryError: the file's shape or a value is wrong (`registry_model.parse_registry`).
    """
    if not os.path.exists(path):
        return Registry()
    with open(path) as fh:
        return parse_registry(yaml_fast.safe_load(fh))


_HEADER = """\
# Secret rotation registry — MANAGED by scripts/secrets_mgmt/secret_rotation.py.
# Plaintext on purpose (names + dates + tiers only, never values).
# `secret.py set` adds a new secret's row and dates a value it rewrites for the same readers.
# Run `secret_rotation.py sync` after removing a secret.
# You MAY edit a `tier` to override classification (both preserve it); don't hand-edit
# `last_rotated` — `record` sets it to a date only the operator knows (an app-side rotation),
# and `rename` carries a row to a new name. The audit and the Secrets page read dates from here
# alone.
# Tiers: assisted|internal|external|external-90d|pinned|ignore. `audit --check` refuses any other.
"""


def save_registry(reg: Registry, path: str | os.PathLike = REGISTRY_FILE) -> None:
    """Write `reg` back to the registry, managed header first and keys sorted."""
    body = yaml.safe_dump(dump_registry(reg), sort_keys=True, default_flow_style=False)
    replace_file(Path(path), _HEADER + body)


def replace_file(path: Path, text: str) -> None:
    """Write `text` as `path` through a temporary file, so a killed run leaves the old file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text)
    os.replace(temporary, path)


# Each tier's rotation cadence in days, or None for a tier with none. The generated tier table
# reads it too. MappingProxyType because a frozen dataclass rejects a mutable default.
DEFAULT_TIER_DAYS = MappingProxyType(
    {
        "assisted": 365,
        "internal": None,
        "external": 365,
        "external-90d": 90,
        "pinned": 730,
        "ignore": None,
    }
)


@dataclass(frozen=True)
class RotationTools:
    """Every boundary the rotation tool crosses, so a test replaces a field not a module."""

    today: Callable[[], dt.date] = today
    load_registry: Callable[..., Registry] = load_registry
    save_registry: Callable[..., None] = save_registry
    sops_names: Callable[..., list[str]] = secret_store.names
    tier_days: Mapping[str, int | None] = DEFAULT_TIER_DAYS
