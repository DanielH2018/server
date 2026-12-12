"""crowdsec's inert verify Job, against a fixture LAPI and Prometheus, and as Flux would render it.

`World` answers the script's LAPI and Prometheus calls from a small state machine: the ban
lands when the alert is posted, and each counter read returns the next scripted sample. The
red fixtures are D5's (*crowdsec's verify from outside the cluster*): an edge that answers 200
while banned fails naming the edge, and a blocked evidence channel fails naming the channel.
Every path after the ban must lift it.

The render tests render the role's `templates/verify/`, from the tree and from a copy the red
fixtures edit. The machine the flipped Job logs in as must be one the LAPI pod's
`lapi-register` initContainer registers.

Run: uv run pytest k8s/roles/crowdsec/tests/test_crowdsec_verify.py
"""

import functools
import re
import shutil
import urllib.parse

import pytest

import crowdsec_verify as cv
import flux_job_verify
from _k8s_render import render_role_template
from lib import yaml_fast
from lib.json_types import as_object, as_object_list
from lib.k8s_roles import K8S_ROLES
from lib.role_files import cluster_vars_source_path
from lib.repo_paths import HOST_LIB_FILES, SCRIPTS, SECRETS
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs
from renderer.renderer_lib.restart import pod_references
from renderer.tests._job_census import problems
from lib.tag_kinds import DEFERRED, VERIFY

TAG = "crowdsec"
PI = "10.0.0.139"
ENV = {
    "LAPI_URL": "http://crowdsec:8080",
    "LAPI_MACHINE": "crowdsec-verify",
    "LAPI_PASSWORD": "pw",
    "BAN_IP": PI,
    "BAN_DURATION": "15m",
    "PROMETHEUS_URL": "http://prometheus:9090",
    "WINDOW_SECONDS": "300",
    "OUTAGE_GRACE_SECONDS": "180",
}


def _series(status: str, value: float) -> dict:
    return {"metric": {"status": status}, "value": [0, str(value)]}


class World(cv.Http):
    """A fixture LAPI and Prometheus.

    `samples` is the counter's value per read, in order, and `up` is `up{job="alloy-pi"}` per
    read, a single value for every read; the last of either repeats once the list runs out.
    """

    def __init__(
        self, samples, up: int | list[int] = 1, ban_reads_back=True, lift_status=200
    ):
        super().__init__()
        self.samples = list(samples)
        self.ups = list(up) if isinstance(up, list) else [up]
        self.ban_reads_back = ban_reads_back
        self.lift_status = lift_status
        self.banned = False
        self.calls = []

    def call(self, method, url, body=None, headers=None):
        parsed = urllib.parse.urlsplit(url)
        self.calls.append((method, parsed.path))
        if parsed.path == "/v1/watchers/login":
            return 200, {"token": "jwt"}
        if parsed.path == "/v1/alerts" and method == "POST":
            assert headers == {"Authorization": "Bearer jwt"}
            assert isinstance(body, list)
            [alert] = body
            [decision] = alert["decisions"]
            assert (decision["type"], decision["value"]) == ("ban", PI)
            self.banned = True
            return 201, ["1"]
        if parsed.path == "/v1/alerts":
            return 200, [{"id": 1}] if self.banned and self.ban_reads_back else []
        if parsed.path == "/v1/decisions" and method == "DELETE":
            self.banned = False
            return self.lift_status, {"nbDeleted": "1"}
        query = urllib.parse.parse_qs(parsed.query)["query"][0]
        if query == cv.CHANNEL_UP:
            up = self.ups.pop(0) if len(self.ups) > 1 else self.ups[0]
            result = [_series("", up)] if up is not None else []
        else:
            sample = self.samples.pop(0) if len(self.samples) > 1 else self.samples[0]
            result = [_series(s, v) for s, v in sample.items()]
        return 200, {"status": "success", "data": {"result": result}}


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def _run(world, capsys):
    clock = Clock()
    try:
        [line] = cv.run(ENV, world, clock=clock, sleep=clock.sleep)
    except flux_job_verify.Failed as err:
        return "failed", str(err)
    return "passed", line


