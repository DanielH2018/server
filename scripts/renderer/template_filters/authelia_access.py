"""The filter deriving Authelia's per-service access_control rules from containers_list.

Every gated entry (`lib.container_entry.gated`) declares its own `auth_tier` beside its hostname, and the
Authelia config template renders the per-service rules from that declaration. Until 2026-09-18
the policy lived in the template alone, joined to the inventory by a hostname string: four
services had a rule and the other 24 rode the `*.local.<domain>` one_factor wildcard by
omission. An entry that attaches the middleware but declares no tier now fails the
render — here, in `validate/render_lib/k8s.py`, and in a real deploy alike — so the fall-through
has no representation.
"""

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from lib.container_entry import gated


class AccessRuleError(ValueError):
    """A `containers_list` entry whose Authelia declaration no access rule can carry."""


# First match wins, so the stricter tier goes first. `bypass` is absent: a scoped bypass stays a
# hand-written rule ahead of the generated block.
AUTH_TIERS = ("two_factor", "one_factor")


def authelia_service_rules(
    containers_list: Sequence[Mapping[str, Any]],
    domain: str,
    one_factor_networks: Iterable[str],
) -> list[dict[str, str | list[str]]]:
    """One access_control rule per tier, listing every gated entry's LAN name.

    Args:
        containers_list: the host's full containers_list.
        domain: the zone the `.local.` names hang off.
        one_factor_networks: the source networks the `one_factor` rule is scoped to — the same
            RFC1918 list the `*.local.<domain>` wildcard carries, so a service's effective
            policy is unchanged by having its own rule.

    Returns:
        A list of rule mappings in first-match order: `two_factor` first, then `one_factor`,
        each with its `domain` list sorted. The output is a pure function of the sorted
        entries, so a reorder of containers_list does not churn the rendered Secret and roll
        Authelia. A tier with no member renders no rule.

    Raises:
        AccessRuleError: a gated entry without `auth_tier`, an `auth_tier` outside AUTH_TIERS,
            or an `auth_tier` on an entry that is not gated — that declaration would gate
            nothing.
    """
    by_tier = {tier: [] for tier in AUTH_TIERS}
    for entry in containers_list:
        name = entry["name"]
        tier = entry.get("auth_tier")
        if not gated(entry):
            if tier is not None:
                raise AccessRuleError(
                    f"containers_list entry {name!r} declares auth_tier: {tier} but is not "
                    f"gated (no hostname, or auth_exempt) — the tier gates nothing"
                )
            continue
        if tier is None:
            raise AccessRuleError(
                f"containers_list entry {name!r} is gated but has no auth_tier — declare one "
                f"of {list(AUTH_TIERS)} beside its hostname, or auth_exempt with the reason "
                f"it serves without Authelia"
            )
        if tier not in AUTH_TIERS:
            raise AccessRuleError(
                f"containers_list entry {name!r} declares auth_tier: {tier!r}; "
                f"expected one of {list(AUTH_TIERS)}"
            )
        by_tier[tier].append(f"{entry['hostname']}.local.{domain}")

    rules: list[dict[str, str | list[str]]] = []
    for tier in AUTH_TIERS:
        if not by_tier[tier]:
            continue
        rule: dict[str, str | list[str]] = {
            "domain": sorted(by_tier[tier]),
            "policy": tier,
        }
        if tier == "one_factor":
            rule["networks"] = list(one_factor_networks)
        rules.append(rule)
    return rules
