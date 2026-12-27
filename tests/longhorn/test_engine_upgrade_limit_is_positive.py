#!/usr/bin/env python3
"""The rendered `concurrent-automatic-engine-upgrade-per-node-limit` Setting must be above 0.

Every volume's engine must follow the manager after a Longhorn
upgrade. At `0` Longhorn never upgrades an engine on its own, so each hop leaves the previous
engine image referenced and the lag compounds across the ladder
(`docs/recovery/upgrades/longhorn-upgrade.md`, step 4). Upstream ships `0`; this repo sets `3` through
`k3s_longhorn_concurrent_engine_upgrade`, so a defaults edit back to `0` is the regression.

Run: uv run pytest tests/longhorn/test_engine_upgrade_limit_is_positive.py
"""

from _k8s_render import rendered_docs

SETTING = "concurrent-automatic-engine-upgrade-per-node-limit"
NAMED = ("longhorn", SETTING)


def _limit_offences(docs: list[tuple[str, dict]]) -> list[str]:
    """Every reason the engine-upgrade limit in `docs` is missing or not above 0."""
    members = {
        (role, doc["metadata"]["name"]): doc
        for role, doc in docs
        if doc.get("kind") == "Setting"
    }
    doc = members.get(NAMED)
    if doc is None:
        return [f"the {NAMED[0]} render holds no Setting {SETTING!r}"]
    try:
        limit = int(doc["value"])
    except TypeError, ValueError:
        return [f"{SETTING} renders {doc['value']!r}, which is not an integer"]
    if limit <= 0:
        return [
            f"{SETTING} renders {limit}, so engines never follow the manager "
            "and the old engine image keeps its references after an upgrade"
        ]
    return []


def test_the_real_render_is_clean() -> None:
    docs = [(role, doc) for role, _tpl, doc in rendered_docs()]
    assert _limit_offences(docs) == []


def test_a_zero_limit_is_flagged() -> None:
    # fact: k8s/roles/longhorn/CLAUDE.md#Editing: a bump is the upgrade, a Setting edit is live, and a removed object stays until the operator deletes it
    zero = {"kind": "Setting", "metadata": {"name": SETTING}, "value": "0"}
    assert _limit_offences([("longhorn", zero)]) != []
