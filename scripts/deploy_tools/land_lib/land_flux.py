"""The process boundaries a landing crosses for a tag Flux applies.

`Tools.flux` holds one `FluxReads`, so a test replaces one of its fields as it replaces any
other boundary. `promotion.split_k8s` and the gate read which tags have a k8s entry, each one
Flux applies (`k8s_tags_at`).
`promotion.wait_on_promotion` runs
`promote_lib/wait.py:land_wait` (`run_land_wait`).
docs/deploy/landing/landing.md, *Which landings wait on promotion*, describes the wait. `pins` holds the reads
the pin gate makes before a forward-only pin bump merges (`pin_reads.py`, `pin_gate.py`): Flux
applies those pins on promotion, so their gate sits with the other Flux boundaries.

`promote_lib/wait.py` is imported from land.py's checkout, beside it, as `await_ci` is, so it is the
same release as the landing that calls it.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


from deploy_tools.land_lib.hold_reads import HoldReads
from deploy_tools.land_lib.pin_reads import PinReads
from lib.k8s_roles import k8s_tags_in

from deploy_tools import forge
from deploy_tools.promote_lib.wait import WaitResult, land_wait
from deploy_tools.promote_lib.wait_reads import live_wait_reads


def k8s_tags_at(primary: Path, ref: str) -> set[str]:
    """Every tag of a k8s `containers_list` entry at commit `ref`.

    AN EMPTY READ IS DAMAGE, NEVER EVIDENCE. The cluster always declares some k8s service, so
    `set()` means this checkout's reader does not know the layout at `ref`, as a reader from
    before `k8s/services.yml` existed answered for every commit after it. Read as
    evidence, it fails every derived tag as matching no k8s entry.

    Raises:
        subprocess.CalledProcessError: `ref` holds no k8s service list.
        ValueError: the list at `ref` names no k8s service.
    """
    tags = k8s_tags_in(primary, ref)
    if not tags:
        raise ValueError(
            f"no k8s service read at {ref[:12]}; is this checkout older than that commit?"
        )
    return tags


def run_land_wait(
    merge: str,
    services: list[str],
    primary: Path,
    cap_s: float | None,
    window_grace_s: int,
    on_root_alone: Callable[[], None],
    on_ready: Callable[[int, int], None],
) -> WaitResult:
    """`land_wait` against the live reads. Its ancestry reads run in `primary`."""
    reads = live_wait_reads(forge.connect(os.environ), primary)
    return land_wait(
        reads,
        merge,
        services,
        cap_s=cap_s,
        window_grace_s=window_grace_s,
        on_root_alone=on_root_alone,
        on_ready=on_ready,
    )


@dataclass(frozen=True)
class FluxReads:
    """The boundaries above, one field each, so a test replaces one.

    Attributes:
        land_wait: `run_land_wait`, taking the merge commit, the tags the landing names
            on its own, the primary checkout, the cap in seconds, or None for none, the
            most the reboot window may add to the cap, the call land-wait makes once
            the changed set reads `homelab` alone, and the call that takes each poll's
            Kustomizations settled of those waited on.
        pins: the pin gate's reads (`pin_reads.PinReads`).
        holds: what `land.sh --clear-deploy-hold` reads (`hold_reads.HoldReads`).
        k8s_tags_at: `k8s_tags_at`.
    """

    land_wait: Callable[
        [
            str,
            list[str],
            Path,
            float | None,
            int,
            Callable[[], None],
            Callable[[int, int], None],
        ],
        WaitResult,
    ] = run_land_wait
    pins: PinReads = field(default_factory=PinReads)
    holds: HoldReads = field(default_factory=HoldReads)
    k8s_tags_at: Callable[[Path, str], set[str]] = k8s_tags_at
