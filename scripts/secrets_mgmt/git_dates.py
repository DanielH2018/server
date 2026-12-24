"""When each secret's value last changed, read out of git.

A rotation changes the ciphertext in the secret's file under `secrets/values/` and leaves the
registry's `last_rotated` behind, and a rotation nobody recorded then ages into a false
OVERDUE. These functions read the date back out of the git history. `secret_rotation.py sync`
writes it into the registry, where every reader takes its dates from, and `audit --check` fails
on a row left far behind.

Nothing here decrypts. Every read goes through `tools.git`, so a test drives the whole
derivation off a scratch repository.
"""

import datetime as dt
import subprocess
from collections.abc import Mapping

from lib import secret_store
from lib.role_paths import VALUES_PATH
from secrets_mgmt.rotation_tools import RotationTools
from secrets_mgmt.sealed_file import file_recipients
from secrets_mgmt.secrets_lib.registry_model import Registry


class GitDatesUnavailable(Exception):
    """Git cannot say when a secret's value last changed; the message says why."""


def _is_rotation(tools: RotationTools, sha: str, path: str, name: str) -> bool:
    """Whether the commit `sha` changed the value of `name` in its file `path`."""
    before, after = (
        secret_store.sealed_at(tools.git, rev, path) for rev in (f"{sha}^", sha)
    )
    if file_recipients(before) != file_recipients(after):
        return False
    return secret_store.ciphertext(before, name) != secret_store.ciphertext(after, name)


def derived_rotation_dates(tools: RotationTools) -> dict[str, dt.date]:
    """name -> date of the newest commit that rotated the secret; none for one git never saw.

    Only a commit that modifies a file is evidence. One that adds a file, as a new secret, a
    rename or a change of format does, encrypts a value whose age git cannot know, and the
    registry holds its date. A commit that changes the file's readers is no evidence either:
    `secret.py set` encrypts the unchanged value again for them.

    Raises:
        GitDatesUnavailable: The clone is shallow, git failed, or a revision does not parse.
            An empty result would read as "no row trails git".
    """
    found: dict[str, dt.date] = {}
    try:
        if tools.git("rev-parse", "--is-shallow-repository").strip() == "true":
            raise GitDatesUnavailable(
                "the clone is shallow: fetch full history (`git fetch --unshallow`)"
            )
        log = tools.git(
            "log", "--no-renames", "--diff-filter=M", "--name-only",
            "--format=@%H %ad", "--date=short", "--", VALUES_PATH,
        )  # fmt: skip
        for commit in log.split("@")[1:]:
            head, *paths = [line for line in commit.splitlines() if line]
            sha, day = head.split(" ", 1)
            for path in paths:
                name = secret_store.name_of(path)
                if name and name not in found and _is_rotation(tools, sha, path, name):
                    found[name] = dt.date.fromisoformat(day)
    except subprocess.CalledProcessError as exc:
        raise GitDatesUnavailable((exc.stderr or "").strip() or str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise GitDatesUnavailable(str(exc)) from exc
    return found


# DECIDED: `audit --check` lets a row trail git by this many days instead of none. A squash
# merge dates the change to the day it merges, which can be after the day `sync` wrote on the
# branch, so an exact check would fail every PR once such a merge lands. A row that trails only
# brings a reminder forward by as many days, and never delays one.
MERGE_GRACE = dt.timedelta(days=30)


def _behind(
    reg: Registry, dates: Mapping[str, dt.date]
) -> dict[str, tuple[dt.date, dt.date]]:
    """name -> (recorded, git's date) for each row git shows a later change for."""
    return {
        name: (entry.last_rotated, dates[name])
        for name, entry in reg.entries.items()
        if entry.last_rotated and name in dates and entry.last_rotated < dates[name]
    }


def rows_left_behind(reg: Registry, dates: Mapping[str, dt.date]) -> list[str]:
    """The rows whose date is more than `MERGE_GRACE` older than git's, sorted."""
    behind = _behind(reg, dates).items()
    return sorted(name for name, (old, new) in behind if new - old > MERGE_GRACE)


def advance_last_rotated(
    reg: Registry, dates: Mapping[str, dt.date]
) -> list[tuple[str, str, str]]:
    """Move `last_rotated` forward where git shows a later change.

    Returns (name, old, new) for each row advanced. Mutates `reg`; the caller saves it.

    Advance-only, so it can clear an overdue secret that a real rotation already fixed and never
    create one. A date `record` set for an app-side rotation can be later than git's, and stays.
    """
    behind = _behind(reg, dates)
    for name, (_old, new) in behind.items():
        reg.entries[name].last_rotated = new
    return [(n, old.isoformat(), new.isoformat()) for n, (old, new) in behind.items()]
