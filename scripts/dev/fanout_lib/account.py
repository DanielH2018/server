"""Which Unix user a batch runs as, and what that user's clone, home and GitHub login are.

`fanout.py place launch` runs as one user and starts a batch either as itself (`OWN`) or as the
`claude` agent user (`AGENT`), over ssh. A batch's own unit runs this code too, and there `OWN`
is whichever of the two the unit runs as, read from the environment the unit was given.

`AGENT`'s values repeat the claude-code host component's, because the launcher runs where that
component's variables are not rendered.
`hosts/tests/claude_code/test_agent_user.py` holds the two equal.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from lib.repo_paths import PRIMARY_CHECKOUT
from lib.worktree_owner import WORKTREE_PREFIX_ENV, branch_prefix, own_prefix

# The agent user cannot read /home/ubuntu; its login profile points RUN_HOOK_PROJECT_DIR at its own
# clone, which .claude/hooks/run-hook.sh reads too. Unset, the checkout is the one this module lives
# under.
PROJECT_DIR_ENV = "RUN_HOOK_PROJECT_DIR"
# The agent user's login profile exports these, and neither a `systemd-run --user` unit nor an ssh
# command reads a profile. LAND_HANDOFF_UNIT stays out: `review_land` runs land.sh under `bash -l`.
PROFILE_ENV = (WORKTREE_PREFIX_ENV, PROJECT_DIR_ENV, "RUN_HOOK_UV")


@dataclass(frozen=True)
class Account:
    """One Unix user a batch can run as.

    Attributes:
        user: the name ssh logs in as, or "" for the user this process runs as.
        home: the user's home directory.
        checkout: the user's primary checkout of this repo.
        prefix: what its worktree branches carry before `+` (`lib.worktree_owner`), or "" for
            the operator's.
        author: the GitHub login its PRs carry.
        environment: the exports of its login profile that a unit has to be given.
    """

    user: str
    home: str
    checkout: str
    prefix: str
    author: str
    environment: tuple[tuple[str, str], ...] = ()

    def login(self, host: str) -> str:
        """The ssh destination that runs a command as this user on `host`."""
        return f"{self.user}@{host}" if self.user else host


OPERATOR_AUTHOR = "DanielH2018"
_AGENT_HOME = "/var/lib/claude"
_AGENT_CHECKOUT = f"{_AGENT_HOME}/server"
AGENT = Account(
    user="claude",
    home=_AGENT_HOME,
    checkout=_AGENT_CHECKOUT,
    prefix="claude",
    author="claudemachineacct1",
    environment=(
        (WORKTREE_PREFIX_ENV, "claude"),
        (PROJECT_DIR_ENV, _AGENT_CHECKOUT),
        ("RUN_HOOK_UV", f"{_AGENT_HOME}/.local/bin/uv"),
    ),
)


def server_checkout(env: Mapping[str, str] = os.environ) -> str:
    """This repo's primary checkout for the running user: its own clone, or the operator's."""
    return env.get(PROJECT_DIR_ENV) or str(PRIMARY_CHECKOUT)


def running_account(env: Mapping[str, str] = os.environ) -> Account:
    """The user this process runs as, as `env` describes it."""
    prefix = own_prefix(env)
    return Account(
        user="",
        home=str(Path.home()),
        checkout=server_checkout(env),
        prefix=prefix,
        author=AGENT.author if prefix == AGENT.prefix else OPERATOR_AUTHOR,
        environment=tuple((name, env[name]) for name in PROFILE_ENV if env.get(name)),
    )


OWN = running_account()
# The hosts whose ordinary batches the operator's launcher starts as `AGENT`. Taking a host out
# sends its batches back to the operator's account.
AGENT_HOSTS = ("daniel-box", "daniel-server")


def account_of(user: str) -> Account:
    """The account a manifest entry's `user` names.

    Raises:
        ValueError: `user` is neither "" nor `AGENT.user`.
    """
    for account in (OWN, AGENT):
        if account.user == user:
            return account
    raise ValueError(f"no fan-out account is called {user!r}")


def account_of_branch(branch: str) -> Account | None:
    """The account that pushes `branch`, by its prefix; None for a user that is neither."""
    prefix = branch_prefix(branch)
    return next((a for a in (OWN, AGENT) if a.prefix == prefix), None)