BEFORE = {"302": 100.0}


def test_an_edge_that_answers_403_while_banned_passes_and_lifts(capsys):
    world = World([BEFORE, BEFORE, {"302": 100.0, "403": 2.0}])
    assert _run(world, capsys) == (
        "passed",
        f"the edge answered 403 to {PI} 2 time(s) while banned",
    )
    assert world.calls[-1] == ("DELETE", "/v1/decisions")
    assert not world.banned


def test_an_edge_that_answers_200_while_banned_fails_naming_the_edge(capsys):
    world = World([BEFORE, {"302": 100.0, "200": 5.0}])
    result, message = _run(world, capsys)
    assert result == "failed"
    assert message.startswith(
        f"the edge: LAPI holds the ban on {PI}, but the edge answered 200 x5"
    )
    assert not world.banned


def test_a_dead_alloy_pi_scrape_fails_naming_the_channel_before_any_ban(capsys):
    world = World([BEFORE], up=0)
    result, message = _run(world, capsys)
    assert (result, message.split(":")[0]) == ("failed", "the evidence channel")
    assert "stayed below 1 through the 180s grace" in message
    # Nothing was banned, so nothing needed lifting.
    assert ("POST", "/v1/alerts") not in world.calls


def test_a_scrape_blip_before_the_ban_waits_rather_than_fails(capsys):
    world = World([BEFORE, BEFORE, {"302": 100.0, "403": 1.0}], up=[0, 0, 1])
    assert _run(world, capsys)[0] == "passed"


def test_a_scrape_outage_in_the_window_extends_it_rather_than_fails(capsys):
    """The Pi is unscrapable for 150s after the ban; its 403 is first counted at t=330."""
    banned = {"302": 100.0, "403": 1.0}
    # The read before the ban, then one per 15s poll from t=0: the 24th read is t=330.
    world = World([BEFORE] * 23 + [banned], up=[1] + [0] * 10 + [1])
    assert _run(world, capsys) == (
        "passed",
        f"the edge answered 403 to {PI} 1 time(s) while banned",
    )
    assert not world.banned


def test_an_outage_past_the_grace_fails_naming_the_channel_and_lifts(capsys):
    world = World([BEFORE], up=[1, 0])
    result, message = _run(world, capsys)
    assert result == "failed"
    assert message.startswith(
        'the evidence channel: up{job="alloy-pi"} was below 1 for 180s of the window'
    )
    assert "delete this Job and clear the hold" in message
    assert not world.banned


def test_a_counter_with_no_sample_in_the_window_fails_naming_the_channel(capsys):
    world = World([BEFORE])
    result, message = _run(world, capsys)
    assert result == "failed"
    assert message.startswith("the evidence channel: no probe answer")
    assert not world.banned


class NullData(World):
    """A Prometheus that answers every query with `"data": null`."""

    def call(self, method, url, body=None, headers=None):
        if urllib.parse.urlsplit(url).path == "/api/v1/query":
            return 200, {"status": "success", "data": None}
        return super().call(method, url, body, headers)


def test_a_null_prometheus_answer_fails_naming_the_channel_before_any_ban(capsys):
    world = NullData([BEFORE])
    result, message = _run(world, capsys)
    assert result == "failed"
    assert message.startswith(
        f"the evidence channel: Prometheus's answer to {cv.CHANNEL_UP} is unreadable"
    )
    assert ("POST", "/v1/alerts") not in world.calls


def test_a_ban_that_does_not_read_back_fails_naming_lapi_and_lifts(capsys):
    world = World([BEFORE], ban_reads_back=False)
    assert _run(world, capsys) == (
        "failed",
        f"LAPI holds no active decision for {PI} after the ban",
    )
    assert world.calls[-1] == ("DELETE", "/v1/decisions")


