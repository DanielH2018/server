"""The two repositories a run covers, and how each one's PRs are named and landed.

A PR number means nothing without its repository, because the two number their PRs separately. So
the runner keys every request, landing and digest line on a `PRRef`.
"""

from dataclasses import dataclass
from typing import NamedTuple

SERVER = "server"
DOTFILES = "dotfiles"


class PRRef(NamedTuple):
    """One PR of one repository; as text, `dotfiles#1717`."""

    repo: str
    number: int

    def __str__(self) -> str:
        return f"{self.repo}#{self.number}"


@dataclass(frozen=True)
class Lander:
    """The template unit that lands one repository's PRs.

    Attributes:
        template: the unit's name before the `@`. Polkit admits exactly these names.
        verdict_dir: where the unit writes `<number>.verdict`.
        actions: the requests a session may make for a PR of this repository. The runner's token
            writes to the server repository alone, so a dotfiles PR can only be nominated.
    """

    template: str
    verdict_dir: str
    actions: tuple[str, ...]


LANDERS = {
    SERVER: Lander(
        "renovate-agent-land",
        "/var/lib/renovate-agent-land",
        ("close", "comment", "rerun", "refresh", "land"),
    ),
    DOTFILES: Lander(
        "homelab-renovate-agent-land-dotfiles",
        "/var/lib/renovate-agent-land-dotfiles",
        ("land",),
    ),
}
