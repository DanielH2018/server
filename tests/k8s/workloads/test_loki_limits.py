"""Each Loki store refuses a delete, and loki-homelab keeps the k8s-audit stream alone for 7 days."""

import pytest

from lib.estate import shared_vars
from _k8s_render import rendered_role_docs
from lib import yaml_fast
from lib.json_types import as_object

JOB = shared_vars()["loki_streams"]["k8s_audit"]["job"]


def _limits(role: str) -> dict:
    for _role, _tpl, doc in rendered_role_docs(role):
        if doc.get("kind") == "ConfigMap" and "loki.yaml" in doc["data"]:
            loki: dict = as_object(
                yaml_fast.safe_load(doc["data"]["loki.yaml"]), "loki.yaml"
            )
            return loki["limits_config"]
    raise AssertionError(f"{role} renders no ConfigMap carrying loki.yaml")


def test_the_audit_stream_keeps_seven_days() -> None:
    assert _limits("loki-homelab")["retention_stream"] == [
        {"selector": f'{{job="{JOB}"}}', "priority": 1, "period": "168h"}
    ]


@pytest.mark.parametrize("role", ["loki-homelab", "observability"])
def test_a_store_refuses_a_delete(role: str) -> None:
    assert _limits(role)["deletion_mode"] == "disabled"
