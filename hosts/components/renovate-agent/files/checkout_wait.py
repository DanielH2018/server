"""Wait until the primary checkout carries the landing code that master had at a refusal.

land.sh refuses to merge from a checkout whose landing code is older than master's, and a lander
unit runs land.sh from the primary checkout. `homelab-checkout-sync` brings that checkout up to
date every 10 minutes. The runner cannot read the checkout, so it reads the commit the sync
publishes in `checkout_sync.prom`. It never starts the sync.

Nothing here decides that a PR may land. The runner starts the lander again on the same head, and
the lander runs every one of its checks there. Stdlib only, like the rest of the agent.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple

from agent_toolbox import AgentTools
from branch_rebuild import Remedy, Step, gh_json, read_pull, wait_out

# What `hosts/lib/checkout_sync.py:CheckoutSync.write_prom` writes at the end of each run.
PROM = "/var/lib/node-exporter-textfile/checkout_sync.prom"
# Two sync runs, each with its 150-second limit, and master CI before the first.
WAIT_S = 1800
_HEAD = re.compile(r'^homelab_checkout_head_info\{sha="([0-9a-f]{40})"\} 1$', re.M)
_REFUSED = re.compile(r'^homelab_checkout_sync_refused\{reason="(\w+)"\} 1$', re.M)


class Checkout(NamedTuple):
    """The primary checkout as its last sync left it.

    Attributes:
        head: the commit it is on; "" when the sync published none.
        refused: the reason that sync refused to move it; "" when it refused nothing.
    """

    head: str
    refused: str


def parse_checkout(prom: str) -> Checkout:
    """The checkout that the text of `PROM` describes."""
    head, refused = _HEAD.search(prom), _REFUSED.search(prom)
    return Checkout(head[1] if head else "", refused[1] if refused else "")


@dataclass
class CheckoutWait:
    """One run's waits for the primary checkout, which share `budget_s` seconds.

    Once a wait has used the budget up, a later PR's checkout is read once and not waited for.
    """

    repo: str
    tools: AgentTools
    deadline: float
    clock: Callable[[], float]
    sleep: Callable[[float], None]
    budget_s: float = WAIT_S

    def catch_up(self, pr: int, head: str, master: str) -> Remedy:
        """Wait until the checkout carries `master` and the PR is still open at `head`."""
        began = self.clock()
        problem = wait_out(
            lambda: self._step(pr, head, master),
            self.budget_s,
            f"the run's {WAIT_S // 60} minutes of waiting for it",
            self.deadline,
            self.clock,
            self.sleep,
        )
        self.budget_s = max(0.0, self.budget_s - (self.clock() - began))
        return Remedy(not problem, problem)

    def _step(self, pr: int, head: str, master: str) -> Step:
        checkout = parse_checkout(self.tools.read_file(PROM))
        try:
            if not self._carries(checkout.head, master):
                at = checkout.head[:8] or "an unknown commit"
                why = f", where its sync refused ({checkout.refused})"
                return Step(
                    False,
                    f"the primary checkout is at {at}{why if checkout.refused else ''}, "
                    f"without master's {master[:8]},",
                )
            pull = read_pull(pr, self.repo, self.tools)
        except ValueError:
            return Step(False, "GitHub's answer is unreadable")
        if pull.state != "OPEN":
            return Step(True, f"the PR is {pull.state}")
        if pull.head != head:
            return Step(True, f"its head moved from {head[:8]} to {pull.head[:8]}")
        return Step(True, "")

    def _carries(self, at: str, master: str) -> bool:
        """Whether commit `at` is `master` or a descendant. Raises ValueError on a failed read."""
        if not at or at == master:
            return at == master
        path = f"repos/{self.repo}/compare/{master}...{at}?per_page=1"
        compared = gh_json(self.tools, "api", path)
        return isinstance(compared, dict) and compared.get("status") == "ahead"
