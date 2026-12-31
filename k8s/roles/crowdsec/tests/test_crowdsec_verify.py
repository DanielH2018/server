"""crowdsec's inert verify Job, against a fixture LAPI and Prometheus, and as Flux would render it.

`World` answers the script's LAPI and Prometheus calls from a small state machine: the ban
lands when the alert is posted, and each counter read returns the next scripted sample. The
red fixtures are D5's (*crowdsec's verify from outside the cluster*): an edge that answers 200
while banned fails naming the edge, and a blocked evidence channel fails naming the channel.
Every path after the ban must lift it.

The render tests render the role's `builder.py:verify`, from the tree and from a copy the red
fixtures edit. The machine the flipped Job logs in as must be one the LAPI pod's
`lapi-register` initContainer registers.

Run: uv run pytest k8s/roles/crowdsec/tests/test_crowdsec_verify.py
"""

import re
import shutil
import urllib.parse

import pytest

import bouncer_prune
import crowdsec_verify as cv
import flux_job_verify
from _helpers import rotate_secret
from _jobs_layout import crowdsec_pod
from _role_copy import env_of, manifest_docs, only_job, render_role, render_role_copy
from lib.repo_paths import K8S_ROLES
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

    `samples` is the counter's value per read, in order, and `up` is `up{job="node-pi"}` per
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


def test_a_dead_node_pi_scrape_fails_naming_the_channel_before_any_ban(capsys):
    world = World([BEFORE], up=0)
    result, message = _run(world, capsys)
    assert (result, message.split(":")[0]) == ("failed", "the evidence channel")
    assert 'up{job="node-pi"} stayed below 1 through the 180s grace' in message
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
        'the evidence channel: up{job="node-pi"} was below 1 for 180s of the window'
    )
    assert "delete this Job and clear the hold" in message
    assert not world.banned


def test_a_counter_with_no_sample_in_the_window_fails_naming_the_channel(capsys):
    world = World([BEFORE])
    result, message = _run(world, capsys)
    assert result == "failed"
    assert message.startswith("the evidence channel: no probe answer")
    assert not world.banned


def test_a_ban_that_does_not_read_back_fails_naming_lapi_and_lifts(capsys):
    world = World([BEFORE], ban_reads_back=False)
    assert _run(world, capsys) == (
        "failed",
        f"LAPI holds no active decision for {PI} after the ban",
    )
    assert world.calls[-1] == ("DELETE", "/v1/decisions")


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


def test_a_counter_reset_counts_its_whole_value_as_the_rise():
    assert cv.increase({"403": 7.0, "302": 50.0}, {"403": 2.0, "302": 51.0}) == {
        "403": 2.0,
        "302": 1.0,
    }


def _with_traefik(edit=None):
    """`edit`, after the scratch tree gains the traefik defaults that `verify` reads."""

    def apply(role) -> None:
        shutil.copytree(
            K8S_ROLES / "traefik" / "defaults", role.parent / "traefik" / "defaults"
        )
        if edit:
            edit(role)

    return apply


@pytest.fixture(scope="module")
def flipped(tmp_path_factory) -> list[dict]:
    copy = render_role_copy(tmp_path_factory.mktemp("flipped"), TAG, _with_traefik())
    return manifest_docs(copy.kinds[VERIFY])


def test_the_lapi_pod_registers_the_machine_the_flipped_job_logs_in_as(flipped):
    [script] = [
        c["command"][-1]
        for c in crowdsec_pod()["initContainers"]
        if c["name"] == "lapi-register"
    ]
    [machines] = re.findall(r"^for machine in (.+); do$", script, re.MULTILINE)
    assert env_of(only_job(flipped))["LAPI_MACHINE"] in machines.split()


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


def _policy(name: str) -> dict:
    rendered = render_role("netpol-baseline")
    (policy,) = [
        doc
        for doc in manifest_docs({**rendered.files, **rendered.kinds[DEFERRED]})
        if doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] == name
    ]
    return policy


def test_the_lapi_fence_admits_the_job_on_the_lapi_port_alone(flipped):
    """The Job logs in to the LAPI; AppSec is traefik's alone, so the Job never gets it."""
    job_app = only_job(flipped)["spec"]["template"]["metadata"]["labels"]["app"]
    assert job_app == "crowdsec-verify"
    lapi = int(env_of(only_job(flipped))["LAPI_URL"].rsplit(":", 1)[1])
    admitted = _admitted(_policy("crowdsec"))
    assert (job_app, lapi) in admitted
    assert {port for app, port in admitted if app == job_app} == {lapi}


