"""A role `scripts/dev/new_k8s_service.py` scaffolds is gated on the Deployment it ships.

The scaffolder writes no `manifests_rollout` (#4298), so
the gate waits on the role's own name. These tests run the rollout-gate guards' resolver over the
Deployment a scaffolded role's builder writes rather than restating its regex.
"""

from pathlib import Path

from dev import new_k8s_service as scaffold
from lib import yaml_fast
from lib.json_types import as_object
from renderer.builders import role as builder
from _autodeploy_rollout import _deployment_docs, _gated_names, _primary_rollout_name


def _scaffolded_widget(tmp_path: Path) -> Path:
    args = scaffold.parse_args(
        [
            "widget",
            "--image",
            "img:1@sha256:" + "a" * 64,
            "--port",
            "8080",
            "--no-route",
        ]
    )
    scaffold.write_role(args, tmp_path)
    return tmp_path / "widget"


def _deployments(role: Path) -> list[tuple[str, str | None]]:
    """Each Deployment the role's builder writes, as `_deployment_docs` reads it."""
    ctx = {
        **as_object(
            yaml_fast.safe_load((role / "defaults" / "main.yml").read_text()),
            "defaults",
        ),
        "k8s_namespace": "homelab",
        "container_item": {"name": role.name, "port": 8080},
    }
    texts = builder.texts(builder.build(role, ctx), None)
    return _deployment_docs(texts["deployment.yaml"])


def test_a_scaffolded_role_gates_the_deployment_it_ships(tmp_path: Path) -> None:
    """The scaffolded role waits on the one Deployment it writes (#4298).

    With no `manifests_rollout`, the gate's target is the role's name, so the scaffolded
    Deployment must carry that name.
    """
    role = _scaffolded_widget(tmp_path)
    assert _primary_rollout_name(role) == "widget"
    assert _deployments(role) == [("Deployment", "widget")]
    assert _gated_names(role) == {"widget"}


def test_a_scaffolded_deployment_under_another_name_reads_as_ungated(
    tmp_path: Path,
) -> None:
    """Control: the check above goes red when the Deployment and the role name disagree."""
    role = _scaffolded_widget(tmp_path)
    source = role / "builder.py"
    named = '"metadata": {"name": "widget"'
    assert named in source.read_text()
    source.write_text(source.read_text().replace(named, named[:-1] + '-app"'))
    ((_, name),) = _deployments(role)
    assert name not in _gated_names(role)
