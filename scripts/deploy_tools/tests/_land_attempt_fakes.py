"""GitHub's side of `land_lib/first_attempt.py`: a branch's heads and the attempts on them.

`_land_fakes.build_tools` wraps its own `gh` fakes in `Attempts.reads` and `Attempts.writes`,
which answer the record's calls and pass on the rest. Each attempt is stamped a minute after the
one before, so the order of `attempts` is the order GitHub recorded them in.
"""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field

from deploy_tools.land_lib import first_attempt, pr_json
from lib.json_types import JsonValue

PR_CONTEXT = f"{first_attempt.CONTEXT}/999"
type Done = subprocess.CompletedProcess[str]


@dataclass
class Attempts:
    """The record of PR 999's landing attempts.

    Attributes:
        heads: every head the branch has had, oldest first, with its commit messages.
        attempts: the heads earlier landings recorded an attempt on, oldest first. The landing
            under test adds its own.
        refused: why the post of an attempt fails, or "" to take it.
        activity: what the activity log answers in place of the one `heads` gives.
        unlisted: how many commits a compare counts but leaves out of its list.
    """

    heads: dict[str, list[str]] = field(default_factory=lambda: {"5" * 40: []})
    attempts: list[str] = field(default_factory=list)
    refused: str = ""
    activity: list[JsonValue] | Exception | None = None
    unlisted: int = 0

    def reads(self, others: Callable[..., JsonValue]) -> Callable[..., JsonValue]:
        """A `gh_json` that answers the record's reads, and any other from `others`."""

        def gh_json(*args: str, **kwargs: object) -> JsonValue:
            answer = self._read(args)
            return others(*args, **kwargs) if answer is None else answer

        return gh_json

    def writes(self, others: Callable[..., Done]) -> Callable[..., Done]:
        """A `gh` that records each attempt posted, and passes any other call to `others`."""

        def gh(*args: str, **kwargs: object) -> Done:
            if self._post(args):
                return subprocess.CompletedProcess(args, 0, "", "")
            return others(*args, **kwargs)

        return gh

    def _post(self, args: tuple[str, ...]) -> bool:
        if f"context={PR_CONTEXT}" not in args:
            return False
        if self.refused:
            raise subprocess.CalledProcessError(1, args, stderr=self.refused)
        path = next(a for a in args if "/statuses/" in a)
        self.attempts.append(path.rpartition("/")[2])
        return True

    def _read(self, args: tuple[str, ...]) -> JsonValue:
        if args[-1] == pr_json.rest_filter("headRefName"):
            return {"headRefName": "worktree-fix"}
        path = next((a for a in args if a.startswith("repos/")), "")
        if "/activity?" in path:
            return self._log()
        if "/statuses?" in path:
            sha = path.split("/commits/")[1].split("/")[0]
            stamps = enumerate(self.attempts)
            return [
                [
                    {
                        "context": PR_CONTEXT,
                        "updated_at": f"2026-12-22T10:{minute:02}:00Z",
                    }
                    for minute, head in stamps
                    if head == sha
                ]
            ]
        if "/compare/master..." in path and "?per_page=" in path:
            messages = self.heads[path.split("...")[1].split("?")[0]]
            total = len(messages) + self.unlisted
            return {"total": total, "messages": list(messages)}
        return None

    def _log(self) -> JsonValue:
        if isinstance(self.activity, Exception):
            raise self.activity
        if self.activity is not None:
            return [self.activity]
        log: list[JsonValue] = [
            {"activity_type": "push" if i else "branch_creation", "after": sha}
            for i, sha in enumerate(self.heads)
        ]
        return [log[::-1]]
