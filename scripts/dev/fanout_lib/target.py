"""Which repo a batch works: its register, its primary checkout and the branch it merges to.

A `Target` also names the `account` the batch runs as, because this repo's checkout and a batch's
branch both depend on it.

`fanout.py place launch --repo` picks one. Every repo it accepts is a key of
`REGISTER_CHECKOUTS`, the table `findings.py --repo` also judges claims against, so a repo the
dispatcher can launch in is exactly a repo whose claims `reap` can judge. There is no second
list to keep in step.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from dev.fanout_lib.account import OWN, Account

SERVER = "DanielH2018/server"
# None is this repo's own primary checkout. A repo missing here can be read and written, but
# `claim`, `claims`, `reap` and `next` refuse it: judged against this repo's worktrees every claim
# on it would read stale and `reap` would release them.
REGISTER_CHECKOUTS: dict[str, str | None] = {
    SERVER: None,
    "DanielH2018/dotfiles": str(Path.home() / ".local/share/chezmoi"),
}
# The interpreter a unit runs repo Python with; `fanout_lib.session_banner.HEALTH_CMD` pins the same one.
HEADLESS_PYTHON = "3.15.3"

# Where in its worktree another repo's batch holds a snapshot of this repo.
SNAPSHOT_DIR = ".fanout/server"


@dataclass(frozen=True)
class Target:
    """One repo a batch can be launched in.

    Attributes:
        repo: the GitHub `OWNER/NAME`, which every `gh` call about the batch names.
        checkout: the primary checkout's absolute path. It is the same path on every host
            for one user, and the batch's worktree goes under its `.claude/worktrees/`. The
            server repo's checkout differs between the operator and the agent user.
        base: the remote default branch the worktree starts from and merges into, such as
            `origin/master`.
        account: the user the batch runs as, whose checkout `checkout` is.
    """

    repo: str
    checkout: str
    base: str
    account: Account = OWN

    @property
    def is_server(self) -> bool:
        """Whether this is the homelab repo, the only one `land.sh` and `promote` serve."""
        return self.repo == SERVER

    @property
    def base_branch(self) -> str:
        """`base` without its remote, the name `git fetch origin <branch>` takes."""
        return self.base.split("/", 1)[1]

    @property
    def unit_prefix(self) -> str:
        """The prefix of every transient unit a batch in this repo runs under.

        A batch id is only issue numbers, and issue numbers collide across repos, so a
        dotfiles batch `763` and a server batch `763` would otherwise both be `fanout-763`
        and the second `systemd-run` would fail with "unit already exists".
        """
        return "fanout" if self.is_server else f"fanout-{self.repo.split('/', 1)[1]}"


def server_target(account: Account = OWN) -> Target:
    """This repo, for a batch that runs as `account`."""
    return Target(SERVER, account.checkout, "origin/master", account)


SERVER_TARGET = server_target()


def branch_name(batch: str, account: Account = OWN) -> str:
    """The branch a batch's worktree is created on, claimed under and pushed from.

    The agent user's GitHub account may push only `worktree-<prefix>+**` (the "agent branch
    fence" ruleset), the branch EnterWorktree gives a `<prefix>/<slug>` worktree. A batch of
    an `account` with a prefix takes that shape, and any other is `worktree-fanout-<batch>`.
    `lib.worktree_owner` reads the same prefix to decide whose clone a claimed branch lives in.
    """
    prefix = account.prefix
    return f"worktree-{prefix}+fanout-{batch}" if prefix else f"worktree-fanout-{batch}"


def worktree_path(batch: str, target: Target = SERVER_TARGET) -> str:
    """The worktree `launch` makes for `batch`."""
    return f"{target.checkout}/.claude/worktrees/fanout-{batch}"


def snapshot_root(batch: str, target: Target) -> str:
    """Where another repo's batch holds its snapshot of this repo."""
    return f"{worktree_path(batch, target)}/{SNAPSHOT_DIR}"


def registered_repos() -> list[str]:
    """Every repo `--repo` accepts: the registers `findings.py` can judge claims for."""
    return sorted(REGISTER_CHECKOUTS)


def resolve(
    repo: str,
    default_ref: Callable[[str], str | None] | None = None,
    account: Account = OWN,
) -> Target:
    """The target for a batch in `repo` that runs as `account`.

    Args:
        repo: a key of `REGISTER_CHECKOUTS`.
        default_ref: reads a checkout's remote default branch; a seam, defaulting to the
            `claude_worktree` reader `findings.py` uses for the same question.
        account: the user the batch runs as. Only this repo has a checkout per user.

    Raises:
        ValueError: `repo` is not a register `findings.py` knows, or its checkout has no
            default branch to read. Without a merge target, `clean` could never show a
            batch landed. Or `account` is not the running user and `repo` is not this one.
    """
    if repo == SERVER:
        return server_target(account)
    if account != OWN:
        raise ValueError(f"{account.user} has no checkout of {repo}")
    if repo not in REGISTER_CHECKOUTS:
        raise ValueError(f"{repo} is not a register findings.py can judge claims for")
    checkout = REGISTER_CHECKOUTS[repo]
    if checkout is None:
        raise ValueError(f"{repo} has no checkout in REGISTER_CHECKOUTS")
    if default_ref is None:
        from lib.worktrees import default_ref
    base = default_ref(checkout)
    if not base:
        raise ValueError(f"{checkout} has no remote default branch to merge into")
    return Target(repo, checkout, base)


def for_launch(
    repo: str,
    host: str | None,
    local_host: str,
    default_ref: Callable[[str], str | None] | None = None,
) -> tuple[Target, str | None]:
    """The target `launch --repo` names, and the host its batches are pinned to.

    Another repo's batches are pinned to `local_host`. `findings.py` judges a claim in that
    register against this host's checkout of the repo, so a tree on any other host reads as
    gone, and `reap` would release the claim while the agent works.

    Args:
        repo: the `--repo` value.
        host: the `--host` value, or None to let placement choose.
        local_host: the host `launch` runs on.
        default_ref: as `resolve` takes it.

    Returns:
        The target, and the host to pin to: `host` unchanged for this repo.

    Raises:
        ValueError: `resolve` refused the repo, or `host` names a host other than
            `local_host` for another repo's batch.
    """
    target = resolve(repo, default_ref)
    if target.is_server:
        return target, host
    if host and host != local_host:
        raise ValueError(
            f"a {target.repo} batch runs on this host ({local_host}) only — findings.py "
            f"judges its claim against this host's checkout of {target.checkout}"
        )
    return target, local_host
