"""The filter deriving Authelia's two_factor access_control rule from containers_list.

Every gated entry (`lib.container_entry.gated`) declares its own `auth_tier` beside its hostname.
The Authelia config template renders one rule that names every `two_factor` entry, ahead of the
`*.local.<domain>` one_factor wildcard. A `one_factor` entry gets no rule, because that wildcard
is its tier. An entry that attaches the middleware but declares no tier fails the render, here,
in `validate/render_lib/k8s.py` and in a real deploy alike, so no service takes the wildcard by
omission.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from lib.container_entry import gated


class AccessRuleError(ValueError):
    """A `containers_list` entry whose Authelia declaration no access rule can carry."""


# The values `auth_tier` takes. `bypass` is absent: a scoped bypass stays a hand-written rule
# ahead of the generated one.
AUTH_TIERS = ("two_factor", "one_factor")


def authelia_service_rules(
    containers_list: Sequence[Mapping[str, Any]], domain: str
) -> list[dict[str, str | list[str]]]:
    """The `two_factor` access_control rule, listing each such entry's LAN name.

    Args:
        containers_list: the host's full containers_list.
        domain: the zone the `.local.` names hang off.

    Returns:
        One rule mapping, its `domain` list sorted, or no rule when no entry takes
        `two_factor`. The output is a pure function of the sorted entries, so a reorder of
        containers_list does not churn the rendered Secret and roll Authelia.

    Raises:
        AccessRuleError: a gated entry without `auth_tier`, an `auth_tier` outside AUTH_TIERS,
            or an `auth_tier` on an entry that is not gated — that declaration would gate
            nothing.
    """
    hosts = []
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
        if tier == "two_factor":
            hosts.append(f"{entry['hostname']}.local.{domain}")

    return [{"domain": sorted(hosts), "policy": "two_factor"}] if hosts else []
