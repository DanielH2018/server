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
from docs.catalog_lib.catalog_facts import NO_PODS, k8s_route, pod_placement
from lib.k8s_objects import K8sObject
from docs.catalog_lib.catalog_model import ServiceRow
from docs.catalog_lib.catalog_render import render_html, render_markdown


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


def test_k8s_route_uses_hostname_default_name_when_ingressroute_exists(tmp_path):
    paths = make_repo(tmp_path)
    write_builder(paths["k8s_roles"] / "jellyfin")
    row = next(
        r
        for r in service_catalog.build_rows(**catalog_args(paths))
        if r.name == "jellyfin"
    )
    assert "jellyfin.local.<domain>" in row.route
    entry = {"name": "jellyfin", "hostname": "jellyfin"}
    direct = k8s_route(entry, paths["k8s_roles"])
    assert direct == row.route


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


def test_markdown_route_cells_are_linkable_but_the_row_value_is_not(tmp_path):
    """render_html escapes the route, so markup must not live in the stored value."""
    paths = make_repo(tmp_path)
    write_builder(paths["k8s_roles"] / "jellyfin")
    rows = service_catalog.build_rows(**catalog_args(paths))
    assert all("<span" not in r.route for r in rows)
    assert 'class="fqdn" data-host="jellyfin.local"' in render_markdown(rows)


def test_a_routed_service_without_a_page_gets_no_link(tmp_path):
    """A link to a ClientIP-confined monitoring door opens a 404 in the reader's browser."""
    paths = make_repo(tmp_path)
    write_builder(
        paths["k8s_roles"] / "jellyfin", '[edge.monitoring_route(ctx, "/api/")]'
    )
    rows = service_catalog.build_rows(**catalog_args(paths))
    row = next(r for r in rows if r.name == "jellyfin")
    assert row.route == "no browser page (LAN only)"
    assert 'class="fqdn"' not in render_markdown(rows)


def test_k8s_route_is_no_route_when_role_has_no_ingressroute(tmp_path):
    paths = make_repo(tmp_path)
    # authelia has no hostname in this fixture (e.g. an infra-only role).
    row = next(
        r
        for r in service_catalog.build_rows(**catalog_args(paths))
        if r.name == "authelia"
    )
    assert row.route == "no route (infra role)"


def _jellyfin_row(tmp_path):
    paths = make_repo(tmp_path)
    write(
        paths["k8s_roles"] / "jellyfin" / "defaults" / "main.yml",
        "k8s_autodeploy: true\n",
    )
    return next(
        r
        for r in service_catalog.build_rows(**catalog_args(paths))
        if r.name == "jellyfin"
    )


def test_autodeploy_of_a_k8s_entry_names_flux(tmp_path):
    """The cell names Flux and the `land.sh` gate, with no `owner` key on the entry (H1.9)."""
    row = _jellyfin_row(tmp_path)
    assert row.autodeploy.startswith("n/a: applied by Flux, through `promote`")
    assert "`land.sh`" in row.autodeploy


# ── Node placement ─────────────────────────────────────────────────────────────────────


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


def test_a_daemonset_runs_on_every_node():
    assert _placement({}, kind="DaemonSet") == "every node"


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
    assert by_name["authelia"].node == "every node"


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


def test_render_html_is_self_contained_and_lists_every_service(tmp_path):
    paths = make_repo(tmp_path)
    rows = service_catalog.build_rows(**catalog_args(paths))
    out = render_html(rows)
    assert "<!doctype html>" in out
    assert "<style>" in out
    assert "http" not in out.split("<style>")[0]  # no external asset before the CSS
    for row in rows:
        assert row.name in out


def test_main_writes_output_file(tmp_path):
    paths = make_repo(tmp_path)
    out_file = tmp_path / "catalog.html"
    exit_code = service_catalog.main(
        [
            "--out",
            str(out_file),
            "--services",
            str(paths["services"]),
            "--k8s-roles",
            str(paths["k8s_roles"]),
            "--k3s-defaults",
            str(paths["k3s_defaults"]),
        ]
    )
    assert exit_code == 0
    assert out_file.is_file()
    assert "Homelab Service Catalog" in out_file.read_text()


# ── Markdown renderer (docs/reference/services.md) ─────────────────────────────────────

_ROW = ServiceRow


