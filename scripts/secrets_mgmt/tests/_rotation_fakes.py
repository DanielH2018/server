"""Fakes for every `RotationTools` boundary, so the tests around it patch nothing.

Every fake appends `(name, args, kwargs)` to a shared `calls` list, which is how a test proves
"the registry was saved" or "it was not" without reading source.
"""

import datetime as dt
from dataclasses import dataclass, field

from lib import secret_store
from lib.role_paths import VALUES_PATH

# Package-qualified: a bare `import rotation_tools` binds a SECOND module object in a pytest
# session.
from secrets_mgmt.rotation_tools import RotationTools
from secrets_mgmt.secrets_lib.registry_model import (
    Registry,
    dump_registry,
    parse_registry,
)

TODAY = dt.date(2026, 9, 1)


@dataclass
class Fakes:
    """What each fake answers; every field is a per-test override."""

    registry: dict = field(default_factory=lambda: {"entries": {}})
    names: list[str] = field(default_factory=list)
    today: dt.date = TODAY
    # Newest-first (sha, "YYYY-MM-DD", name, text of its file before, and after), one per commit
    # that modified a secret's file.
    history: list[tuple[str, str, str, str, str]] = field(default_factory=list)
    git_error: BaseException | None = None
    shallow: bool = False


def build_tools(f: Fakes) -> tuple[RotationTools, list]:
    """A `RotationTools` answering from `f`, and the call record every fake appends to."""
    calls: list[tuple] = []
    log = ""
    texts = {}
    for sha, day, name, before, after in f.history:
        path = f"{VALUES_PATH}{name}{secret_store.SUFFIX}"
        log += f"@{sha} {day}\n\n{path}\n"
        texts |= {f"{sha}^:{path}": before, f"{sha}:{path}": after}

    def git(*args: str) -> str:
        calls.append(("git", args, {}))
        if f.git_error is not None:
            raise f.git_error
        if args == ("rev-parse", "--is-shallow-repository"):
            return "true\n" if f.shallow else "false\n"
        if args[0] == "log":
            return log
        if args[0] == "show" and args[1] in texts:
            return texts[args[1]]
        # The argv, so a call a caller adds does not read as a missing revision.
        raise AssertionError(f"unscripted git call: {args}")

    def load_registry(*_args, **_kwargs) -> Registry:
        calls.append(("load_registry", (), {}))
        return parse_registry(f.registry)

    def save_registry(reg: Registry, *_args, **_kwargs) -> None:
        calls.append(("save_registry", (dump_registry(reg),), {}))

    def sops_names(*_args, **_kwargs) -> list[str]:
        calls.append(("sops_names", (), {}))
        return list(f.names)

    # `tier_days` stays at its default: every test wants the real table.
    return RotationTools(
        git=git,
        today=lambda: f.today,
        load_registry=load_registry,
        save_registry=save_registry,
        sops_names=sops_names,
    ), calls


def named_calls(calls: list[tuple]) -> list[str]:
    """The name of each fake that was called, in order."""
    return [name for name, _args, _kwargs in calls]
