"""The Flux forms of netpol-baseline's lever asserts and live exempt-set gates.

Under Flux no task runs, so both checks live in the render and in the verify Job.

- The lever asserts are a check over the render context: the variables
  `renderer_lib.cluster.tag_context` resolves for the tag, the context Flux's render reads.
  Flux takes no `-e`, so the repo's defaults and inventory are every value a lever can hold,
  and CI runs this before a typo can merge. Every lever default must be named in the asserts.
- The exempt-set gates are the `exempt` check of the verify Job's `gate` initContainer,
  which runs after the apply. The script tests run it against fake API reads; the render
  tests read the Job.

Run: uv run pytest k8s/roles/netpol-baseline/tests/test_netpol_baseline_flux_gates.py
"""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jinja2
import pytest
from _netpol_baseline_render import TAG, env_of, verify_docs
from _role_copy import manifest_docs, only_job, render_role

import netpol_baseline_verify as verify
from lib import yaml_fast
from lib.guard_jinja_env import make_env, register_ansible_filters
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES
from renderer.renderer_lib import cluster
from renderer.template_filters.secret_stubs import stub_vars

DEFAULTS = K8S_ROLES / TAG / "defaults" / "main.yml"
LEVER = re.compile(r"^netpol_baseline_(?:\w+_)?enforced$")


# `| bool` levers: a typo such as `fasle` is False, so the allow-all renders behind a green deploy.
LEVER_ASSERTS = [
    "netpol_baseline_enforced | string | lower in ['true', 'false']",
    "netpol_baseline_obs_enforced | string | lower in ['true', 'false']",
]


def lever_problems(ctx: dict) -> list[str]:
    """The levers whose `that:` condition is false in `ctx`, as the assert would refuse them.

    Each condition is evaluated with Ansible's filters, under a strict undefined so a lever
    missing from the context fails rather than reading as false.
    """
    env = register_ansible_filters(make_env(undefined_cls=jinja2.StrictUndefined))
    return [
        expr.split()[0]
        for expr in LEVER_ASSERTS
        if not env.compile_expression(expr)(**ctx)
    ]


def _context(overrides=None) -> dict:
    return cluster.tag_context(
        K8S_ROLES / TAG, TAG, {**stub_vars(), **(overrides or {})}
    )


def test_every_lever_default_is_asserted():
    """A lever the assert does not name would reach a Flux render unchecked."""
    defaults = as_object(yaml_fast.safe_load(DEFAULTS.read_text()), "defaults/main.yml")
    levers = {k for k in defaults if LEVER.match(k)}
    assert "netpol_baseline_obs_enforced" in levers
    assert levers == {expr.split()[0] for expr in LEVER_ASSERTS}


def test_the_rendered_levers_are_clean():
    assert lever_problems(_context()) == []


@pytest.mark.parametrize(
    ("lever", "value"),
    [
        ("netpol_baseline_enforced", "fasle"),
        ("netpol_baseline_obs_enforced", "yes"),
    ],
)
def test_a_mistyped_lever_is_flagged(lever, value):
    assert lever_problems(_context({lever: value})) == [lever]


@pytest.mark.parametrize(
    ("lever", "namespace", "name", "exempt"),
    [
        (
            "netpol_baseline_enforced",
            "homelab",
            "baseline-ingress",
            "netpol_baseline_exempt_workloads",
        ),
        (
            "netpol_baseline_obs_enforced",
            "observability",
            "netpol-baseline-observability",
            "netpol_baseline_obs_exempt_workloads",
        ),
    ],
)
def test_a_lever_that_is_off_opens_every_pod_this_role_fences(
    lever, namespace, name, exempt
):
    """The open baseline covers a fenced pod only while the pod is not exempt from it."""
    # fact: k8s/roles/netpol-baseline/CLAUDE.md#netpol-baseline — default-deny NetworkPolicies for the cluster
    policies = {
        doc["metadata"]["name"]: doc["spec"]
        for doc in manifest_docs(render_role(TAG, {lever: False}).files)
        if doc["metadata"].get("namespace") == namespace
    }
    assert policies.pop(name)["ingress"] == [{}]
    fenced = {spec["podSelector"]["matchLabels"]["app"] for spec in policies.values()}
    assert fenced and not fenced & set(_context()[exempt])


HOMELAB = {
    "namespace": "homelab",
    "variable": "netpol_baseline_exempt_workloads",
    "apps": ["headlamp", "zot"],
}
OBSERVABILITY = {
    "namespace": "observability",
    "variable": "netpol_baseline_obs_exempt_workloads",
    "apps": [],
}


def _pod(name, app=None):
    labels = {"netpol-baseline-exempt": "true"} | ({"app": app} if app else {})
    return {"metadata": {"name": name, "labels": labels}}


def _reader(pods_by_namespace):
    paths = []

    def get(path):
        paths.append(path)
        namespace = path.split("/")[4]
        return {"items": pods_by_namespace.get(namespace, [])}

    return get, paths


