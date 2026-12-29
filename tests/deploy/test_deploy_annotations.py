"""Holds the deploy-annotation chain together end to end.

The chain has three links in two languages, and every break in it is SILENT — Grafana renders
an annotation query that matches nothing exactly as it renders one with no deploys to show:

    the soak Job (flux_soak.py)   --stdout-->  its pod log, the cluster's annotation (D5.3b3)
    alloy                         --ships-->   loki-homelab
    dashboards                    --query-->   that Loki, by datasource uid

So the things worth pinning are the joins, not the parts. A test that only checked "the soak
prints a line" would pass while the query looked for a different string.

This is the same failure class as a Loki selector that once shipped selecting on an `app` label
the shipper does not emit and reported "no ip_ban events" through a window containing a real ban.
"""

import re

import pytest

from _helpers import REPO, load_defaults
from _k8s_render import rendered_texts
from lib import yaml_fast
from lib.estate import shared_vars
from lib.json_types import as_object
from renderer.job_files.deploy_event import deploy_event
from renderer.renderer_lib import soak
from renderer.template_filters import grafana_dashboards

_REPO = REPO
_ROLE = _REPO / "k8s/roles/observability"
_GRAFANA = "grafana.yaml"
_SOAK = _REPO / "scripts/renderer/job_files/flux_soak.py"


def _text_field(expr: str) -> str:
    """The one parsed field the injected annotation for `expr` shows as its text."""
    text = grafana_dashboards.build_annotation("x", expr)["textFormat"]
    field = re.fullmatch(r"\{\{(\w+)\}\}", text)
    assert field, f"textFormat should render a single parsed field: {text}"
    return field.group(1)


def test_the_query_matches_what_the_soak_job_prints():
    """The join that nothing else can check: the line filter, the parsed field, the container.

    The emitter and the annotation query are edited independently. If the line filter in the
    expr stops matching the text the soak prints, every board keeps rendering and silently
    shows no deploys.
    """
    expr = load_defaults(_ROLE)["observability_deploy_annotation_expr"]

    literals = re.findall(r'\|=\s*"([^"]+)"', expr)
    assert literals, f"the expr must carry a line filter to match on: {expr}"

    line = deploy_event("sonarr", "abcd1234")
    for literal in literals:
        assert literal in line, (
            f"deploy_event never writes {literal!r}, which the annotation query filters "
            f"on — the query would match nothing and the boards would show no deploys"
        )
    assert "deploy_event(" in _SOAK.read_text(), (
        "the soak no longer builds its line with deploy_event"
    )
    # `textFormat` reads a label, and only `logfmt` produces one.
    assert "logfmt" in expr
    assert f" {_text_field(expr)}=sonarr " in line, "the annotation text would be blank"
    assert f'container="{soak.SOAK}"' in expr and 'namespace="flux-system"' in expr


def test_the_datasource_uid_matches_the_provisioned_one():
    """A wrong uid renders the annotation against nothing, with no error.

    Same silent shape as the stale-uid class validate/grafana_dashboard_uids.py guards for panels —
    but an injected annotation never appears in the source JSON, so that validator cannot see it.
    """
    uid = shared_vars()["k8s_loki_homelab_uid"]

    grafana = next(
        text
        for role, name, text in rendered_texts()
        if (role, name) == ("observability", _GRAFANA)
    )
    # The datasources are a string value of a ConfigMap.
    datasource_docs: list[dict] = [
        as_object(doc, _GRAFANA) for doc in yaml_fast.safe_load_all(grafana) if doc
    ]
    block = "\n".join(
        str(value) for doc in datasource_docs for value in doc.get("data", {}).values()
    ).split("- name: loki-homelab", 1)
    assert len(block) == 2, (
        "grafana.yaml no longer provisions a `loki-homelab` datasource"
    )

    provisioned = re.search(r"uid:\s*(\S+)", block[1])
    assert provisioned, "the loki-homelab datasource declares no uid"
    assert provisioned.group(1) == uid, (
        f"k8s_loki_homelab_uid ({uid}) and the provisioned datasource "
        f"({provisioned.group(1)}) have drifted"
    )


def test_a_board_that_commits_its_own_copy_fails_the_render():
    """A committed copy would keep its old query behind the one the render adds."""
    board = '{"annotations": {"list": [{"name": "Deploys"}]}, "title": "Logs"}'
    with pytest.raises(ValueError, match="delete the committed one"):
        grafana_dashboards.grafana_deploy_annotated(board, "uid", "expr")
