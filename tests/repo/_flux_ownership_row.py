"""The census row that every k8s role has a `containers_list` entry or is a named helper."""

from _role_census import role_dirs
from _row_table import Subject, Census
from lib.k8s_roles import SKIP_ROLES, k8s_entries

_K8S = "k8s/roles/"


class ReachSubject(Subject):
    """One directory under `k8s/roles/`, with the role names it is judged by.

    The subject carries that input, not a verdict, so a fixture exercises `_unreached`'s own
    membership test.
    """

    def __init__(self, role: str, known: set[str]):
        super().__init__(_K8S + role, text="")
        self.role = role
        self.known = known


def _reach_subjects() -> list[ReachSubject]:
    entries = k8s_entries()
    named = set(entries) | {e["role"] for e in entries.values() if e.get("role")}
    known = named | SKIP_ROLES
    return [ReachSubject(d.name, known) for d in role_dirs()]


def _unreached(subject: Subject) -> list[str]:
    if isinstance(subject, ReachSubject) and subject.role in subject.known:
        return []
    return ["no containers_list entry names it and it is no role of SKIP_ROLES"]


K8S_ROLES_ARE_REACHABLE = Census(
    name="every-k8s-role-has-an-entry-or-is-a-named-helper",
    reason=(
        "`promote` renders a role through its `containers_list` entry. A role without one "
        "renders nothing, and its landing has no tag and no note to name it, so the change "
        "reads as landed. Add the entry, or delete the role. A helper that the renderer "
        "reads for other roles is named in `lib.k8s_roles.SKIP_ROLES`."
    ),
    files=_reach_subjects,
    offence=_unreached,
    # Red: another entry exists, but nothing names `newsvc`.
    red=(ReachSubject("newsvc", {"sonarr"}),),
    green=(ReachSubject("newsvc", {"newsvc"}),),
    # 70 before H7.55 deleted the two runbook roles, longhorn-api and volume-revert.
    min_matches=69,
    must_find=frozenset({_K8S + "bento-pdf", _K8S + "image-builder"}),
)
