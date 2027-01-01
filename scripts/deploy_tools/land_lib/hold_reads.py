"""The process boundaries `hold_clear.py` crosses, one `HoldReads` field each.

`Tools.flux.holds` holds one `HoldReads`, so a test replaces one field as it replaces any other
boundary. DEPLOY_HOLD's own read is `pin_reads.PinReads.hold`.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from deploy_tools import forge
from deploy_tools.flux_host import FluxHost
from deploy_tools.kustomizations import is_ready, kustomization_name
from deploy_tools.land_lib.pin_reads import Unreadable
from deploy_tools.promote_lib.prune import READ_ERRORS


def _live_digest(tag: str) -> str | None:
    try:
        return forge.connect(os.environ).registry.digest(tag)
    except READ_ERRORS as exc:
        raise Unreadable(f"{tag}: {exc}") from exc


@dataclass(frozen=True)
class Applied:
    """What Flux last applied for one Kustomization: the artifact's digest, and its `Ready`."""

    digest: str
    ready: bool


def applied(items: list[dict[str, Any]]) -> dict[str, Applied]:
    """Each Kustomization `kubectl get -o json` lists, by name."""
    return {
        kustomization_name(item): Applied(
            str(item.get("status", {}).get("lastAppliedRevision")).rpartition("@")[2],
            is_ready(item),
        )
        for item in items
    }


def _live_kustomizations() -> dict[str, Applied]:
    try:
        return applied(FluxHost().kustomizations())
    except READ_ERRORS as exc:
        raise Unreadable(f"the cluster's Kustomizations: {exc}") from exc


@dataclass(frozen=True)
class HoldReads:
    """What a landing reads before it clears a hold.

    Attributes:
        digest: the digest a tag of the manifests artifact names, or None when it is absent.
            Raises `Unreadable` when the read fails.
        kustomizations: what Flux last applied for each Kustomization, by name. Raises `Unreadable` when the
            read fails.
    """

    digest: Callable[[str], str | None] = _live_digest
    kustomizations: Callable[[], dict[str, Applied]] = _live_kustomizations
