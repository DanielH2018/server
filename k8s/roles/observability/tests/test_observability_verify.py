"""observability's verify Job: an unpinned OTLP hostPort or an unloaded config fails it.

The script tests run the Job's entry point with stand-ins for the two reads. The render tests
render the tree through `render_tag`, so the Job is checked as Flux receives it in
`observability-verify`, and render copies with one input edited for the rename tests.

Run: uv run pytest k8s/roles/observability/tests/test_observability_verify.py
"""

import copy
import functools
import shutil
from pathlib import Path

import pytest

import flux_job_verify
import observability_verify
from flux_job_kube import Kube
from lib import yaml_fast
from lib.estate import shared_vars
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs
from lib.tag_kinds import VERIFY

TAG = "observability"
ENV = {
    "OTLP_NAMESPACE": "observability",
    "OTLP_DAEMONSET": "otel-collector",
    "OTLP_HOST_IP": "127.0.0.1",
    "OBSERVABILITY_RENDER_DIGEST8": "abcd1234",
    "PROMETHEUS_CONFIG_MARKER": "config_digest_00000new",
}
NEW = f"regex: {ENV['PROMETHEUS_CONFIG_MARKER']}\n"
OLD = "regex: config_digest_00000old\n"


def _daemonset(*ports: dict) -> dict:
    return {
        "spec": {
            "template": {
                "spec": {"containers": [{"name": "collector", "ports": list(ports)}]}
            }
        }
    }


def _reader(daemonset: dict):
    def read(namespace: str, name: str) -> dict:
        assert (namespace, name) == ("observability", "otel-collector")
        return daemonset

    return read


def _main(read) -> int:
    """Run the Job's entry point as its `__main__` block does, reading through `read`."""
    run = functools.partial(
        observability_verify.run, read=read, prometheus=lambda: (NEW, True)
    )
    return flux_job_verify.main(
        "observability-verify", observability_verify.__doc__, run, [], ENV
    )


def test_a_loopback_pinned_receiver_passes(capsys):
    ds = _daemonset(
        {"containerPort": 4317, "hostPort": 4317, "hostIP": "127.0.0.1"},
        {"containerPort": 13133},
    )
    assert _main(_reader(ds)) == 0
    assert "pinned: collector:4317 on 127.0.0.1" in capsys.readouterr().out


@pytest.mark.parametrize(
    "port",
    [
        {"containerPort": 4317, "hostPort": 4317},
        {"containerPort": 4317, "hostPort": 4317, "hostIP": "0.0.0.0"},
        {"containerPort": 4317, "hostPort": 4317, "hostIP": "10.0.0.5"},
    ],
    ids=["no-host-ip", "every-address", "lan-address"],
)
def test_an_unpinned_receiver_fails_the_job(port, capsys):
    assert _main(_reader(_daemonset(port))) == 1
    assert "NOT pinned to 127.0.0.1: collector:4317" in capsys.readouterr().err


def test_a_daemonset_with_no_host_port_fails_the_job(capsys):
    """No hostPort leaves the check with no subject, and the host with no receiver."""
    ds = _daemonset({"containerPort": 4317})
    assert _main(_reader(ds)) == 1
    assert "declares no hostPort" in capsys.readouterr().err


def test_an_api_error_fails_the_read():
    class Forbidden(Kube):
        def call(self, method, path, body=None):
            return 403, {}

    with pytest.raises(flux_job_verify.Failed, match="HTTP 403"):
        observability_verify.read_daemonset("ns", "x", Forbidden("https://api", "t"))


def _await(*answers: tuple[str, bool] | Exception) -> tuple[str, int]:
    """`await_config` against a Prometheus that gives `answers` in turn, then the last one.

    Time moves only in the script's own sleeps. Returns the report and the reads it took.
    """
    reads, now = [], [0.0]

    def read():
        reads.append(1)
        answer = answers[min(len(reads), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    report = observability_verify.await_config(
        read,
        ENV["PROMETHEUS_CONFIG_MARKER"],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        clock=lambda: now[0],
    )
    return report, len(reads)


@pytest.mark.parametrize(
    "before",
    [(OLD, True), (OLD, False), OSError("refused"), KeyError("data")],
    ids=["old-config", "old-failure", "no-answer", "not-ready"],
)
def test_a_good_config_passes_once_it_is_loaded(before):
    """None of these states fails early: each is what the pod shows before kubelet syncs."""
    report, reads = _await(before, before, (NEW, True))
    assert report.startswith("loaded: ")
    assert reads == 4


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        ((OLD, True), "does not hold the marker and the last reload succeeded"),
        ((OLD, False), "does not hold the marker and the last reload failed"),
        ((NEW, False), "holds the marker and the last reload failed"),
        (OSError("refused"), "did not answer"),
    ],
    ids=["old-success-alone", "refused-config", "refused-part", "down"],
)
def test_a_config_that_never_loads_fails(answer, state):
    with pytest.raises(flux_job_verify.Failed, match=state):
        _await(answer)


def test_one_passing_read_before_the_result_is_recorded_is_not_enough():
    """The new config shows before the reload's result does, so the next read decides."""
    with pytest.raises(flux_job_verify.Failed, match="last reload failed"):
        _await((NEW, True), (NEW, False))


