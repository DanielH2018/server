"""The `qui` role's render: the Go memory limit it derives from the container's limit.

qui's Go runtime ignores the container limit, so without `GOMEMLIMIT` it grows past it and is
OOM-killed. Upstream's environment docs give the rule and a table of its values.

Run: uv run pytest k8s/roles/qui/tests/test_qui_render.py
"""

import pytest

from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object


def _container(overrides: dict | None = None) -> dict:
    deployment: dict = as_object(
        yaml_fast.safe_load(
            render_role_template("qui", "deployment.yaml.j2", overrides)
        ),
        "deployment.yaml.j2",
    )
    return deployment["spec"]["template"]["spec"]["containers"][0]


# Upstream's own table: container limit in MiB -> GOMEMLIMIT.
@pytest.mark.parametrize(
    ("limit_mib", "gomemlimit"),
    [(256, "192MiB"), (512, "448MiB"), (1024, "921MiB"), (2048, "1843MiB")],
)
def test_gomemlimit_follows_upstreams_table(limit_mib, gomemlimit):
    # fact: k8s/roles/qui/CLAUDE.md#Notable
    container = _container({"qui_k8s_mem_limit_mib": limit_mib})
    env = {item["name"]: item.get("value") for item in container["env"]}
    assert env["GOMEMLIMIT"] == gomemlimit
    assert container["resources"]["limits"]["memory"] == f"{limit_mib}Mi"
