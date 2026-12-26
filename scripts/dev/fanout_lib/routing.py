"""Which account runs each batch of a launch.

An ordinary server batch runs as the `claude` agent user on a host in `Tools.agent_hosts`, and its
PR lands with no approval. A batch that needs something only the operator has runs as the operator:

- its issues cite a file under `secrets/` or run the `ui` marker, which both need the age key;
- its issues cite a path whose change waits on a person before it may land: one on the lander's
  approval list, or one under `own_surface.OWN_PATHS`.

The rule reads what the issues cite, so a batch can still change such a path unannounced. The
landing holds that PR (`docs/claude/sessions/claude-agent-user.md`, *The approval floor*).

A batch that continues an open PR runs as the account whose branch that PR is on.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field

from dev.fanout_lib.account import AGENT, OWN
from dev.fanout_lib.launch_gates import batch_paths, operator_key_homes
from dev.fanout_lib.own_surface import OWN_PATHS
from dev.fanout_lib.target import SERVER, branch_name
from dev.fanout_lib.transport import Tools
from dev.findings_lib.issue_model import Issue
from lib.cli_help import error
from lib.repo_paths import REPO

APPROVAL_PATHS = (
    REPO / "hosts/components/claude-code/templates/claude-land-approval-paths.j2"
)


@dataclass(frozen=True)
class Routing:
    """The account each batch of a launch runs as, once placement has chosen its host.

    Attributes:
        agent_hosts: the hosts that run a batch as the agent user unless `fixed` says otherwise.
        fixed: the `fanout_lib.account` user of each batch that one account has to run.
    """

    agent_hosts: Collection[str] = ()
    fixed: Mapping[str, str] = field(default_factory=dict)

    def user_of(self, batch: str, host: str) -> str:
        """The user `batch` runs as on `host`, "" for the launcher's own."""
        ordinary = AGENT.user if host in self.agent_hosts else ""
        return self.fixed.get(batch, ordinary)


def held_paths(paths: Collection[str]) -> list[str]:
    """Each of `paths` whose change waits on a person before it may land."""
    # Call-time: `fanout.py headroom` imports this module outside the venv.
    from deploy_tools.land_lib.policy import listed, read_approval_paths

    entries = [*read_approval_paths(str(APPROVAL_PATHS)), *OWN_PATHS]
    return [path for path in paths if listed(path, entries)]


def route(
    tools: Tools,
    batches: Mapping[str, Sequence[int]],
    issues: Mapping[int, Issue],
    tracked: Collection[str],
    as_operator: bool = False,
) -> Routing | None:
    """The accounts of a launch of `batches` in this repo, or None having printed a refusal.

    Args:
        tools: the process boundary; one read of the open PRs.
        batches: batch id to the issue numbers it takes.
        issues: every fetched issue by number.
        tracked: this repo's tracked files, which a cited path resolves against.
        as_operator: run every batch as the operator (`--as-operator`).
    """
    if OWN.prefix:
        return Routing()
    open_prs = tools.open_pr_files(SERVER)
    if open_prs is None:
        error(
            "could not read the open PRs, so cannot tell which account an earlier launch of "
            "a batch ran as — run launch again"
        )
        return None
    key_homes = operator_key_homes(batches, issues, tracked)
    hosts = () if as_operator else tuple(tools.agent_hosts)
    fixed: dict[str, str] = {}
    refused = False
    for batch, numbers in batches.items():
        held = held_paths(batch_paths([issues[n] for n in numbers], tracked))
        operators = as_operator or batch in key_homes or bool(held)
        own_branch, agent_branch = branch_name(batch), branch_name(batch, AGENT)
        if agent_branch in open_prs:
            if operators or not hosts or own_branch in open_prs:
                refused = True
                error(
                    f"batch {batch} has an open PR on {agent_branch}, which only a batch "
                    f"run as {AGENT.user} continues, and this launch would not run it so — "
                    "land or close that PR first"
                )
            fixed[batch] = AGENT.user
        elif operators or own_branch in open_prs:
            fixed[batch] = ""
    return None if refused else Routing(hosts, fixed)