def test_a_refused_lift_is_reported_and_does_not_hide_the_verdict(capsys):
    world = World([BEFORE, {"302": 100.0, "403": 1.0}], lift_status=403)
    assert _run(world, capsys)[0] == "passed"
    assert "did not lift the ban on 10.0.0.139: HTTP 403" in capsys.readouterr().err


class Unreachable(World):
    """LAPI stops answering at the lift: every DELETE raises as a dead connect does."""

    def call(self, method, url, body=None, headers=None):
        if method == "DELETE":
            raise OSError(111, "Connection refused")
        return super().call(method, url, body, headers)


def test_an_unreachable_lapi_at_the_lift_keeps_the_verdict(capsys):
    world = Unreachable([BEFORE, {"302": 100.0, "403": 1.0}])
    assert _run(world, capsys)[0] == "passed"
    assert "no answer (ConnectionRefusedError(111" in capsys.readouterr().err


def test_a_transport_failure_on_a_hop_is_a_verdict_not_a_traceback(capsys):
    class Dead(cv.Http):
        def call(self, method, url, body=None, headers=None):
            raise OSError(113, "No route to host")

    run = functools.partial(cv.run, http=Dead())
    assert flux_job_verify.main("crowdsec-verify", cv.__doc__, run, [], ENV) == 1
    assert (
        "crowdsec-verify: a call got no answer: OSError(113" in capsys.readouterr().err
    )


def test_a_counter_reset_counts_its_whole_value_as_the_rise():
    assert cv.increase({"403": 7.0, "302": 50.0}, {"403": 2.0, "302": 51.0}) == {
        "403": 2.0,
        "302": 1.0,
    }


@pytest.fixture(scope="module")
def stubs(tmp_path_factory):
    path = tmp_path_factory.mktemp("stubs") / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    return load_stubs(path)


def _docs(texts: dict[str, str]) -> list[dict]:
    return [
        as_object(doc, f"{name} manifest")
        for name, text in sorted(texts.items())
        if name != "kustomization.yaml"
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]


def _render_tree_copy(tmp_path, stubs, edit=None) -> cluster.RenderedTag:
    """The flipped render of a copy of the role and of `cluster-vars.source`.

    `edit(role)` changes the copied role first. `render_tag` sets `role_path` to the copy, so
    the Job's lookups read the copy rather than the tree.
    """
    tree = tmp_path
    role = tree / "k8s" / "roles" / TAG
    shutil.copytree(K8S_ROLES / TAG, role)
    (tmp_path / "hosts").symlink_to(HOST_LIB_FILES.parent)  # repo_file('hosts/lib/...')
    # The jobs ConfigMap ships the renderer's helper, repo_file('scripts/renderer/...').
    (tmp_path / "scripts").symlink_to(SCRIPTS)
    (tree / "secrets").mkdir()
    shutil.copy(SECRETS / "cluster-vars.source", tree / "secrets")
    if edit:
        edit(role)
    return cluster.render_tag(TAG, stubs, roles=tree / "k8s" / "roles")


@pytest.fixture(scope="module")
def flipped_tag(stubs, tmp_path_factory) -> cluster.RenderedTag:
    return _render_tree_copy(tmp_path_factory.mktemp("flipped"), stubs)


@pytest.fixture(scope="module")
def flipped(flipped_tag) -> list[dict]:
    return _docs(flipped_tag.kinds[VERIFY])


def _job(docs: list[dict]) -> dict:
    (job,) = [doc for doc in docs if doc["kind"] == "Job"]
    return job


