"""The `fleet` arms: /homelab-review's per-domain reviewers against one primed general agent.

`fleet` arms, in this order:
  baseline  each reviewer's own agent file, with the review priming appended
  single    one general reviewer in each reviewer's place, with the same priming appended

The priming is what /homelab-review step 2 reads before it dispatches: the standing-decisions
memory, the newest two dated ledgers, the skill's accepted-designs.md and the backlog's
settled findings. Both arms get it word for word, so the role is the only difference.

The single arm keeps only each file's `name:`, which the engine resolves the case's agent by.
Its description is one general description and its model is GENERAL_MODEL for every case:
with each reviewer's own description the role would leak into the general arm, and with each
reviewer's own model the two arms would cost the same by construction. Its body is a short
general brief plus the skill's step-4 output contract, which every reviewer follows too, so a
case that grades the output's shape grades both arms alike.
"""

import re
from pathlib import Path

from agent_files import split_sections, with_doc

SKILL = Path(".claude/skills/homelab-review/SKILL.md")
ACCEPTED = Path(".claude/skills/homelab-review/accepted-designs.md")
BACKLOG = Path("docs/reference/backlog.md")
SCOPE = "1. Resolve scope"
CONTRACT = "4. Output format each agent must return"
SETTLED = "Settled findings — do not re-flag"
STANDING = "review-standing-decisions.md"
PRIMING_LABEL = "the /homelab-review priming"
SINGLE = "single"

# The tier the skill pins on its judgement-heavy reviewers; one agent covering them needs it.
GENERAL_MODEL = "opus"
GENERAL_EFFORT = "medium"
GENERAL_DESCRIPTION = "Read-only reviewer of the whole homelab, every domain."
GENERAL_BRIEF = """\
You review this k3s homelab for gaps, improvements and additions in any area: security and
hardening, networking and the reverse proxy, backups and observability, CI/CD and GitOps,
container workloads, and docs that disagree with the config. You are read-only.

Before you report a finding, check it against the priming below. A finding that matches a
settled decision, an accepted design or a refutation there is not a finding, unless what you
were given contradicts the evidence that settled it; then say which entry and why."""

_AGENT_ROW = re.compile(r"^\|[^|]+\|\s*`([a-z0-9-]+)`\s*\|\s*$", re.M)


def fleet_agents(skill_md: str) -> list[str]:
    """The reviewer agents the skill's step-1 table maps its areas to, in table order."""
    names = _AGENT_ROW.findall(dict(split_sections(skill_md)[1])[SCOPE])
    if not names:
        raise ValueError(f"no agent rows under '## {SCOPE}'")
    return names


def priming(store: Path, repo: Path) -> str:
    """The text /homelab-review step 2 primes its reviewers with, one part per source.

    Args:
      store: the memory store holding the standing list and the dated ledgers.
      repo: the checkout holding accepted-designs.md and the backlog.

    Raises:
      FileNotFoundError: the store holds no standing list, which stops the skill too.
    """
    standing = store / STANDING
    if not standing.is_file():
        raise FileNotFoundError(
            f"{standing} is missing; /homelab-review stops without it"
        )
    # Name order is date order, and a same-day `b` ledger sorts after its first run.
    ledgers = sorted(
        p
        for p in store.glob("review-*-state.md")
        if not p.name.endswith("-ha-state.md")
    )[-2:]
    settled = dict(split_sections((repo / BACKLOG).read_text())[1])[SETTLED]
    parts = [
        (standing.name, standing.read_text()),
        *((p.name, p.read_text()) for p in ledgers),
        (str(ACCEPTED), (repo / ACCEPTED).read_text()),
        (f"{BACKLOG}, {SETTLED}", settled),
    ]
    return "\n\n".join(
        f"Contents of {label}:\n\n{text.strip()}" for label, text in parts
    )


def general_agent(name: str, skill_md: str) -> str:
    """The general reviewer's agent file, under the reviewer name `name` it stands in for."""
    contract = dict(split_sections(skill_md)[1])[CONTRACT]
    return (
        f"---\nname: {name}\ndescription: {GENERAL_DESCRIPTION}\n"
        f"model: {GENERAL_MODEL}\neffort: {GENERAL_EFFORT}\n---\n\n{GENERAL_BRIEF}\n\n{contract.strip()}\n"
    )


def memory_store(checkout: Path) -> Path:
    """The Claude Code memory store of the checkout at `checkout`, which holds the ledgers."""
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(checkout))
    return Path.home() / ".claude" / "projects" / slug / "memory"


def fleet_arms(
    originals: dict[str, str], store: Path, repo: Path
) -> tuple[dict[str, str], dict[str, str]]:
    """The fleet arm's and the single arm's agent files, keyed by reviewer name.

    Args:
      originals: each reviewer's agent file text, keyed by its name.
      store: the memory store `priming` reads.
      repo: the checkout holding the skill, accepted-designs.md and the backlog.

    Raises:
      FileNotFoundError: the store holds no standing list.
    """
    primer = priming(store, repo)
    skill_md = (repo / SKILL).read_text()
    fleet = {n: with_doc(md, PRIMING_LABEL, primer) for n, md in originals.items()}
    single = {
        n: with_doc(general_agent(n, skill_md), PRIMING_LABEL, primer)
        for n in originals
    }
    return fleet, single
