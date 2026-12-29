"""observability's verify Job: a config Prometheus never loads fails it.

The script tests run the Job's entry point with a stand-in for the read. The render tests
render the tree through `render_tag`, so the Job is checked as Flux receives it in
`observability-verify`, and render a copy with the config edited for the rename test.

Run: uv run pytest k8s/roles/observability/tests/test_observability_verify.py
"""

import functools
import shutil
from pathlib import Path

import pytest

import flux_job_verify
import observability_verify
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs
from lib.tag_kinds import VERIFY

TAG = "observability"
ENV = {"PROMETHEUS_CONFIG_MARKER": "config_digest_00000new"}
NEW = f"regex: {ENV['PROMETHEUS_CONFIG_MARKER']}\n"
OLD = "regex: config_digest_00000old\n"


def test_the_entry_point_passes_on_a_loaded_config(capsys):
    run = functools.partial(
        observability_verify.run, prometheus=lambda: (NEW, True), sleep=lambda _: None
    )
    assert (
        flux_job_verify.main(
            "observability-verify", observability_verify.__doc__, run, [], ENV
        )
        == 0
    )
    assert "loaded: " in capsys.readouterr().out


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


def _flipped_copy(roles: Path, stubs, edit: bool = False) -> cluster.RenderedTag:
    """Render a copy of the role, with the Prometheus config edited when asked.

    The origin-pull Secret reads traefik's CA from the role beside the copy.
    """
    shutil.copytree(K8S_ROLES / TAG, roles / TAG)
    (roles / "traefik").symlink_to(K8S_ROLES / "traefik")
    if edit:
        path = roles / TAG / "templates/config/prometheus.yml.j2"
        old = "evaluation_interval: 15s"
        assert old in path.read_text()
        path.write_text(path.read_text().replace(old, "evaluation_interval: 20s"))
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


def test_a_config_edit_renames_the_job(stubs, tmp_path):
    """Flux runs a Job again only under a new name."""
    names = [
        _job(_docs(_flipped_copy(tmp_path / str(n), stubs, edit).kinds[VERIFY]))[
            "metadata"
        ]["name"]
        for n, edit in enumerate((False, True))
    ]
    assert names[0] != names[1]
