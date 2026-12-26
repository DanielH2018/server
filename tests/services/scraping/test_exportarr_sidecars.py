"""Guards the exportarr sidecars across the three *arr roles.

The sidecar is one shared builder shape (`scripts/renderer/builders/servarr.py:exportarr`)
called from each Deployment, which is what keeps them from drifting. What a shared shape cannot pin is
everything AROUND the invocation — the Service port, the Secret, the scrape job — and every one
of those is per-role and silently omissible: leave one out and that *arr alone goes unmonitored
while the other two prove the pattern works.
"""

from _helpers import REPO
from _k8s_render import pod_spec, rendered_docs
from _prometheus_jobs import scrape_jobs
from lib import yaml_fast
from lib.json_types import as_object

ARRS = ("sonarr", "radarr", "prowlarr", "lidarr")
METRICS_PORT = 9707


def _sidecars() -> dict[str, dict]:
    """Each role's exportarr container."""
    found = {
        role: container
        for role, _tpl, doc in rendered_docs()
        if doc["kind"] == "Deployment"
        for container in pod_spec(doc).get("containers", [])
        if container["name"] == "exportarr"
    }
    assert set(found) == set(ARRS)
    return found


def test_the_api_key_is_a_reference_to_a_secret_the_role_renders():
    """An inline value would show in `kubectl describe pod`."""
    secrets = {
        (role, doc["metadata"]["name"])
        for role, _tpl, doc in rendered_docs()
        if doc["kind"] == "Secret"
    }
    for role, container in _sidecars().items():
        [apikey] = [e for e in container["env"] if e["name"] == "APIKEY"]
        assert "value" not in apikey, role
        assert (role, apikey["valueFrom"]["secretKeyRef"]["name"]) in secrets


def test_the_sidecar_cpu_limit_covers_a_scrape_burst():
    """The cap is sized against the CFS quota per period, not the average rate.

    The sidecar does its work in one burst per scrape, so a limit that looks like 500x the
    24h mean can still throttle every scrape: at 100m sonarr's sidecar hit the quota in
    ~48% of periods. 500m is the smallest shared value whose 50ms-per-period quota covers
    sonarr's measured 25-86ms burst; the comment beside the limit in `servarr.exportarr` carries the measurement.
    """
    for role, container in _sidecars().items():
        assert container["resources"]["limits"]["cpu"] == "500m", (
            f"{role}'s exportarr cpu limit moved -- re-measure the CFS throttle ratio "
            "before changing it; a mean-based justification is how 100m shipped"
        )


def port_keep_rule(jobs: list[dict]) -> dict | None:
    """The `exportarr` job's relabel entry that keeps targets by container port number.

    None when the job is absent, or keeps on anything other than that label — which is the
    `app`-label mistake this guard exists to refuse.
    """
    for job in jobs:
        if job.get("job_name") != "exportarr":
            continue
        for rule in job.get("relabel_configs") or []:
            if rule.get("action") != "keep":
                continue
            if rule.get("source_labels") == [
                "__meta_kubernetes_pod_container_port_number"
            ]:
                return rule
    return None


def test_prometheus_scrapes_the_sidecars_by_port_not_by_app_label():
    """Selecting on `app` would also match the *arr's own container port.

    The sidecar shares its *arr's pod, so both containers carry `app: sonarr`. A label-only
    keep rule therefore scrapes sonarr's web UI as if it were a metrics endpoint — which does
    not error, it just yields a target that returns HTML and a job that is permanently down.
    """
    rule = port_keep_rule(list(scrape_jobs().values()))
    assert rule is not None, (
        "the exportarr job must keep targets on "
        "__meta_kubernetes_pod_container_port_number — an `app` label alone matches the "
        "*arr's own web port too"
    )
    assert rule["regex"] == str(METRICS_PORT), (
        f"the keep rule matches port {rule['regex']!r}, not the sidecar's {METRICS_PORT}"
    )


def test_a_job_that_keeps_on_the_app_label_is_flagged():
    """The reject half: the shape whose targets return HTML, run against a synthetic job list.

    The tree is supposed to be clean, so the accept case above passes identically whether the
    rule works or matches nothing at all.
    """
    assert (
        port_keep_rule(
            [
                {
                    "job_name": "exportarr",
                    "relabel_configs": [
                        {
                            "source_labels": ["__meta_kubernetes_pod_label_app"],
                            "action": "keep",
                            "regex": "sonarr|radarr|prowlarr",
                        },
                        # Present, but as a rename rather than a filter.
                        {
                            "source_labels": [
                                "__meta_kubernetes_pod_container_port_number"
                            ],
                            "target_label": "port",
                        },
                    ],
                }
            ]
        )
        is None
    )


def test_every_arr_pages_on_its_own_health_errors():
    """No app posts its health anywhere, so each app needs the rule that pages it. The rule is per app because exportarr's targets carry
    no `service`, so a new sidecar without its rule would fail silently. The job is asserted
    here because the rule-shape check numbers job values, so it passes a mistyped one."""
    rules = REPO / "k8s/roles/observability/files/rules/arr-apps.yaml"
    parsed: dict = as_object(yaml_fast.safe_load(rules.read_text()), "arr-apps.yaml")
    [group] = parsed["groups"]
    paged = {
        rule["labels"]["service"]: rule["expr"]
        for rule in group["rules"]
        if rule.get("alert") == "ArrHealthFailing"
    }
    assert set(paged) == set(ARRS)
    for app, expr in paged.items():
        assert f"{app}_system_health_issues{{" in expr, (app, expr)
        assert 'type="error"' in expr, (app, expr)
        assert 'source="NotificationStatusCheck"' in expr, (app, expr)
        assert 'job="exportarr"' in expr, (app, expr)