@pytest.fixture(scope="module")
def stubs(tmp_path_factory):
    path = tmp_path_factory.mktemp("stubs") / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    return load_stubs(path)


# One input of each check, as (file under the role, text, replacement).
_EDITS = {
    "collector": (
        "builder_lib/telemetry.py",
        '_probe("/", "health", 15, 30)',
        '_probe("/", "health", 15, 31)',
    ),
    "prometheus": (
        "templates/config/prometheus.yml.j2",
        "evaluation_interval: 15s",
        "evaluation_interval: 20s",
    ),
}


def _flipped_copy(roles: Path, stubs, edit: str | None = None) -> cluster.RenderedTag:
    """Render a copy of the role, with one of `_EDITS` applied when asked.

    The origin-pull Secret reads traefik's CA from the role beside the copy.
    """
    shutil.copytree(K8S_ROLES / TAG, roles / TAG)
    (roles / "traefik").symlink_to(K8S_ROLES / "traefik")
    if edit:
        name, old, new = _EDITS[edit]
        path = roles / TAG / name
        assert old in path.read_text()
        path.write_text(path.read_text().replace(old, new))
    return cluster.render_tag(TAG, stubs, roles=roles)


def _docs(texts: dict[str, str]) -> list[dict]:
    return [
        as_object(doc, name)
        for name, text in sorted(texts.items())
        if name != "kustomization.yaml"
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]


@pytest.fixture(scope="module")
def flipped_tag(stubs, tmp_path_factory) -> cluster.RenderedTag:
    return _flipped_copy(tmp_path_factory.mktemp("roles"), stubs)


@pytest.fixture(scope="module")
def flipped(flipped_tag) -> list[dict]:
    return _docs(flipped_tag.kinds[VERIFY])


def _job(docs: list[dict]) -> dict:
    (job,) = [doc for doc in docs if doc["kind"] == "Job"]
    return job


def _env_of(job: dict) -> dict[str, str]:
    (container,) = job["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e["value"] for e in container["env"]}


def _collector(rendered: cluster.RenderedTag) -> dict:
    (ds,) = [
        doc
        for doc in _docs(rendered.files)
        if doc["kind"] == "DaemonSet" and doc["metadata"]["name"] == "otel-collector"
    ]
    return ds


def test_the_flipped_job_passes_on_the_collector_the_tree_renders(flipped, flipped_tag):
    """The Job's inputs name the rendered DaemonSet, and its check passes on that render."""
    env = _env_of(_job(flipped))
    ds = _collector(flipped_tag)
    assert (env["OTLP_NAMESPACE"], env["OTLP_DAEMONSET"]) == (
        ds["metadata"]["namespace"],
        ds["metadata"]["name"],
    )
    assert observability_verify.check(ds, env["OTLP_HOST_IP"])


def test_the_flipped_job_fails_on_the_collector_with_its_pin_removed(
    flipped, flipped_tag
):
    """The red case on the real render: the same DaemonSet with no `hostIP` fails the check."""
    ds = copy.deepcopy(_collector(flipped_tag))
    for container in ds["spec"]["template"]["spec"]["containers"]:
        for port in container.get("ports") or []:
            port.pop("hostIP", None)
    with pytest.raises(flux_job_verify.Failed, match="NOT pinned"):
        observability_verify.check(ds, _env_of(_job(flipped))["OTLP_HOST_IP"])


def test_the_job_waits_for_the_marker_the_rendered_config_carries(flipped, flipped_tag):
    env = _env_of(_job(flipped))
    (config,) = [
        doc["data"]["prometheus.yml"]
        for doc in _docs(flipped_tag.files)
        if doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == "prometheus-config"
    ]
    assert f"regex: {env['PROMETHEUS_CONFIG_MARKER']}\n" in config
    assert "config_digest_unset" not in config
    assert _job(flipped)["spec"]["activeDeadlineSeconds"] > (
        observability_verify.RELOAD_WAIT_SECONDS
    )


def test_the_role_grants_get_on_the_collector_alone(flipped):
    (role,) = [doc for doc in flipped if doc["kind"] == "Role"]
    assert role["rules"] == [
        {
            "apiGroups": ["apps"],
            "resources": ["daemonsets"],
            "resourceNames": ["otel-collector"],
            "verbs": ["get"],
        }
    ]
    (binding,) = [doc for doc in flipped if doc["kind"] == "RoleBinding"]
    pod = _job(flipped)["spec"]["template"]["spec"]
    assert binding["subjects"] == [
        {
            "kind": "ServiceAccount",
            "name": pod["serviceAccountName"],
            "namespace": role["metadata"]["namespace"],
        }
    ]


def test_the_flipped_job_runs_the_shared_python_image(flipped):
    pod = _job(flipped)["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert container["image"] == shared_vars()["k8s_python_image"]


@pytest.mark.parametrize("edit", sorted(_EDITS))
def test_a_change_to_what_the_job_checks_renames_it(stubs, tmp_path, edit):
    """Flux runs a Job again only under a new name."""
    names = [
        _job(_docs(_flipped_copy(tmp_path / str(n), stubs, applied).kinds[VERIFY]))[
            "metadata"
        ]["name"]
        for n, applied in enumerate((None, edit))
    ]
    assert names[0] != names[1]
