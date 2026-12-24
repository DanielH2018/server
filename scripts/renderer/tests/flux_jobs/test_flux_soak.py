"""The soak Job script's run-time wait and restart legs, over fixture API objects and samples.

Each case is D5's step 16 (D5.3b1) or Open question 19's run-time wait, with the red half the
plan names. `_soak_world.World` is the promotion every case starts from.

Run: uv run pytest scripts/renderer/tests/flux_jobs/test_flux_soak.py
"""

import re
import subprocess

import pytest

import flux_soak
from lib.repo_paths import REPO as _REPO
from _soak_world import (
    ARTIFACT,
    LONGEST,
    OTHER,
    T0,
    W,
    R,
    World,
    answered,
    kustomization,
    new_artifact,
    pod,
    restart,
    run,
)


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("HOSTNAME", "soak-abc-x1")
    return World()


def test_a_clean_promotion_waits_w_past_the_first_ready_and_passes(world, tmp_path):
    assert run(world, tmp_path) == (0, "")
    assert world.now == T0 + 60 + W


# The pass line and the deploy annotation, both on stdout.

ANNOTATION = f"event=deploy services=flux sha={R[:8]} result=ok source=flux"


def test_a_judged_pass_names_its_revision_each_service_and_the_window(
    world, tmp_path, capsys
):
    world.new["sonarr"] = {"footprint": "2"}
    assert run(world, tmp_path) == (0, "")
    # The first Ready is T0 + 60.
    assert capsys.readouterr().out.splitlines() == [
        f"soak: {R[:8]} judged authelia, sonarr over {60 + W}s; pass",
        ANNOTATION,
    ]


def test_nothing_to_judge_keeps_its_own_line_and_names_no_service(
    world, tmp_path, capsys
):
    world.new = world.old
    assert run(world, tmp_path) == (0, "")
    assert capsys.readouterr().out.splitlines() == [
        "soak: R changes no service; nothing to judge",
        ANNOTATION,
    ]


def test_a_failing_soak_prints_a_fail_annotation_and_no_pass_line(
    world, tmp_path, capsys
):
    """The failure reaches the dashboards too, naming the service that failed."""
    restart(world.pods["authelia"][0], T0 + 100)
    assert run(world, tmp_path)[0] == 1
    assert re.fullmatch(
        rf"event=deploy services=authelia sha={R[:8]} result=fail duration_s=\d+ "
        r"source=flux\n",
        capsys.readouterr().out,
    )


_ADR = "docs/adr/0020-flux-applies-the-cluster-from-a-promoted-artifact.md"


