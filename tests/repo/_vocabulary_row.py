"""The census row that refuses a literal copy of a closed vocabulary outside its owner.

`VOCABULARIES` is the registry: each closed vocabulary, the module and symbol that own it, and
its members as the owner defines them. A tuple, set or list literal of two or more strings, all
members of one vocabulary, is a copy; the owner itself and the code under a `tests/` directory
are out of scope. The row sits in its own module because `test_census_rows_text.py` is near
the cap for a test module.
"""

import ast
from dataclasses import dataclass

from _condition_status_row import python_sources
from _row_table import Census, Subject

from lib import host_modules
from ci_verdict import CIVerdict
from deploy_tools.land_lib.outcome import Verdict
from dev.fanout_lib.batch_state import BatchState
from dev.findings_lib.issue_model import SETTLED_LABELS
from lib.container_entry import SERVICE_TIERS
from lib.inventory_lists import K8S_NODES, host_names
from renderer.template_filters.authelia_access import AUTH_TIERS


@dataclass(frozen=True)
class Vocabulary:
    """One closed vocabulary.

    Attributes:
      owner: the `path.py:Symbol` a copy imports instead.
      members: the vocabulary's words.
      subsets: whether a literal holding only some of the words is a copy too. A host or tier
        list's subset is usually a set of its own, such as the hosts that are never a canary.
    """

    owner: str
    members: frozenset[str]
    subsets: bool

    @property
    def path(self) -> str:
        return self.owner.partition(":")[0]


VOCABULARIES = (
    Vocabulary(
        "scripts/deploy_tools/land_lib/outcome.py:Verdict", frozenset(Verdict), True
    ),
    Vocabulary("hosts/lib/ci_verdict.py:CIVerdict", frozenset(CIVerdict), True),
    Vocabulary(
        "scripts/dev/fanout_lib/batch_state.py:BatchState", frozenset(BatchState), True
    ),
    Vocabulary(
        "scripts/dev/findings_lib/issue_model.py:SETTLED_LABELS",
        frozenset(SETTLED_LABELS),
        True,
    ),
    Vocabulary(
        "scripts/renderer/template_filters/authelia_access.py:AUTH_TIERS",
        frozenset(AUTH_TIERS),
        False,
    ),
    Vocabulary(
        "scripts/lib/container_entry.py:SERVICE_TIERS", frozenset(SERVICE_TIERS), False
    ),
    Vocabulary("scripts/lib/inventory_lists.py:K8S_NODES", frozenset(K8S_NODES), False),
    Vocabulary(
        "scripts/lib/inventory_lists.py:host_names", frozenset(host_names()), False
    ),
)


def copied(words: frozenset[str], vocabulary: Vocabulary) -> bool:
    if vocabulary.subsets:
        return len(words) >= 2 and words <= vocabulary.members
    return words == vocabulary.members


def vocabulary_copies(subject: Subject) -> list[str]:
    hits = []
    for node in ast.walk(ast.parse(subject.text)):
        if not isinstance(node, (ast.Tuple, ast.Set, ast.List)):
            continue
        strings = [
            e.value
            for e in node.elts
            if isinstance(e, ast.Constant) and isinstance(e.value, str)
        ]
        if len(strings) != len(node.elts):
            continue
        words = frozenset(strings)
        hits += [
            f"line {node.lineno}: {sorted(words)} copies {v.owner}; import it, or build the "
            f"subset from its members"
            for v in VOCABULARIES
            if v.path != subject.rel and copied(words, v)
        ]
    return hits


VOCABULARY_COPIES_IMPORT_THEIR_OWNER = Census(
    name="closed-vocabularies-are-imported-not-copied",
    reason=(
        "A literal copy of a closed vocabulary drifts from its owner silently: a misspelt or "
        "retired word reads as a value that never matches, as four readers of a check run once "
        "disagreed on `neutral`. Import the owner `VOCABULARIES` names, or build a subset from "
        "its members (`frozenset({Verdict.UNHEALTHY, ...})`). A file that cannot import the "
        "checkout goes in `allow`; the row then fails once its copy stops matching the owner."
    ),
    files=python_sources,
    offence=vocabulary_copies,
    red=(
        Subject("a.py", 'GOES_ON = ("settled", "nothing-to-deploy")\n'),
        Subject("b.py", 'NODES = {"daniel-server", "daniel-box"}\n'),
        Subject("c.py", 'TIERS = ["two_factor", "one_factor"]\n'),
        Subject("d.py", 'SETTLED = frozenset({"landed", "cleaned"})\n'),
    ),
    green=(
        Subject(
            "a.py",
            "GOES_ON = frozenset({Verdict.SETTLED, Verdict.NOTHING_TO_DEPLOY})\n",
        ),
        Subject("b.py", 'NEVER_CANARY = ("daniel-pi", "daniel-box")\n'),
        Subject("c.py", 'ONE = ("settled",)\n'),
        Subject("d.py", 'MIXED = ("settled", "green")\n'),
    ),
    min_matches=700,
    must_find=frozenset(
        {
            "scripts/dev/fanout_lib/land_result.py",
            "scripts/lib/kubectl.py",
            "hosts/lib/k3s_gates.py",
        }
    ),
    allow={
        "hosts/components/renovate-agent/files/run_requests.py": (
            "GOES_ON ships alone to the renovate-agent host and cannot import the checkout"
        ),
        "hosts/lib/k3s_gates.py": (
            "NODES ships in the host package's lib/, which does not carry inventory_lists"
        ),
        "k8s/roles/airflow/files/dags/homelab_warehouse/prom_rollup.py": (
            "the DAG ships in a ConfigMap and imports nothing from the checkout"
        ),
        "scripts/dev/fanout_lib/transport.py": (
            "HOSTS is the hosts a batch can run on, a different fact that equals the node pair"
        ),
    },
)
