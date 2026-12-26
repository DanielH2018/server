#!/usr/bin/env python3
"""Tests for scripts/docs/service_catalog.py and the catalog_* leaves it assembles.

Fixture-driven — synthetic service list and roles under tmp_path, never the real service list
(which changes; see scripts/deploy_tools/tests/test_deploy_tags.py's REAL-inventory tests for the
pattern this deliberately does NOT follow — the catalog derives facts rather than guarding a set).
`main` takes no group-variables override, so its test reads the repo's real shared vars.
Run: uv run pytest scripts/docs/tests/test_service_catalog.py
"""

from docs import service_catalog
from _catalog_fixtures import catalog_args, make_repo, write, write_builder
from docs.catalog_lib.catalog_facts import NO_PODS, pod_placement
from lib.k8s_objects import K8sObject
from docs.catalog_lib.catalog_model import ServiceRow
from docs.catalog_lib.catalog_render import render_markdown


def test_auth_tier_gated_exempt_and_unrouted(tmp_path):
    paths = make_repo(tmp_path)
    # `mystery` has no hostname, so it has no route to gate.
    write(
        paths["services"],
        """\
        containers_list:
          - name: jellyfin
            hostname: jellyfin
            auth_exempt: apps cannot pass SSO
          - name: authelia
            auth_exempt: the portal itself
          - name: shell
            hostname: shell
            auth_tier: two_factor
          - name: mystery
        """,
    )
    for role in ("shell", "mystery"):
        write(paths["k8s_roles"] / role / "defaults" / "main.yml", "---\n")
    rows = service_catalog.build_rows(**catalog_args(paths))
    by_name = {r.name: r for r in rows}
    assert by_name["shell"].auth_tier == "Authelia two_factor"
    assert by_name["jellyfin"].auth_tier == "none (public/no-auth)"
    assert by_name["mystery"].auth_tier == "none (no route)"


def test_k8s_route_names_both_tiers_when_public_route_is_on(tmp_path):
    paths = make_repo(tmp_path)
    write_builder(paths["k8s_roles"] / "jellyfin")
    row = next(
        r
        for r in service_catalog.build_rows(**catalog_args(paths))
        if r.name == "jellyfin"
    )
    assert row.route == "jellyfin.<domain> · jellyfin.local.<domain>"


def test_k8s_route_stays_lan_only_when_the_entry_opts_out(tmp_path):
    """`public_route: false` on the entry beats the routes the builder writes."""
    paths = make_repo(tmp_path)
    write(
        paths["services"],
        """\
        containers_list:
          - name: jellyfin
            hostname: jellyfin
            auth_exempt: apps cannot pass SSO
            public_route: false
        """,
    )
    write_builder(paths["k8s_roles"] / "jellyfin")
    row = next(
        r
        for r in service_catalog.build_rows(**catalog_args(paths))
        if r.name == "jellyfin"
    )
    assert row.route == "jellyfin.local.<domain> (LAN only)"


def _placement(pod, kind="Deployment"):
    obj = K8sObject.from_item({"kind": kind, "metadata": {"name": "w"}})
    return pod_placement(obj, pod, {})


def _required(*nodes):
    term = {"key": "kubernetes.io/hostname", "operator": "In", "values": list(nodes)}
    return {"nodeSelectorTerms": [{"matchExpressions": [term]}]}


def test_a_hostname_node_selector_pins_the_pod():
    pod = {"nodeSelector": {"kubernetes.io/hostname": "daniel-box"}}
    assert _placement(pod) == "pinned daniel-box"


def test_a_required_node_affinity_pins_the_pod():
    pod = {
        "affinity": {
            "nodeAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": _required(
                    "daniel-box"
                )
            }
        }
    }
    assert _placement(pod) == "pinned daniel-box"


def test_a_preferred_node_affinity_only_prefers():
    preference = _required("daniel-server")["nodeSelectorTerms"][0]
    pod = {
        "affinity": {
            "nodeAffinity": {
                "preferredDuringSchedulingIgnoredDuringExecution": [
                    {"weight": 100, "preference": preference}
                ]
            }
        }
    }
    assert _placement(pod) == "prefers daniel-server"


def test_an_os_node_selector_leaves_the_pod_free():
    assert _placement({"nodeSelector": {"kubernetes.io/os": "linux"}}) == "free"


