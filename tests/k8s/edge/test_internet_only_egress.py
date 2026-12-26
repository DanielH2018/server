"""The pods fenced to the internet reach it and DNS, and no private address.

`edge.internet_only_egress` renders the policy. The rendered set is read, not the function's
return, so a role that stops staging its file fails here.
"""

import ipaddress

import pytest
from _k8s_render import host_context, rendered_docs

# app -> the in-namespace apps it dials, by pod port
FENCED = {
    "jellyfin": {},
    "karakeep": {"karakeep-chrome": 9222, "karakeep-meilisearch": 7700},
    "karakeep-chrome": {},
    "littlelink": {},
    "livesync": {},
    "n8n-runners": {"n8n": 5679},
    "navidrome": {},
}


@pytest.fixture(scope="module")
def policies():
    found = {}
    for _role, _name, doc in rendered_docs():
        if doc.get("kind") != "NetworkPolicy":
            continue
        app = (doc["spec"]["podSelector"].get("matchLabels") or {}).get("app")
        if app in FENCED and "Egress" in doc["spec"]["policyTypes"]:
            assert app not in found, f"two outbound policies select {app}"
            found[app] = doc["spec"]["egress"]
    assert found.keys() == FENCED.keys()
    return found


def _admits(rules, address):
    ip = ipaddress.ip_address(address)
    blocks = [p["ipBlock"] for r in rules for p in r["to"] if "ipBlock" in p]
    return any(
        ip in ipaddress.ip_network(b["cidr"])
        and not any(ip in ipaddress.ip_network(e) for e in b["except"])
        for b in blocks
    )


@pytest.mark.parametrize("app", FENCED)
def test_a_public_address_is_admitted_and_a_private_one_is_not(policies, app):
    ctx = host_context()
    assert _admits(policies[app], "1.1.1.1")
    for cidr in (ctx["lan_subnet"], ctx["k3s_pod_cidr"], ctx["k3s_service_cidr"]):
        inside = ipaddress.ip_network(cidr)[5]
        assert not _admits(policies[app], str(inside)), cidr
    assert not _admits(policies[app], "169.254.169.254")


@pytest.mark.parametrize(("app", "dials"), FENCED.items())
def test_the_named_pods_are_dns_and_the_apps_it_dials(policies, app, dials):
    named = {
        (peer["podSelector"]["matchLabels"].get("app", "dns"), port["port"])
        for rule in policies[app]
        for peer in rule["to"]
        if "podSelector" in peer
        for port in rule["ports"]
    }
    assert named == {("dns", 53), *dials.items()}