def test_adr_0020_records_the_result_a_failed_or_errored_soak_prints(
    world, tmp_path, capsys
):
    """ADR-0020's account of Grafana's deploy markers names the failure line the soak prints.

    The oracle is the line a failing and an erroring soak print, not text copied from the doc.
    """
    restart(world.pods["authelia"][0], T0 + 100)
    assert run(world, tmp_path)[0] == 1
    failed = capsys.readouterr().out
    errored_world = World()
    errored_world.forbidden.add(
        "/apis/apps/v1/namespaces/authelia/replicasets/authelia-1-rs"
    )
    assert run(errored_world, tmp_path)[0] == 1
    errored = capsys.readouterr().out
    lines = [
        re.fullmatch(r"event=deploy .*result=(\w+) .*source=flux\n", out)
        for out in (failed, errored)
    ]
    assert all(lines), (failed, errored)
    results = {line.group(1) for line in lines if line}
    assert len(results) == 1, results
    tracked = subprocess.run(
        ["git", "ls-files", "--", _ADR],
        cwd=_REPO,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.split()
    assert tracked == [_ADR]
    doc = (_REPO / _ADR).read_text()
    assert re.search(rf"\bresult={results.pop()}\b", doc), (
        f"{_ADR} still records a failed soak as drawing no deploy marker"
    )


# Open question 19: the run-time wait.


def test_a_kustomization_ready_at_an_older_revision_keeps_the_job_waiting(
    world, tmp_path
):
    world.kustomizations[0] = kustomization("authelia", revision=OTHER)
    # The red half: a wait that read only Ready would find nothing pending here.
    assert flux_soak.pending(world.kustomizations, ["authelia"], R) == ["authelia"]
    world.on_sleep = lambda w: w.kustomizations.__setitem__(
        0, kustomization("authelia")
    )
    assert run(world, tmp_path) == (0, "")
    assert world.sleeps[0] == flux_soak.POLL_SECONDS


def test_a_kustomization_not_ready_at_r_keeps_the_job_waiting(world, tmp_path):
    world.kustomizations[0] = kustomization("authelia", ready=False)
    world.on_sleep = lambda w: w.kustomizations.__setitem__(
        0, kustomization("authelia")
    )
    assert run(world, tmp_path) == (0, "")
    assert world.sleeps[0] == flux_soak.POLL_SECONDS


def test_every_kustomization_ready_at_r_proceeds_without_polling(world, tmp_path):
    assert run(world, tmp_path)[0] == 0
    assert flux_soak.POLL_SECONDS not in world.sleeps


def test_a_reset_that_moves_homelab_off_r_ends_the_wait_within_one_poll(
    world, tmp_path
):
    # The Kustomizations apply last-good, so none names R.
    world.kustomizations[0] = kustomization("authelia", revision=OTHER)
    world.on_sleep = lambda w: setattr(w, "homelab_revision", OTHER)
    code, message = run(world, tmp_path, wait_seconds=100_000)
    assert code == 1
    assert "master@sha1:" + R in message
    assert len(world.sleeps) == 1


def test_a_source_controller_restart_during_the_wait_is_waited_out(world, tmp_path):
    world.kustomizations[0] = kustomization("authelia", ready=False)

    def restart_source_controller(w):
        w.homelab_revision = None

        def restored(w):
            w.homelab_revision = R
            w.kustomizations[0] = kustomization("authelia")
            w.on_sleep = lambda w: None

        w.on_sleep = restored

    world.on_sleep = restart_source_controller
    assert run(world, tmp_path) == (0, "")


def test_a_restart_before_the_first_read_still_judges_the_pods_r_created(
    world, tmp_path
):
    world.homelab_updated = T0 + 200
    world.pods["flux-system"] = [pod("flux-system", "soak-abc-x1", created=T0)]
    restart(world.pods["authelia"][0], T0 + 100)
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")


def test_a_pod_r_created_before_the_soak_pod_is_judged_from_the_first_store(
    world, tmp_path
):
    world.events = [new_artifact(ARTIFACT, T0)]
    world.homelab_updated = T0 + 200
    world.pods["flux-system"] = [pod("flux-system", "soak-abc-x1", created=T0 + 100)]
    restart(world.pods["authelia"][0], T0 + 100)
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")


def test_an_artifact_still_missing_at_the_deadline_fails_naming_it(world, tmp_path):
    world.homelab_revision = None
    code, message = run(world, tmp_path, wait_seconds=60)
    assert code == 1
    assert "artifact names no origin, still failing at the deadline" in message


def test_the_deadline_fails_naming_every_kustomization_not_ready_at_r(world, tmp_path):
    world.kustomizations = [
        kustomization("authelia", revision=OTHER),
        kustomization("authelia-verify", ready=False, depends=["authelia"]),
        kustomization("sonarr"),
        kustomization("homelab"),
    ]
    code, message = run(world, tmp_path, wait_seconds=60)
    assert code == 1
    assert "not Ready at R by the deadline: authelia, authelia-verify" in message


# A k3s upgrade restarts the API server under the wait.


def _api_error_while_waiting(world, error):
    world.kustomizations[0] = kustomization("authelia", ready=False)

    def upgrade(w):
        w.api_errors[flux_soak.KUSTOMIZATIONS] = [error]
        w.kustomizations[0] = kustomization("authelia")
        w.on_sleep = lambda w: None

    world.on_sleep = upgrade


def test_a_503_while_waiting_reads_as_not_ready_and_the_wait_passes(world, tmp_path):
    _api_error_while_waiting(world, answered(tmp_path, "503"))
    assert run(world, tmp_path) == (0, "")
    assert world.sleeps[:2] == [flux_soak.POLL_SECONDS] * 2


def test_a_403_while_waiting_still_fails(world, tmp_path):
    # The error comes from a real 403 answer, so a 403 classed as transient retries and passes.
    _api_error_while_waiting(world, answered(tmp_path, "403"))
    code, message = run(world, tmp_path)
    assert code == 1
    assert "HTTP 403" in message


def test_a_503_on_a_pod_read_after_the_wait_is_retried(world, tmp_path):
    world.api_errors["/api/v1/namespaces/authelia/pods"] = [answered(tmp_path, "503")]
    assert run(world, tmp_path) == (0, "")
    assert flux_soak.POLL_SECONDS in world.sleeps


def test_a_503_that_outlasts_the_deadline_fails_naming_it(world, tmp_path):
    world.api_errors[flux_soak.KUSTOMIZATIONS] = [
        answered(tmp_path, "503") for _ in range(10)
    ]
    code, message = run(world, tmp_path, wait_seconds=60)
    assert code == 1
    assert "HTTP 503, still failing at the deadline" in message


# The same upgrade rolls CoreDNS, so a Prometheus query fails before or after the wait.

RESTARTS = "kube_pod_container_status_restarts_total"


@pytest.mark.parametrize(
    "prefix",
    ["homelab:pod_service:info", "ALERTS{"],
    ids=["before-the-wait", "alerts-after-the-wait"],
)
def test_a_transient_prometheus_failure_is_retried(world, tmp_path, prefix):
    world.query_errors[prefix] = [flux_soak.TransientError("Try again")]
    assert run(world, tmp_path) == (0, "")
    assert world.query_errors[prefix] == []


def test_a_repeated_range_query_still_reaches_t0(world, tmp_path):
    world.query_errors[RESTARTS] = [flux_soak.TransientError("Try again")]
    assert run(world, tmp_path) == (0, "")
    reaches = [
        at - int(window[1])
        for promql, at in world.queries
        if (window := re.fullmatch(RESTARTS + r"\{.*\}\[(\d+)s\]", promql))
    ]
    assert len(reaches) == 2
    assert all(reach <= T0 for reach in reaches)


def test_a_prometheus_outage_fails_the_fleets_longest_wait_past_the_wait_deadline(
    world, tmp_path
):
    world.query_errors["ALERTS{"] = [
        flux_soak.TransientError("Try again") for _ in range(1000)
    ]
    started = world.now
    code, message = run(world, tmp_path, wait_seconds=60)
    assert code == 1
    assert "Try again, still failing at the deadline" in message
    # sonarr's 3600s rule sets the fleet's longest wait, though only authelia is in scope.
    assert 0 <= world.now - (started + 60 + LONGEST) < flux_soak.POLL_SECONDS


def test_a_kustomization_the_root_prunes_after_the_scope_read_settles(
    world, tmp_path, capsys
):
    # No digests.json keys the name, and the Job's first read
    # landed before the root's garbage collection.
    world.kustomizations += [
        kustomization("retired-prepull", revision=OTHER, depends=["authelia"]),
    ]

    def prune(w):
        w.kustomizations = [
            k for k in w.kustomizations if k["metadata"]["name"] != "retired-prepull"
        ]

    world.on_sleep = prune
    assert run(world, tmp_path, wait_seconds=100_000) == (0, "")
    assert world.sleeps[0] == flux_soak.POLL_SECONDS
    assert "waiting for Ready at R: retired-prepull" in capsys.readouterr().err


def test_a_kustomization_the_root_adds_after_the_first_read_is_waited_for(
    world, tmp_path, capsys
):
    # authelia reads Ready at R before the root has applied R, so only the root holds the wait.
    world.kustomizations[-1] = kustomization("homelab", revision=OTHER)
    steps = iter(
        [
            [
                kustomization("homelab"),
                kustomization("authelia-verify", ready=False, depends=["authelia"]),
            ],
            [
                kustomization("homelab"),
                kustomization("authelia-verify", depends=["authelia"]),
            ],
        ]
    )
    world.on_sleep = lambda w: setattr(
        w, "kustomizations", [*w.kustomizations[:3], *next(steps, w.kustomizations[3:])]
    )
    assert run(world, tmp_path, wait_seconds=100_000) == (0, "")
    err = capsys.readouterr().err
    assert "waiting for Ready at R: homelab" in err
    assert "waiting for Ready at R: authelia-verify" in err


def test_a_tag_the_digests_key_stays_pending_until_it_is_listed(world, tmp_path):
    world.new["sonarr-two"] = {"footprint": "2"}
    code, message = run(world, tmp_path, wait_seconds=60)
    assert code == 1
    assert "not Ready at R by the deadline: sonarr-two" in message


def test_the_log_names_the_pending_kustomizations_only_when_they_change(
    world, tmp_path, capsys
):
    world.kustomizations[0] = kustomization("authelia", revision=OTHER)
    assert run(world, tmp_path, wait_seconds=60)[0] == 1
    waiting = [
        line
        for line in capsys.readouterr().err.splitlines()
        if line.startswith("soak: waiting")
    ]
    assert waiting == ["soak: waiting for Ready at R: authelia"]
    assert len(world.sleeps) > 1


def test_a_suspended_kustomization_never_blocks_the_wait(world, tmp_path):
    world.new["sonarr"] = {"footprint": "2"}
    world.kustomizations[1] = kustomization("sonarr", ready=False, suspend=True)
    world.pods["media"] = [pod("media", "sonarr-1")]
    restart(world.pods["media"][0], T0 + 100)
    assert run(world, tmp_path) == (0, "")


def test_the_same_tag_unsuspended_and_not_ready_blocks_the_wait(world, tmp_path):
    """The red half of the Job leg: without the suspend, the soak waits on sonarr."""
    world.new["sonarr"] = {"footprint": "2"}
    world.kustomizations[1] = kustomization("sonarr", ready=False)
    code, message = run(world, tmp_path, wait_seconds=60)
    assert code == 1
    assert "not Ready at R by the deadline: sonarr" in message


# Step 16: restarts.


def test_a_restart_after_the_first_ready_fails_and_names_authelia(world, tmp_path):
    restart(world.pods["authelia"][0], T0 + 100)
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")


def test_a_restart_before_the_first_ready_passes(world, tmp_path):
    restart(world.pods["authelia"][0], T0 + 30)
    assert run(world, tmp_path) == (0, "")


def test_a_restart_in_a_pod_older_than_t0_passes(world, tmp_path):
    world.pods["authelia"] = [
        pod("authelia", "authelia-1", created=T0 - 600, ready=T0 - 500)
    ]
    restart(world.pods["authelia"][0], T0 + 100)
    assert run(world, tmp_path) == (0, "")


def test_a_deployment_pod_is_read_through_its_replicaset(world, tmp_path):
    restart(world.pods["authelia"][0], T0 + 100)
    assert run(world, tmp_path)[1] == "failed-services: authelia\n"
    assert (
        "/apis/apps/v1/namespaces/authelia/replicasets/authelia-1-rs" in world.reads_of
    )


def test_a_refused_replicaset_read_exits_1_naming_it(world, tmp_path):
    world.forbidden.add("/apis/apps/v1/namespaces/authelia/replicasets/authelia-1-rs")
    code, message = run(world, tmp_path)
    assert code == 1
    assert "replicasets/authelia-1-rs: HTTP 403" in message


def test_a_replicaset_with_no_deployment_owner_is_not_read(world, tmp_path):
    world.replicasets["authelia-1-rs"] = None
    world.unmapped.add("authelia-1")
    restart(world.pods["authelia"][0], T0 + 100)
    assert run(world, tmp_path) == (0, "")


def test_an_in_scope_pod_with_no_mapping_fails(world, tmp_path):
    world.unmapped.add("authelia-1")
    assert run(world, tmp_path) == (1, "failed-services: unmapped\n")


def test_an_unmapped_pod_whose_workload_is_in_scope_still_fails(world, tmp_path):
    world.unmapped.add("authelia-1")
    world.workload_services[("Deployment", "authelia", "authelia-1")] = "authelia"
    assert run(world, tmp_path) == (1, "failed-services: unmapped\n")


def test_an_unmapped_pod_of_an_out_of_scope_deployment_is_advisory(
    world, tmp_path, capsys
):
    world.pods["authelia"].append(pod("authelia", "tdarr-x", ready=T0 + 200))
    world.unmapped.add("tdarr-x")
    world.workload_services[("Deployment", "authelia", "tdarr-x")] = "tdarr"
    assert run(world, tmp_path) == (0, "")
    assert world.now == T0 + 60 + W
    assert (
        "soak: advisory: pod authelia/tdarr-x has no homelab:pod_service:info mapping; "
        "its workload is tdarr's, outside the scope"
    ) in capsys.readouterr().err


def test_an_unmapped_pod_of_an_out_of_scope_daemonset_is_advisory(world, tmp_path):
    world.pods["authelia"].append(
        pod("authelia", "plugin-x", owner=("DaemonSet", "plugin"))
    )
    world.unmapped.add("plugin-x")
    world.workload_services[("DaemonSet", "authelia", "plugin")] = "dri-device-plugin"
    assert run(world, tmp_path) == (0, "")


def test_an_unmapped_pod_whose_workload_is_unmapped_too_fails(world, tmp_path):
    world.pods["authelia"].append(pod("authelia", "tdarr-x"))
    world.unmapped.add("tdarr-x")
    world.workload_services[("Deployment", "authelia", "tdarr-x")] = "unmapped"
    assert run(world, tmp_path) == (1, "failed-services: unmapped\n")


def test_a_job_pod_with_no_mapping_passes(world, tmp_path):
    world.pods["authelia"].append(
        pod("authelia", "authelia-seed", owner=("Job", "seed"))
    )
    world.unmapped.add("authelia-seed")
    assert run(world, tmp_path) == (0, "")


def test_the_soaks_own_pod_is_never_read(world, tmp_path):
    world.pods["authelia"].append(pod("authelia", "soak-abc-x1"))
    world.unmapped.add("soak-abc-x1")
    assert run(world, tmp_path) == (0, "")


def test_a_ready_pod_with_no_ready_sample_fails_naming_it(world, tmp_path, capsys):
    world.ready_samples = lambda p: []
    assert run(world, tmp_path)[0] == 1
    assert (
        "authelia/authelia-1 is Ready but has no Ready sample"
        in capsys.readouterr().err
    )


def test_a_restart_inside_a_scrape_gap_fails_naming_the_gap(world, tmp_path, capsys):
    restart(world.pods["authelia"][0], T0 + 30)
    world.scrape_gaps = [(T0 - 1, T0 + 100)]
    assert run(world, tmp_path)[0] == 1
    assert "inside a kube-state-metrics scrape gap" in capsys.readouterr().err


def test_a_restart_during_the_gate_legs_wait_fails(world, tmp_path, capsys):
    world.on_sleep = lambda w: restart(w.pods["authelia"][0], T0 + 20)
    assert run(world, tmp_path) == (1, "failed-services: authelia\n")
    assert "restarted during the soak" in capsys.readouterr().err


def test_a_failure_names_each_failing_service_a_snapshot_roles_among_them(
    world, tmp_path
):
    # Only the snapshot Kustomization moved, so sonarr reaches the scope by its stripped name.
    world.new["sonarr-snapshot"] = {"footprint": "2"}
    world.old["sonarr-snapshot"] = {"footprint": "1"}
    world.kustomizations.append(kustomization("sonarr-snapshot"))
    world.pods["media"] = [pod("media", "sonarr-1")]
    restart(world.pods["media"][0], T0 + 100)
    restart(world.pods["authelia"][0], T0 + 100)
    assert run(world, tmp_path)[1] == "failed-services: authelia,sonarr\n"