def test_prometheus_admits_the_job_from_the_homelab_namespace_only(flipped):
    """The namespace and pod selectors are one peer, so the label alone admits nothing."""
    job_app = only_job(flipped)["spec"]["template"]["metadata"]["labels"]["app"]
    assert env_of(only_job(flipped))["PROMETHEUS_URL"].endswith(":9090")
    policy = _policy("prometheus-callers")
    assert (job_app, 9090) in _admitted(
        policy, only_job(flipped)["metadata"]["namespace"]
    )
    assert (job_app, 9090) not in _admitted(policy)


def _edit_the_profiles(role) -> None:
    path = role / "files" / "crowdsec-profiles.yaml"
    path.write_text(path.read_text() + "# a profiles-only edit\n")


def _edit_a_job(role) -> None:
    path = role / "files" / "bouncer_prune.py"
    path.write_text(path.read_text() + "# a job-only edit\n")


def _rotate_the_bouncer_key(role) -> None:
    rotate_secret(role.parents[2], "crowdsec_k8s_bouncer_api_key")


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
    [_edit_the_profiles, _edit_a_job, _rotate_the_bouncer_key, _ADD_A_SECRET_KEY],
    ids=["whitelist", "job", "rotation", "secret-key"],
)
def test_a_change_that_rolls_the_pod_renames_the_job(edit, flipped, tmp_path):
    """Each rolls crowdsec through `checksum/restart` and leaves the Deployment's text alone."""
    copy = render_role_copy(tmp_path, TAG, _with_traefik(edit))
    after = manifest_docs(copy.kinds[VERIFY])
    before_env, after_env = env_of(only_job(flipped)), env_of(only_job(after))
    assert before_env["CROWDSEC_ROLL_DIGEST8"] != after_env["CROWDSEC_ROLL_DIGEST8"]
    assert only_job(flipped)["metadata"]["name"] != only_job(after)["metadata"]["name"]


def _edit_traefik_defaults(old: str, new: str):
    def edit(role) -> None:
        path = role.parent / "traefik" / "defaults" / "main.yml"
        text = path.read_text()
        assert old in text, old
        path.write_text(text.replace(old, new, 1))

    return edit


@pytest.mark.parametrize(
    ("old", "new", "renames"),
    [
        ("traefik_k8s_image: traefik:", "traefik_k8s_image: traefik:9", True),
        (
            "traefik_k8s_bouncer_plugin_version: v",
            "traefik_k8s_bouncer_plugin_version: v9",
            True,
        ),
        ("updateMaxFailure: 59", "updateMaxFailure: 58", True),
        (
            "traefik_k8s_agent_mem_limit: ",
            "# unrelated\ntraefik_k8s_agent_mem_limit: 1",
            False,
        ),
    ],
    ids=["image", "plugin-version", "bouncer-setting", "unrelated-value"],
)
def test_the_job_reruns_when_the_edge_it_proves_changes_and_only_then(
    old, new, renames, flipped, tmp_path
):
    edit = _with_traefik(_edit_traefik_defaults(old, new))
    after = manifest_docs(render_role_copy(tmp_path, TAG, edit).kinds[VERIFY])
    changed = (
        only_job(flipped)["metadata"]["name"] != only_job(after)["metadata"]["name"]
    )
    assert changed is renames


def _bouncer_name(tree, edit) -> str:
    """The name the rendered `crowdsec-env` Secret registers Traefik's key under."""
    files = render_role_copy(tree, TAG, _with_traefik(edit)).files
    [env] = [d for d in manifest_docs(files) if d["metadata"]["name"] == "crowdsec-env"]
    [name] = [k for k in env["stringData"] if k.startswith("BOUNCER_KEY_")]
    return name.removeprefix("BOUNCER_KEY_")


def test_a_rotated_bouncer_key_is_registered_under_a_new_name_the_prune_counts(
    tmp_path,
):
    before = _bouncer_name(tmp_path / "before", None)
    after = _bouncer_name(tmp_path / "after", _rotate_the_bouncer_key)
    assert before != after
    assert bouncer_prune.is_edge(before)
    assert bouncer_prune.is_edge(f"{after}@10.42.0.9")
