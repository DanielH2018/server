"""The five per-tag Kustomization kinds a deploy tag may render beside `<tag>` (C3, D4.2, D5.1a1).

Each kind is one `TagKind`: its directory under `cluster/` and its Kustomization are both named
`<tag><suffix>`, and its fields say how the bundle orders, deletes and times it. `TAG_KINDS`
is the order each kind's document follows `<tag>`'s in `flux/<tag>.yaml`, which the publish
census expects exactly. `split_kind` is the inverse of `TagKind.name`.

`renderer_lib/ordering.py` holds the edge rules, which differ per kind; `edge` only says which
side of `<tag>` a kind sits on. This module imports the stdlib alone, because
`diagnostics/probe_lib/flux.py` reads it under cc-wait with no PyYAML
(`lib/stdlib_only.py`), and the soak Job imports a copy staged beside `flux_soak.py`.
"""

from dataclasses import dataclass
from enum import Enum
from pathlib import Path


class Edge(Enum):
    """Which side of `<tag>` a kind's Kustomization applies on."""

    # `<tag>` depends on it, and it copies `<tag>`'s own edges.
    BEFORE_TAG = "before"
    # It depends on `<tag>`.
    AFTER_TAG = "after"


class Timeout(Enum):
    """Where a kind's Kustomization takes its `timeout` from."""

    # The role's own, as `<tag>` takes it (`RoleDefaults.timeout`).
    ROLE = "role"
    # `flux_prepull_timeout` (`RoleDefaults.prepull_timeout`).
    PREPULL = "prepull"
    # Its Jobs' longest `activeDeadlineSeconds` plus a margin (`ordering.verify_timeout`).
    JOB_DEADLINES = "job-deadlines"
    # The timeout the whole bundle renders with.
    BUNDLE = "bundle"


@dataclass(frozen=True)
class TagKind:
    """One per-tag Kustomization kind.

    Attributes:
        suffix: What `<tag>` takes to name the kind's directory and Kustomization. A deploy
            tag never ends in one (`bundle.reserved_tags`).
        edge: Which side of `<tag>` it applies on.
        deleted_with_role: Whether its Kustomization takes Flux's default deletion policy, so
            its objects go when the role is removed. Every other kind keeps `Orphan`
            (C3 *Deletion policy*).
        template_dir: The role's `templates/<dir>/` its Jobs render from, which Ansible never
            renders; None for a kind the renderer builds itself.
        timeout: Where its `timeout` comes from.
    """

    suffix: str
    edge: Edge
    deleted_with_role: bool
    template_dir: str | None
    timeout: Timeout

    def name(self, tag: str) -> str:
        """The kind's directory and Kustomization name for `tag`."""
        return tag + self.suffix

    def templates(self, role_templates: Path) -> Path:
        """The directory under a role's `templates/` that the kind's Jobs render from.

        Raises:
            ValueError: The kind renders from no `templates/` directory.
        """
        if self.template_dir is None:
            raise ValueError(f"{self.suffix} renders from no templates/ directory")
        return role_templates / self.template_dir


DEFERRED = TagKind("-deferred", Edge.AFTER_TAG, False, None, Timeout.ROLE)
SNAPSHOT = TagKind("-snapshot", Edge.BEFORE_TAG, True, None, Timeout.BUNDLE)
PREPULL = TagKind("-prepull", Edge.BEFORE_TAG, True, None, Timeout.PREPULL)
PRECHECK = TagKind(
    "-precheck", Edge.BEFORE_TAG, False, "precheck", Timeout.JOB_DEADLINES
)
VERIFY = TagKind("-verify", Edge.AFTER_TAG, False, "verify", Timeout.JOB_DEADLINES)
TAG_KINDS = (DEFERRED, SNAPSHOT, PREPULL, PRECHECK, VERIFY)


def split_kind(name: str) -> tuple[str, TagKind | None]:
    """The tag a Kustomization or directory name belongs to, and its kind.

    The kind is None for the tag's own name. A deploy tag never ends in a suffix, so the
    split is unambiguous.
    """
    for kind in TAG_KINDS:
        if name.endswith(kind.suffix):
            return name.removesuffix(kind.suffix), kind
    return name, None
