"""Tests for `probe.py stray-claims`, the live claims that no role renders."""

import pytest

from diagnostics.probe_lib import stray_claims as sc
from lib import observability
from lib.json_types import JsonObject

_RENDERED = {"homelab/authelia-config", "observability/grafana-data"}


def test_live_claims_that_match_the_render_is_clean():
    text, code = sc.stray_claims(_RENDERED, _RENDERED)
    assert code == 0
    assert (
        text
        == "2 live claims: 2 rendered, 0 created at run time, 0 that no role renders"
    )


def test_a_retired_roles_claim_is_flagged_by_name():
    live = _RENDERED | {"homelab/tdarr-server", "homelab/tdarr-configs"}
    text, code = sc.stray_claims(live, _RENDERED)
    assert code == 1
    assert "2 that no role renders" in text
    assert "  homelab/tdarr-configs\n  homelab/tdarr-server\n" in text
    assert "authelia-config" not in text


def test_a_restore_drill_claim_is_counted_not_flagged():
    live = _RENDERED | {"homelab/restore-drill-authelia-config"}
    text, code = sc.stray_claims(live, _RENDERED)
    assert code == 0
    assert "1 created at run time, 0 that no role renders" in text


def test_the_runtime_prefix_matches_the_name_not_the_namespace():
    live = _RENDERED | {"restore-drill-ns/leftover"}
    _text, code = sc.stray_claims(live, _RENDERED)
    assert code == 1


@pytest.mark.parametrize(
    "answer", [None, {"items": []}], ids=["kubectl-failed", "empty-list"]
)
def test_a_failed_or_empty_live_read_is_unreadable(answer):
    with pytest.raises(observability.Unreadable):
        sc.live_claims(answer)


def test_the_live_read_spells_claims_as_namespace_and_name():
    doc: JsonObject = {
        "items": [
            {
                "kind": "PersistentVolumeClaim",
                "metadata": {"name": "a", "namespace": "x"},
            }
        ]
    }
    assert sc.live_claims(doc) == frozenset({"x/a"})


def test_the_render_declares_the_claims_of_roles_on_master():
    rendered = sc.rendered_claims(["authelia", "observability"])
    assert {"homelab/authelia-config", "observability/prometheus-data"} <= rendered
