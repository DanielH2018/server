"""netpol-baseline's probe target table: the rows themselves must be well formed.

The verify Job and its `gate` initContainer both read `netpol_baseline_probe_active`, so a row is
gated and dialled from one list. The Job's rendering of that list, and the lever that picks each
plane's rows, are pinned by
`k8s/roles/netpol-baseline/tests/test_netpol_baseline_verify.py`.
"""

from lib import yaml_fast
from lib.json_types import as_object
from _helpers import K8S_ROLES

ROLE = K8S_ROLES / "netpol-baseline"
DEFAULTS: dict = as_object(
    yaml_fast.safe_load((ROLE / "defaults" / "main.yml").read_text()),
    "netpol-baseline defaults/main.yml",
)
TARGETS = DEFAULTS["netpol_baseline_probe_targets"]


def test_every_plane_names_a_namespace() -> None:
    """The gate reads a row's EndpointSlice in `netpol_baseline_probe_namespaces[plane]`, so a
    plane missing from the map fails the Job at the gate rather than in a render."""
    planes = {r["plane"] for r in TARGETS}
    assert planes == {"homelab", "observability", "flux-system"}
    assert planes <= set(DEFAULTS["netpol_baseline_probe_namespaces"])