def test_the_exact_exempt_set_is_clean():
    """Two pods of one app, as a rollout runs, still count as one exempt app."""
    get, paths = _reader(
        {
            "homelab": [
                _pod("zot-a", "zot"),
                _pod("zot-b", "zot"),
                _pod("headlamp-a", "headlamp"),
            ]
        }
    )
    assert verify.exempt([HOMELAB, OBSERVABILITY], get) == [
        "exempt ok: homelab exempts exactly headlamp, zot",
        "exempt ok: observability exempts exactly nothing",
    ]
    assert paths[0] == (
        "/api/v1/namespaces/homelab/pods?labelSelector=netpol-baseline-exempt"
    )


@pytest.mark.parametrize(
    ("pods", "message"),
    [
        (
            {"homelab": [_pod("zot-a", "zot")]},
            r"homelab: headlamp carries no exemption",
        ),
        (
            {
                "homelab": [_pod("h", "headlamp"), _pod("r", "zot")],
                "observability": [_pod("loki-0", "loki")],
            },
            r"observability: loki is exempt but not in "
            r"netpol_baseline_obs_exempt_workloads",
        ),
        (
            {
                "homelab": [
                    _pod("h", "headlamp"),
                    _pod("r", "zot"),
                    _pod("stray-0"),
                ]
            },
            r"pod stray-0 \(no app label\) is exempt",
        ),
    ],
    ids=["missing", "unexpected", "no-app-label"],
)
def test_exempt_set_drift_is_flagged(pods, message):
    get, _ = _reader(pods)
    with pytest.raises(verify.Failed, match=message):
        verify.exempt([HOMELAB, OBSERVABILITY], get)


def test_the_gate_stage_reads_pods_as_metadata_only(tmp_path):
    """A `pods` list returns whole specs unless the read asks for metadata alone."""
    accepts = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            accepts[self.path.split("?")[0]] = self.headers["Accept"]
            body = json.dumps(
                {"items": [{"endpoints": [{"conditions": {"ready": True}}]}]}
                if "endpointslices" in self.path
                else {"items": []}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    ).start()
    token = tmp_path / "token"
    token.write_text("tok\n")
    env = {
        "NETPOL_VERIFY_STAGE": "gate",
        "EXEMPT_SETS": json.dumps([OBSERVABILITY]),
        "GATE_TARGETS": json.dumps(
            [
                {
                    "service": "loki",
                    "namespace": "observability",
                    "plane": "observability",
                }
            ]
        ),
    }
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        lines = verify.run(env, token_file=str(token), base=base)
    finally:
        server.shutdown()
        server.server_close()
    assert lines[1] == "exempt ok: observability exempts exactly nothing"
    assert accepts == {
        "/api/v1/namespaces/observability/pods": verify.METADATA_ONLY,
        "/apis/discovery.k8s.io/v1/namespaces/observability/endpointslices": (
            "application/json"
        ),
    }


def _exempt_sets(rendered_docs) -> list[dict]:
    gate = only_job(rendered_docs)["spec"]["template"]["spec"]["initContainers"][0]
    return json.loads(env_of(gate)["EXEMPT_SETS"])


def test_the_flipped_job_checks_each_namespace_scoped_baseline():
    """One exempt-set row per namespace with a baseline."""
    sets = _exempt_sets(verify_docs())
    assert sets == [
        {
            "namespace": "homelab",
            "variable": "netpol_baseline_exempt_workloads",
            "apps": sorted(_context()["netpol_baseline_exempt_workloads"]),
        },
        {
            "namespace": "observability",
            "variable": "netpol_baseline_obs_exempt_workloads",
            "apps": [],
        },
    ]
    assert "zot" in sets[0]["apps"]


def _legs_container(docs) -> dict:
    return only_job(docs)["spec"]["template"]["spec"]["containers"][0]


def _dialled_namespaces(levers) -> set[str]:
    """The namespaces of the URLs the legs container dials under `levers`."""
    rows = json.loads(env_of(_legs_container(verify_docs(levers)))["TARGETS"])
    return {
        namespace
        for row in rows
        for namespace in re.findall(r"\.([\w-]+)\.svc\.cluster\.local", row["url"])
    }


@pytest.mark.parametrize(
    ("levers", "namespaces"),
    [
        ({}, {"homelab", "observability", "flux-system"}),
        ({"netpol_baseline_enforced": False}, {"observability", "flux-system"}),
        ({"netpol_baseline_obs_enforced": False}, {"homelab", "flux-system"}),
        (
            {"netpol_baseline_enforced": False, "netpol_baseline_obs_enforced": False},
            {"flux-system"},
        ),
    ],
    ids=["both-on", "homelab-off", "observability-off", "both-off"],
)
def test_each_lever_drops_only_its_own_plane(levers, namespaces):
    """The flux role owns flux-system's fence, so neither lever of this role turns it off."""
    assert _dialled_namespaces(levers) == namespaces