def test_markdown_has_one_row_per_service():
    rows = [
        _ROW("sonarr", "pinned daniel-box", "sonarr", "authelia", "weekly", "yes"),
        _ROW("wg-easy", "free", "LAN-direct", "none", "none", "no"),
    ]
    out = render_markdown(rows)
    # Count ROWS, not substrings: a route equal to its name puts the same text in two cells.
    lines = out.splitlines()
    assert sum(1 for ln in lines if ln.startswith("| sonarr |")) == 1
    assert sum(1 for ln in lines if ln.startswith("| wg-easy |")) == 1


def test_markdown_and_html_state_each_services_node():
    rows = [_ROW("sonarr", "pinned daniel-box", "sonarr", "authelia", "weekly", "yes")]
    assert "| Service | Node |" in render_markdown(rows)
    assert "| sonarr | pinned daniel-box |" in render_markdown(rows)
    assert '<td>sonarr</td><td class="muted">pinned daniel-box</td>' in render_html(
        rows
    )


def test_markdown_opens_with_the_provenance_banner():
    out = render_markdown([])
    assert out.startswith("---\n")
    assert "generated_from: scripts/docs/service_catalog.py" in out
    assert "do not edit" in out.lower()


def test_markdown_escapes_pipes_in_values():
    """A literal | in a cell splits the row into extra columns silently.

    No current value contains one, but route and backup_tier are derived from
    template text and nothing stops one appearing.
    """
    rows = [_ROW("odd", "pinned daniel-box", "a|b", "authelia", "none", "no")]
    out = render_markdown(rows)
    row_line = next(ln for ln in out.splitlines() if ln.startswith("| odd |"))
    assert row_line.count("|") == 8, f"pipe count wrong, row split: {row_line}"


def test_markdown_counts_unknown_fields():
    """The HTML renderer surfaces an unknown count; Markdown must too.

    An underivable fact silently rendered as a blank cell is the failure the
    'unknown' convention exists to prevent.
    """
    rows = [_ROW("x", "pinned daniel-box", "unknown", "authelia", "none", "no")]
    out = render_markdown(rows)
    assert "unknown" in out.lower()


def test_markdown_is_stable_across_calls():
    """Unstable ordering would make the docs-refresh cron commit on every run."""
    rows = [
        _ROW("b", "pinned daniel-box", "b", "authelia", "none", "no"),
        _ROW("a", "free", "LAN-direct", "none", "none", "no"),
    ]
    first = render_markdown(rows)
    second = render_markdown(list(reversed(rows)))
    assert first == second, "row or host ordering depends on input order"


def test_markdown_ends_with_exactly_one_newline():
    """A file ending "\\n\\n" is rewritten by the end-of-file-fixer prek hook.

    The docs-refresh cron commits generated pages with hooks running, so a page a
    hook keeps rewriting fails that commit on every run until someone fixes the
    generator. Canonical output at the source is what stops that.
    """
    out = render_markdown(
        [_ROW("a", "pinned daniel-box", "a", "authelia", "none", "no")]
    )
    assert out.endswith("\n")
    assert not out.endswith("\n\n")


def test_stability_check_survives_a_minute_boundary(monkeypatch, request):
    """The stability test must not depend on both renders landing in one minute.

    generated_banner stamps the clock to the minute, so two renders that straddle a
    minute boundary differ in the banner alone. A clock that advances a minute per
    read forces that straddle on every run; the ordering check must still pass.
    """
    import datetime
    import inspect

    real_datetime = datetime.datetime
    ticks = iter(range(10_000))

    class _AdvancingClock(real_datetime):
        @classmethod
        def now(cls, tz=None):
            base = real_datetime(2026, 10, 10, 0, 6, 59, tzinfo=tz)
            return base + datetime.timedelta(minutes=next(ticks))

    # The stdlib clock, not a first-party seam: render_markdown exposes no `when`.
    monkeypatch.setattr(datetime, "datetime", _AdvancingClock)
    # Resolve whatever fixtures the fix gives the stability test, so it runs either way.
    fixtures = {
        name: request.getfixturevalue(name)
        for name in inspect.signature(test_markdown_is_stable_across_calls).parameters
    }
    try:
        test_markdown_is_stable_across_calls(**fixtures)
    except AssertionError as exc:
        raise AssertionError(
            "test_markdown_is_stable_across_calls compares the banner timestamp; "
            f"strip the banner or inject a fixed `when` before comparing ({exc})"
        ) from exc