def test_a_selector_on_another_label_reads_unknown():
    pod = {"nodeSelector": {"gpu": "intel"}}
    assert _placement(pod) == "unknown (nodeSelector on gpu)"


def test_a_daemonset_skips_a_tainted_node_unless_it_tolerates_every_taint():
    assert _placement({}, kind="DaemonSet") == "every untainted node"
    pod = {"tolerations": [{"operator": "Exists"}]}
    assert _placement(pod, kind="DaemonSet") == "every node"


def test_build_rows_pins_a_role_by_a_local_pv_another_role_declares(tmp_path):
    """authelia's render holds the PV; jellyfin only mounts its claim."""
    paths = make_repo(tmp_path)
    pv = {
        "apiVersion": "v1",
        "kind": "PersistentVolume",
        "metadata": {"name": "media"},
        "spec": {
            "local": {"path": "/srv/media"},
            "nodeAffinity": {"required": _required("daniel-box")},
            "claimRef": {"namespace": "homelab", "name": "media"},
        },
    }
    write(
        paths["k8s_roles"] / "authelia" / "builder.py",
        f"def manifests(ctx):\n    return {{'pv.yaml': [{pv!r}]}}\n",
    )
    pod = {
        "containers": [{"name": "c", "image": "busybox"}],
        "volumes": [{"name": "m", "persistentVolumeClaim": {"claimName": "media"}}],
    }
    deployment = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "jellyfin"},
        "spec": {"template": {"spec": pod}},
    }
    cron = {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {"name": "jellyfin-check"},
        "spec": {
            "jobTemplate": {
                "spec": {
                    "template": {
                        "spec": {"containers": [{"name": "c", "image": "busybox"}]}
                    }
                }
            }
        },
    }
    write(
        paths["k8s_roles"] / "jellyfin" / "builder.py",
        f"def manifests(ctx):\n    return {{'w.yaml': [{deployment!r}, {cron!r}]}}\n",
    )
    by_name = {r.name: r for r in service_catalog.build_rows(**catalog_args(paths))}
    assert by_name["jellyfin"].node == (
        "pinned daniel-box (local PV media): jellyfin; free: jellyfin-check"
    )
    assert by_name["authelia"].node == NO_PODS


_UPSTREAM_DAEMONSET = """\
apiVersion: apps/v1
kind: DaemonSet
metadata:
  name: speaker
spec:
  template:
    spec:
      containers: [{name: c, image: busybox}]
"""


def test_a_vendored_upstream_workload_has_a_placement(tmp_path):
    paths = make_repo(tmp_path)
    write(paths["k8s_roles"] / "authelia/files/upstream/up.yaml", _UPSTREAM_DAEMONSET)
    by_name = {r.name: r for r in service_catalog.build_rows(**catalog_args(paths))}
    assert by_name["authelia"].node == "every untainted node"


def test_a_patch_that_sets_placement_reads_unknown(tmp_path):
    paths = make_repo(tmp_path)
    role = paths["k8s_roles"] / "authelia"
    write(role / "files/upstream/up.yaml", _UPSTREAM_DAEMONSET)
    write(
        role / "files/patches/speaker.yaml",
        _UPSTREAM_DAEMONSET.replace(
            "containers:", "nodeSelector: {disk: ssd}\n      containers:"
        ),
    )
    by_name = {r.name: r for r in service_catalog.build_rows(**catalog_args(paths))}
    assert (
        by_name["authelia"].node == "unknown (placement set by the patch speaker.yaml)"
    )


_ROW = ServiceRow


def test_markdown_opens_with_the_provenance_banner():
    out = render_markdown([])
    assert out.startswith("---\n")
    assert "generated_from: scripts/docs/service_catalog.py" in out
    assert "do not edit" in out.lower()


def test_markdown_ends_with_exactly_one_newline():
    """A file ending "\\n\\n" is rewritten by the end-of-file-fixer prek hook.

    The docs-refresh cron commits generated pages with hooks running, so a page a
    hook keeps rewriting fails that commit on every run until someone fixes the
    generator. Canonical output at the source is what stops that.
    """
    out = render_markdown([_ROW("a", "pinned daniel-box", "a", "authelia", "none")])
    assert out.endswith("\n")
    assert not out.endswith("\n\n")
