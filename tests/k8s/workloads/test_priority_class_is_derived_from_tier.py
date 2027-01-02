"""A tiered role's Deployments run at the PriorityClass its containers_list `tier` derives.

`SERVICE_TIERS` in `lib/container_entry.py` maps each tier to one class, and
`tier_priority_class` reads it. A role's CronJobs run at a class of their own, because a probe or
a cleanup pass does not need the service's rank.
"""

import pytest
from renderer.renderer_lib.environment import FilterError, repo_filters

from _k8s_render import k8s_entries, pod_spec, rendered_docs
from renderer.template_filters.service_tier import (
    in_service_tier,
    tier_priority_class,
)

# A tier edit that moves one of these is a priority change and should fail here first.
_CLASS_AT_DERIVATION = {
    "crowdsec": "homelab-critical",
    "traefik": "homelab-critical",
    "authelia": "homelab-critical",
    "traefik-crds": "homelab-critical",
    "pihole": "homelab-critical",
    "zot": "homelab-critical",
    "monitor-bridge": "homelab-critical",
    "nut": "homelab-critical",
    "wg-easy": "homelab-critical",
    "flux": "homelab-critical",
    "system-upgrade": "homelab-critical",
    "mosquitto": "homelab-automation",
    "zigbee2mqtt": "homelab-automation",
    "home-assistant": "homelab-automation",
}

# Tiered, with no Deployment of their own to rank.
_NO_DEPLOYMENT = {"traefik-crds", "system-upgrade"}


def _tiered_roles() -> dict[str, dict]:
    return {n: e for n, e in k8s_entries().items() if e.get("tier")}


def test_every_tiered_role_derives_the_class_it_ran_at():
    entries = list(k8s_entries().values())
    derived = {name: tier_priority_class(entries, name) for name in _tiered_roles()}
    assert derived == _CLASS_AT_DERIVATION


def test_every_deployment_of_a_tiered_role_runs_at_the_derived_class():
    entries = list(k8s_entries().values())
    tiered = _tiered_roles()
    ranked = {
        (role, doc["metadata"]["name"]): pod_spec(doc).get("priorityClassName")
        for role, _file, doc in rendered_docs()
        if role in tiered and doc["kind"] == "Deployment"
    }
    assert {role for role, _name in ranked} == set(tiered) - _NO_DEPLOYMENT
    wrong = {
        key: (rendered, derived)
        for key, rendered in ranked.items()
        if rendered != (derived := tier_priority_class(entries, key[0]))
    }
    assert not wrong, f"(rendered class, class the tier derives): {wrong}"


def test_in_service_tier_selects_by_tier_group():
    entries = [{"name": "edge", "tier": "home-edge"}, {"name": "plain"}]
    assert in_service_tier(entries, "edge", "home-critical")
    assert not in_service_tier(entries, "plain", "home-critical")


@pytest.mark.parametrize(
    ("name", "args"),
    [
        (
            "in_service_tier",
            ([{"name": "a", "tier": "home-edge"}], "b", "home-critical"),
        ),
        (
            "in_service_tier",
            ([{"name": "a", "tier": "home-edge"}], "a", "no-such-tier"),
        ),
    ],
    ids=["in-tier-missing", "in-tier-unknown-tier"],
)
def test_a_refusal_is_a_filter_error_named_for_its_filter(name, args):
    """A render failure names the filter that refused, through the filter a template calls."""
    with pytest.raises(FilterError) as caught:
        repo_filters()[name](*args)
    assert str(caught.value).startswith(f"{name}: "), str(caught.value)


@pytest.mark.parametrize(
    ("entries", "name", "message"),
    [
        ([{"name": "a", "tier": "platform"}], "b", "no containers_list entry"),
        ([{"name": "a"}], "a", "declares no tier"),
    ],
    ids=["class-missing", "class-untiered"],
)
def test_an_entry_with_no_class_to_derive_is_refused(entries, name, message):
    with pytest.raises(ValueError, match=message):
        tier_priority_class(entries, name)
