"""Pi-hole forwards the LAN reverse zone to the router, and nothing else.

`rev-server=` would also forward `.lan` to the router, taking the node names the `host-record=`
lines answer for out of Pi-hole's hands.
"""

import re

from _k8s_render import rendered_role_texts
from lib import yaml_fast
from lib.json_types import as_object


def _dnsmasq_conf() -> str:
    """The rendered dnsmasq config as it is embedded in Pi-hole's ConfigMap.

    Each ConfigMap's data values joined: dnsmasq directives are lines inside a YAML string
    value, and the rendered text may hold that value on one escaped line.
    """
    docs: list[dict] = [
        as_object(doc, tpl)
        for _role, tpl, text in rendered_role_texts("pihole")
        if tpl == "configmap.yaml"
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]
    values = [value for doc in docs for value in doc["data"].values()]
    assert values, "pihole's ConfigMap rendered nothing — the census is empty"
    return "\n".join(values)


def test_no_forward_hands_the_lan_tld_to_the_router() -> None:
    conf = _dnsmasq_conf()
    # Directives only: a comment above `server=` names `rev-server=`, so a whole-file substring
    # check would fire.
    directives = "\n".join(
        line for line in conf.splitlines() if not line.strip().startswith("#")
    )
    assert "rev-server" not in directives, (
        "pihole's dnsmasq config uses `rev-server=`, which also forwards a whole TLD to the "
        "router and is a Pi-hole-only directive its config parser may reject at startup"
    )
    forwarded_domains = re.findall(r"^\s*server=/([^/]+)/", conf, re.M)
    assert forwarded_domains, "no zone forward rendered"
    assert all(d.endswith(".in-addr.arpa") for d in forwarded_domains), (
        f"pihole forwards a non-reverse domain to an upstream: {forwarded_domains}"
    )
