"""Filters deriving per-tier sets from the `tier` field on containers_list entries.

A service's tier is declared once, on its `containers_list` entry, and every set that ranks
services is derived from it. Three consumers read it:

- `tier_entries`: `longhorn_groups.longhorn_r2_claims` takes the volumes backed up daily to
  R2 from the `backup_claims` of the `home-critical` entries it returns.
- `tier_priority_class`: a tiered role's builder passes `tier_priority_class(ctx["services"],
  '<role>')` to `pod_shell(...)` instead of a literal PriorityClass.
- `in_service_tier`: observability's `blackbox-ingress` and `blackbox-extra` probe jobs give a
  home-critical service's target `page_tier: critical`, so its page reaches email as well as
  Discord and the email tier follows the tier field. An ingress probe behind SSO never
  reaches its service, so it stays `warning` in every tier.

`longhorn_groups.resolved_tier_lists` and the docs generators read the same functions the
renderer runs. `environment.strict_env` registers `in_service_tier`, so its `ValueError` reaches the
operator as a `FilterError` prefixed with the filter's name.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from lib.container_entry import SERVICE_TIERS

# `home-critical` is what the house and SSO stop working without, and the set the daily R2 backup
# tier derives from.
HOME_CRITICAL = "home-critical"
TIER_GROUPS = {HOME_CRITICAL: ("home-edge", "home-automation")}


def _known() -> str:
    return ", ".join([*SERVICE_TIERS, *TIER_GROUPS])


def tier_entries[E: Mapping[str, Any]](
    containers_list: Sequence[E] | None, tier: str
) -> list[E]:
    """The entries of `containers_list` whose `tier` is in `tier`, in list order.

    `containers_list` is `parse_containers_list`'s result, so every entry's tier is known.
    `tier` is one of `SERVICE_TIERS` or a group name from `TIER_GROUPS`.

    Raises ValueError when `tier` is unknown.
    """
    if tier in TIER_GROUPS:
        wanted = TIER_GROUPS[tier]
    elif tier in SERVICE_TIERS:
        wanted = (tier,)
    else:
        raise ValueError(f"unknown service tier {tier!r}; known: {_known()}")
    return [entry for entry in containers_list or [] if entry.get("tier") in wanted]


def in_service_tier(
    containers_list: Sequence[Mapping[str, Any]] | None, name: str, tier: str
) -> bool:
    """Whether the `containers_list` entry `name` is in `tier`.

    `tier` is one of `SERVICE_TIERS` or a group name from `TIER_GROUPS`.

    Raises ValueError when no entry is named `name`: a renamed or removed entry must fail the
    render rather than read as untiered, which would quietly drop its tile off the email tier.
    """
    if not any(entry["name"] == name for entry in containers_list or []):
        raise ValueError(f"no containers_list entry named {name!r}")
    return any(entry["name"] == name for entry in tier_entries(containers_list, tier))


def tier_priority_class(
    containers_list: Sequence[Mapping[str, Any]] | None, name: str
) -> str:
    """The PriorityClass the `containers_list` entry `name` runs at, from its `tier`.

    Raises ValueError when no entry is named `name`, or when it declares no tier: a template
    that asks has no literal to fall back on, and a pod with no class sits at priority 0.
    """
    for entry in containers_list or []:
        if entry["name"] == name:
            declared = entry.get("tier")
            if declared is None:
                raise ValueError(
                    f"containers_list entry {name!r} declares no tier, so it has no "
                    "derived priority class; add `tier:` or pass pod_shell a literal"
                )
            return SERVICE_TIERS[declared]
    raise ValueError(f"no containers_list entry named {name!r}")