def _env_of(job: dict) -> dict[str, str]:
    (container,) = job["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e.get("value") for e in container["env"]}


def test_the_tree_renders_crowdsec_verify(stubs):
    verify = cluster.render_tag(TAG, stubs).kinds[VERIFY]
    assert _job(_docs(verify))["metadata"]["name"].startswith("crowdsec-verify-")


def test_the_flipped_job_passes_every_job_census_row(flipped):
    assert sorted(doc["kind"] for doc in flipped) == [
        "ConfigMap",
        "Job",
        "Secret",
        "ServiceAccount",
    ]
    assert problems({f"{TAG}-verify": flipped}) == []


def test_the_flipped_job_bans_the_pi_and_reads_the_alloy_pi_counter(flipped):
    (job,) = [doc for doc in flipped if doc["kind"] == "Job"]
    (container,) = job["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert env["BAN_IP"] == PI
    assert env["PROMETHEUS_URL"].startswith("http://prometheus.observability.svc")


def test_the_lapi_pod_registers_the_machine_the_flipped_job_logs_in_as(flipped):
    (job,) = [doc for doc in flipped if doc["kind"] == "Job"]
    (container,) = job["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    deployments: list[dict] = as_object_list(
        list(yaml_fast.safe_load_all(render_role_template(TAG, "deployment.yaml"))),
        "crowdsec deployment.yaml",
    )
    [deployment] = deployments
    [script] = [
        c["command"][-1]
        for c in deployment["spec"]["template"]["spec"]["initContainers"]
        if c["name"] == "lapi-register"
    ]
    [machines] = re.findall(r"^for machine in (.+); do$", script, re.MULTILINE)
    assert env["LAPI_MACHINE"] in machines.split()


def _admitted(policy: dict, namespace: str | None = None) -> set[tuple[str, int]]:
    """(app, port) for each `from` peer of `policy`, its namespace pinned when one is named.

    A peer with a namespaceSelector counts only under `namespace`; one without counts only when
    `namespace` is None, the policy's own namespace.
    """
    admitted = set()
    for rule in policy["spec"]["ingress"]:
        for peer in rule.get("from") or []:
            selector = peer.get("namespaceSelector")
            pinned = (
                (selector or {})
                .get("matchLabels", {})
                .get("kubernetes.io/metadata.name")
            )
            if pinned != namespace:
                continue
            pods = peer.get("podSelector") or {}
            apps = [pods["matchLabels"]["app"]] if "matchLabels" in pods else []
            for expr in pods.get("matchExpressions", []):
                if expr["key"] == "app" and expr["operator"] == "In":
                    apps.extend(expr["values"])
            admitted |= {(app, int(p["port"])) for app in apps for p in rule["ports"]}
    return admitted


def _policy(stubs, name: str) -> dict:
    rendered = cluster.render_tag("netpol-baseline", stubs)
    (policy,) = [
        doc
        for doc in _docs({**rendered.files, **rendered.kinds[DEFERRED]})
        if doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] == name
    ]
    return policy


def test_the_lapi_fence_admits_the_job_on_the_lapi_port_alone(flipped, stubs):
    """The Job logs in to the LAPI; AppSec is traefik's alone, so the Job never gets it."""
    job_app = _job(flipped)["spec"]["template"]["metadata"]["labels"]["app"]
    assert job_app == "crowdsec-verify"
    lapi = int(_env_of(_job(flipped))["LAPI_URL"].rsplit(":", 1)[1])
    admitted = _admitted(_policy(stubs, "crowdsec"))
    assert (job_app, lapi) in admitted
    assert {port for app, port in admitted if app == job_app} == {lapi}
    # traefik's rule also opens AppSec, which is why the Job's peer sits in another rule.
    assert {port for app, port in admitted if app == "traefik"} > {lapi}


def test_prometheus_admits_the_job_from_the_homelab_namespace_only(flipped, stubs):
    """The namespace and pod selectors are one peer, so the label alone admits nothing."""
    job_app = _job(flipped)["spec"]["template"]["metadata"]["labels"]["app"]
    assert _env_of(_job(flipped))["PROMETHEUS_URL"].endswith(":9090")
    policy = _policy(stubs, "prometheus-callers")
    assert (job_app, 9090) in _admitted(policy, _job(flipped)["metadata"]["namespace"])
    assert (job_app, 9090) not in _admitted(policy)


def _edit_a_whitelist(role) -> None:
    path = role / "files" / "crowdsec-whitelist.yaml"
    path.write_text(path.read_text() + "# a whitelist-only edit\n")


def _edit_a_job(role) -> None:
    path = role / "files" / "bouncer_prune.py"
    path.write_text(path.read_text() + "# a job-only edit\n")


def _rotate_the_bouncer_key(role) -> None:
    source = cluster_vars_source_path(role)
    lines = source.read_text().splitlines()
    (row,) = [
        n
        for n, line in enumerate(lines)
        if line.startswith("crowdsec_k8s_bouncer_api_key ")
    ]
    key, _digest, *rest = lines[row].split()
    lines[row] = " ".join([key, "0" * 64, *rest])
    source.write_text("\n".join(lines) + "\n")


def _edit_the_secret_builder(old: str, new: str):
    def edit(role) -> None:
        path = role / "builder_lib" / "config.py"
        text = path.read_text()
        assert old in text
        path.write_text(text.replace(old, new))

    return edit


_ADD_A_SECRET_KEY = _edit_the_secret_builder(
    '            "AGENT_USERNAME":',
    '            "AGENT_EXTRA": "x",\n            "AGENT_USERNAME":',
)


@pytest.mark.parametrize(
    "edit",
    [_edit_a_whitelist, _edit_a_job, _rotate_the_bouncer_key, _ADD_A_SECRET_KEY],
    ids=["whitelist", "job", "rotation", "secret-key"],
)
def test_a_change_that_rolls_the_pod_renames_the_job(edit, flipped, stubs, tmp_path):
    """Each rolls crowdsec through `checksum/restart` and leaves the Deployment's text alone."""
    after = _docs(_render_tree_copy(tmp_path, stubs, edit).kinds[VERIFY])
    before_env, after_env = _env_of(_job(flipped)), _env_of(_job(after))
    assert before_env["CROWDSEC_ROLL_DIGEST8"] != after_env["CROWDSEC_ROLL_DIGEST8"]
    assert _job(flipped)["metadata"]["name"] != _job(after)["metadata"]["name"]


def test_a_comment_in_the_secret_builder_keeps_the_job_name(flipped, stubs, tmp_path):
    """A comment and a blank line in the Secret's dict change no Secret, so nothing reruns."""
    edit = _edit_the_secret_builder(
        '            "AGENT_USERNAME":',
        '\n            # a comment\n            "AGENT_USERNAME":',
    )
    after = _docs(_render_tree_copy(tmp_path, stubs, edit).kinds[VERIFY])
    assert _job(flipped)["metadata"]["name"] == _job(after)["metadata"]["name"]


def test_every_input_the_pod_names_is_one_the_roll_digest_reads(flipped_tag):
    """A ConfigMap or Secret the pod gains moves `checksum/restart`, so the digest must read it."""
    rendered: list[tuple[str, dict]] = [
        (name, as_object(doc, f"{name} manifest"))
        for name, text in flipped_tag.files.items()
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]
    sources = {
        (doc["kind"], doc["metadata"]["name"]): name
        for name, doc in rendered
        if doc.get("kind") in ("ConfigMap", "Secret")
    }
    (deployment,) = [
        doc for doc in _docs(flipped_tag.files) if doc["kind"] == "Deployment"
    ]
    # kube-root-ca.crt is the cluster's own ConfigMap, which no render emits.
    named = {
        sources[ref]
        for ref in pod_references(deployment["spec"]["template"])
        if ref in sources
    }
    assert named == {
        "config-secret.yaml",
        "jobs-configmap.yaml",
    }
    text = (K8S_ROLES / TAG / "templates" / "verify" / "job.yaml.j2").read_text()
    assert {name for name in named if f"{name}'" not in text} == set()
