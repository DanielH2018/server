"""The observability query Services must keep an explicitly pinned ClusterIP.

Host-side tools quote these addresses as compile-time constants. `otelq` and
`otel-sweep` (chezmoi, `home/dot_local/bin/`) try the node-local hostPort first
and the ClusterIP second, which is what lets them keep working when a reboot
reschedules a backend onto the other node, where every loopback probe from the
first node reads "unreachable" while telemetry is entirely healthy.

That fallback is only sound while the addresses cannot change under it. A
Service with no `clusterIP:` draws whatever the allocator hands out the next
time it is created, so dropping the pin does not fail anything here — it fails
later, on another machine, in a tool this repo does not contain. Hence a test.
"""

import pytest
from _helpers import K8S_ROLES
from _k8s_render import rendered_role_docs
from lib.estate import role_defaults, shared_vars

ROLE = K8S_ROLES / "observability"

# Service name -> the defaults variable its manifest must interpolate.
PINNED = {
    "loki": "observability_loki_cluster_ip",
    "prometheus": "observability_prometheus_cluster_ip",
    "tempo": "observability_tempo_cluster_ip",
}


@pytest.fixture(scope="module")
def declared():
    """The role's defaults under the shared vars, as a render layers them."""
    return role_defaults(ROLE) | shared_vars()


def rendered_service(name):
    """The named Service as the observability role renders it at daniel-box's inventory."""
    for _role, _tpl, doc in rendered_role_docs(ROLE.name):
        if (
            doc.get("kind") == "Service"
            and (doc.get("metadata") or {}).get("name") == name
        ):
            return doc
    raise AssertionError(
        f"the observability render produced no Service named {name}, so its pin is unchecked"
    )


@pytest.mark.parametrize(("name", "variable"), sorted(PINNED.items()))
def test_service_pins_its_cluster_ip(name, variable, declared):
    pinned = (rendered_service(name).get("spec") or {}).get("clusterIP")
    assert str(pinned) == str(declared[variable]), (
        f"the rendered {name} Service has clusterIP {pinned!r}, not {variable} "
        f"({declared[variable]}); without the pin the address is reassigned on recreate and "
        "otelq's fallback strands"
    )
