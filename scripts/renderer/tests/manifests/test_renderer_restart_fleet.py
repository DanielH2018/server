"""`checksum/restart` on the two roles that roll several workloads: observability and pihole.

The module renders both through `homelab_render.cluster`, and pihole a second time with an
edit to its ConfigMap. It holds grafana, Prometheus and the cluster log store still across an
edit to a ConfigMap each reloads in place. ADR-0020 records the decision.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_restart_fleet.py
"""

from pathlib import Path

import pytest

from lib import secret_store
from lib.exit_codes import RENDER_OK
from renderer.renderer_lib.documents import parse_documents
from renderer import homelab_render
from lib.tag_kinds import DEFERRED
from renderer.renderer_lib.placeholders import PlaceholderRender, render_placeholders
from renderer.renderer_lib.pod_names import pod_template
from renderer.renderer_lib.restart import RESTART_ANNOTATION, restart_values

# observability's workloads that read a ConfigMap or Secret. kube-state-metrics reads
# neither, so D3's rule gives it no value.
OBSERVABILITY_STAMPED = frozenset(
    {"alertmanager", "grafana", "loki", "otel-collector", "prometheus", "tempo"}
)


def _edit(text: str, old: str, new: str) -> str:
    assert old in text, f"the fixture edit no longer matches: {old!r}"
    return text.replace(old, new, 1)


def _edited(tags: list[str], keys: list[str]) -> PlaceholderRender:
    """The placeholder render of pihole with one ConfigMap edit."""
    render = render_placeholders(tags, keys)
    (pihole,) = render.tags
    pihole.files["configmap.yaml"] = _edit(
        pihole.files["configmap.yaml"], "\ndata:\n", '\ndata:\n  99-edit.conf: ""\n'
    )
    return render


@pytest.fixture(scope="module")
def renders(tmp_path_factory) -> dict[str, Path]:
    """`base` is both roles as committed, and `edited` is pihole alone after `_edited`."""
    root = tmp_path_factory.mktemp("restart-fleet")
    base, edited = root / "base", root / "edited"
    tags = ["observability", "pihole"]
    assert homelab_render.cluster(base, tags, None) == RENDER_OK
    assert homelab_render.cluster(edited, ["pihole"], None, render=_edited) == RENDER_OK
    return {"base": base, "edited": edited}


def _values(out: Path, tag: str) -> dict[str, str | None]:
    """Each rolled workload in `tag`'s directories, by name, and its `checksum/restart`."""
    found = {}
    for directory in (tag, DEFERRED.name(tag)):
        for path in sorted((out / "cluster" / directory).glob("*.yaml")):
            for obj, _ in parse_documents([path.read_text()]):
                template = pod_template(obj)
                if template is not None:
                    annotations = (template.get("metadata") or {}).get(
                        "annotations"
                    ) or {}
                    found[obj.name] = annotations.get(RESTART_ANNOTATION)
    return found


def test_every_observability_workload_that_reads_config_is_stamped(renders):
    stamped = {n for n, v in _values(renders["base"], "observability").items() if v}
    assert stamped == OBSERVABILITY_STAMPED


def test_a_pihole_config_map_edit_moves_both_instances(renders):
    """Instance 2's annotation renders in `pihole-deferred`, which D4 orders after `pihole`."""
    deferred = renders["base"] / "cluster" / DEFERRED.name("pihole")
    assert RESTART_ANNOTATION in (deferred / "deployment-2.yaml").read_text()
    before = _values(renders["base"], "pihole")
    after = _values(renders["edited"], "pihole")
    assert set(before) == {"pihole", "pihole-2"}
    assert all(before.values())
    assert all(before[name] != after[name] for name in before)


def _observability_values(edit: bool) -> dict[str, str]:
    """observability's restart values.

    `edit` adds a key to one dashboard ConfigMap, to `prometheus-rules` and to
    `prometheus-config`.
    """
    keys = secret_store.names()
    (tag,) = render_placeholders(["observability"], keys).tags
    if edit:
        for name in (
            "grafana-dashboards.yaml",
            "prometheus-rules.yaml",
            "prometheus.yaml",
        ):
            tag.files[name] = _edit(
                tag.files[name], "\ndata:\n", '\ndata:\n  edit.json: "{}"\n'
            )
    source = {key: "d" * 64 for key in keys}
    return restart_values("observability", tag.directories(), keys, source)


def test_a_board_rule_or_scrape_config_edit_moves_no_restart_value():
    """Grafana and Prometheus re-read these ConfigMaps in place."""
    # fact: k8s/roles/observability/CLAUDE.md#One config change, one restart
    before = _observability_values(edit=False)
    after = _observability_values(edit=True)
    assert set(before) == OBSERVABILITY_STAMPED
    assert after == before


def _loki_homelab_values(edited_file: str | None) -> dict[str, str]:
    """loki-homelab's restart values, with one key added to `edited_file`'s ConfigMap."""
    keys = secret_store.names()
    (tag,) = render_placeholders(["loki-homelab"], keys).tags
    if edited_file:
        tag.files[edited_file] = _edit(
            tag.files[edited_file], "\ndata:\n", '\ndata:\n  edit.yaml: "{}"\n'
        )
    source = {key: "d" * 64 for key in keys}
    return restart_values("loki-homelab", tag.directories(), keys, source)


def test_a_log_rule_edit_moves_no_restart_value():
    """The ruler re-reads its rule directory, which only a whole-directory mount refreshes."""
    # fact: k8s/roles/loki-homelab/CLAUDE.md#A new rule file joins `loki_homelab_rule_groups` in the same commit, and a rules edit restarts nothing
    assert _loki_homelab_values("rules-configmap.yaml") == _loki_homelab_values(None)

    (tag,) = render_placeholders(["loki-homelab"], secret_store.names()).tags
    mounts = [
        mount
        for obj, _ in parse_documents([tag.files["deployment.yaml"]])
        for container in obj.spec["template"]["spec"]["containers"]
        for mount in container["volumeMounts"]
        if mount["mountPath"].startswith("/etc/loki-rules")
    ]
    assert mounts and not any("subPath" in mount for mount in mounts)


def test_a_loki_config_edit_moves_its_restart_value():
    before = _loki_homelab_values(None)
    after = _loki_homelab_values("configmap.yaml")
    assert before["loki-homelab"] != after["loki-homelab"]
