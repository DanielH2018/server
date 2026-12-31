"""D5.1a2's prune exemption: every claim and Namespace a flux-owned tag renders carries the label.

The live test renders two real roles, and reads every directory they write.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_prune_label.py
"""

import pytest

from lib import yaml_fast
from lib.exit_codes import RENDER_OK
from lib.json_types import as_object
from renderer import homelab_render
from renderer.builders import role
from renderer.renderer_lib.prune_label import (
    EXEMPT_KINDS,
    PRUNE_DISABLED,
    PRUNE_LABEL,
)

CLAIM = {"kind": "PersistentVolumeClaim", "metadata": {"name": "data"}}
SERVICE = {"kind": "Service", "metadata": {"name": "web"}}
# observability renders the only Namespace and five claims; sonarr one claim through a
# prune-armed role's re-serialised labels.
EXPECTED_EXEMPT = frozenset(
    {("Namespace", "observability"), ("PersistentVolumeClaim", "sonarr-config")}
)


def _labels(text: str) -> list[dict]:
    docs: list[dict] = [
        as_object(d, "manifest") for d in yaml_fast.safe_load_all(text) if d
    ]
    return [(d.get("metadata") or {}).get("labels") or {} for d in docs]


@pytest.mark.parametrize("role_name", [None, "sonarr"])
def test_a_claim_gains_the_label_beside_the_role_label(role_name):
    text = role.texts({"f.yaml": [CLAIM, SERVICE]}, role_name)["f.yaml"]
    role_label = {} if role_name is None else {"homelab/role": role_name}
    assert _labels(text) == [{PRUNE_LABEL: PRUNE_DISABLED, **role_label}, role_label]


def test_a_document_labelled_with_another_value_is_flagged():
    claim = {**CLAIM, "metadata": {"name": "data", "labels": {PRUNE_LABEL: "enabled"}}}
    with pytest.raises(ValueError, match="other than disabled"):
        role.texts({"f.yaml": [claim]}, None)


def test_every_claim_and_namespace_of_a_live_flux_owned_render_carries_the_label(
    tmp_path,
):
    tags = ["observability", "sonarr"]
    out = tmp_path / "out"
    code = homelab_render.cluster(out, tags)
    assert code == RENDER_OK
    exempt = {}
    for path in sorted((out / "cluster").glob("*/*.yaml")):
        for doc in yaml_fast.safe_load_all(path.read_text()):
            if isinstance(doc, dict) and doc.get("kind") in EXEMPT_KINDS:
                meta = as_object(doc["metadata"], "metadata")
                labels = as_object(meta.get("labels") or {}, "labels")
                exempt[(doc["kind"], meta["name"])] = labels.get(PRUNE_LABEL)
    assert EXPECTED_EXEMPT <= exempt.keys()
    assert {k: v for k, v in exempt.items() if v != PRUNE_DISABLED} == {}
