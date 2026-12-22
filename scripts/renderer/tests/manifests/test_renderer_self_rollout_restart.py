"""`checksum/restart` on the two roles that roll several workloads: observability and pihole.

The module renders both through `homelab_render.cluster`, once as committed and once with an
Alertmanager Secret edit and a pihole ConfigMap edit, against a fixture `.source` that records
every secret key. It holds grafana and Prometheus still across an edit to a ConfigMap each
reloads in place. ADR-0020 records the decision.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_self_rollout_restart.py
"""

from pathlib import Path

import pytest

from lib.exit_codes import RENDER_OK
from renderer.renderer_lib.documents import parse_documents
from renderer import homelab_render
from lib.tag_kinds import DEFERRED
from renderer.renderer_lib.placeholders import PlaceholderRender, render_placeholders
from renderer.renderer_lib.restart import (
    RESTART_ANNOTATION,
    pod_template,
    restart_values,
)

TAGS = ["observability", "pihole"]
# observability's workloads that read a ConfigMap or Secret. kube-state-metrics reads
# neither, so D3's rule gives it no value.
OBSERVABILITY_STAMPED = frozenset(
    {"alertmanager", "grafana", "loki", "otel-collector", "prometheus", "tempo"}
)


def _workloads(out: Path, tag: str) -> dict[str, dict]:
    """Each Deployment, DaemonSet or StatefulSet in `tag`'s directories, by name."""
    found = {}
    for directory in (tag, DEFERRED.name(tag)):
        for path in sorted((out / "cluster" / directory).glob("*.yaml")):
            for obj, _ in parse_documents([path.read_text()]):
                template = pod_template(obj)
                if template is not None:
                    found[obj.name] = template
    return found


def _annotation(template: dict) -> str | None:
    return ((template.get("metadata") or {}).get("annotations") or {}).get(
        RESTART_ANNOTATION
    )


def _edit(text: str, old: str, new: str) -> str:
    assert old in text, f"the fixture edit no longer matches: {old!r}"
    return text.replace(old, new, 1)


def _edited(tags: list[str], keys: list[str]) -> PlaceholderRender:
    """The placeholder render with one Alertmanager Secret edit and one pihole ConfigMap edit."""
    render = render_placeholders(tags, keys)
    for tag in render.tags:
        if tag.tag == "observability":
            tag.files["alertmanager-secret.yaml"] = _edit(
                tag.files["alertmanager-secret.yaml"],
                "resolve_timeout: 5m",
                "resolve_timeout: 6m",
            )
        if tag.tag == "pihole":
            tag.files["configmap.yaml"] = _edit(
                tag.files["configmap.yaml"],
                "\ndata:\n",
                '\ndata:\n  99-edit.conf: ""\n',
            )
    return render


@pytest.fixture(scope="module")
def renders(tmp_path_factory) -> dict[str, Path]:
    """Both roles rendered: `base` as committed, then `edited`."""
    root = tmp_path_factory.mktemp("restart-fleet")
    source = root / "cluster-vars.source"
    source.write_text(
        "".join(f"{key} {'d' * 64}\n" for key in homelab_render.secret_keys())
    )
    cluster_file = root / "cluster-vars.sops.env"
    cluster_file.write_text("k=ENC[AES256_GCM,data:eA==,iv:aQ==,tag:dA==,type:str]\n")
    outs = {}
    for name, render in (("base", render_placeholders), ("edited", _edited)):
        out = root / name
        code = homelab_render.cluster(
            out,
            TAGS,
            None,
            render=render,
            cluster_file=cluster_file,
            source_file=source,
        )
        assert code == RENDER_OK
        outs[name] = out
    return outs


def _values(out: Path, tag: str) -> dict[str, str | None]:
    return {name: _annotation(t) for name, t in _workloads(out, tag).items()}


def test_every_observability_workload_that_reads_config_is_stamped(renders):
    stamped = {n for n, v in _values(renders["base"], "observability").items() if v}
    assert stamped == OBSERVABILITY_STAMPED


def test_an_alertmanager_secret_edit_moves_alertmanager_alone(renders):
    before = _values(renders["base"], "observability")
    after = _values(renders["edited"], "observability")
    assert {name for name in before if before[name] != after[name]} == {"alertmanager"}


def test_a_pihole_config_map_edit_moves_both_instances(renders):
    """Instance 2's annotation renders in `pihole-deferred`, which D4 orders after `pihole`."""
    deferred = renders["base"] / "cluster" / DEFERRED.name("pihole")
    assert RESTART_ANNOTATION in (deferred / "deployment-2.yaml").read_text()
    before = _values(renders["base"], "pihole")
    after = _values(renders["edited"], "pihole")
    assert set(before) == {"pihole", "pihole-2"}
    assert all(before.values())
    assert all(before[name] != after[name] for name in before)


DASHBOARDS = "grafana-dashboards.yaml"


def _observability_values(edit: bool) -> tuple[dict[str, str], dict[str, str]]:
    """observability's restart values, and its rendered directory.

    `edit` adds a board to one dashboard ConfigMap and a rule file to `prometheus-rules`.
    """
    keys = homelab_render.secret_keys()
    (tag,) = render_placeholders(["observability"], keys).tags
    if edit:
        for name in (DASHBOARDS, "prometheus-rules.yaml"):
            tag.files[name] = _edit(
                tag.files[name], "\ndata:\n", '\ndata:\n  edit.json: "{}"\n'
            )
    values = restart_values(
        "observability",
        tag.directories(),
        keys,
        {key: "d" * 64 for key in keys},
    )
    return values, tag.files


def test_a_board_or_rule_edit_after_the_flip_moves_no_restart_value():
    """Grafana and Prometheus re-read these ConfigMaps in place."""
    # fact: k8s/roles/observability/CLAUDE.md#One config change, one restart
    before, base = _observability_values(edit=False)
    after, edited = _observability_values(edit=True)
    assert DASHBOARDS in base
    assert edited[DASHBOARDS] != base[DASHBOARDS]
    assert edited["prometheus-rules.yaml"] != base["prometheus-rules.yaml"]
    assert set(before) == OBSERVABILITY_STAMPED
    assert after == before
