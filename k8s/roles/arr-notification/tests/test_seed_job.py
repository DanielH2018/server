"""arr-notification's seed as a Job in sonarr-verify, radarr-verify, lidarr-verify and
prowlarr-verify.

The render tests render each app's `templates/verify/` through `render_tag`, so the Job is
checked as Flux receives it in `<app>-verify`. The run tests write out the rendered
ConfigMap's two files, the seed and its `flux_job_connect.py` copy, and run them as the Job's
container does, against a local server that keeps notifications the way the *arr API does.
ADR-0020 records the decision.

Run: uv run pytest k8s/roles/arr-notification/tests/test_seed_job.py
"""

import json
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jinja2
import pytest

from lib import yaml_fast
from lib.k8s_lookups import cross_role_files
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES
from lib.repo_paths import BUILDER_FILE, SCRIPTS, SECRETS, has_builder
from lib.tag_kinds import VERIFY
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs
from renderer.tests._job_census import problems

APPS = ("sonarr", "radarr", "lidarr", "prowlarr")
# The path version each app's API serves; lidarr and prowlarr are v1.
API_VERSIONS = {"sonarr": "v3", "radarr": "v3", "lidarr": "v1", "prowlarr": "v1"}
TEMPLATE = "templates/verify/notification.yaml.j2"
DEFAULTS: dict = as_object(
    yaml_fast.safe_load((K8S_ROLES / "arr-notification/defaults/main.yml").read_text()),
    "arr-notification defaults/main.yml",
)
KEY = "fixture-key"
URL = "https://discord.example/api/webhooks/1/fixture"
# The Discord entry of `GET /api/<version>/notification/schema`, cut to the keys the seed reads.
SCHEMA = {
    "implementation": "Discord",
    "configContract": "DiscordSettings",
    "presets": [{"name": "a preset"}],
    "includeHealthWarnings": False,
    "onGrab": False,
    "onDownload": False,
    "onHealthIssue": False,
    "onHealthRestored": False,
    "onApplicationUpdate": False,
    "supportsOnGrab": True,
    "fields": [
        {"order": 0, "name": "webHookUrl", "value": None},
        {"order": 1, "name": "username", "value": None},
        {"order": 4, "name": "grabFields", "value": [0, 1]},
    ],
}


@pytest.fixture(scope="module")
def stubs(tmp_path_factory):
    path = tmp_path_factory.mktemp("stubs") / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    return load_stubs(path)


@pytest.fixture(scope="module")
def flipped(stubs) -> dict[str, list[dict]]:
    """Each app's `<app>-verify` documents, as the renderer emits them."""
    return {app: _verify_docs(cluster.render_tag(app, stubs)) for app in APPS}


def _seed(docs: list[dict]) -> dict:
    (job,) = [
        doc
        for doc in docs
        if doc["kind"] == "Job"
        and doc["metadata"]["annotations"]["homelab/job-kind"] == "mutation"
        and "-notification-seed-" in doc["metadata"]["name"]
    ]
    return job


def _container(docs: list[dict]) -> dict:
    (container,) = _seed(docs)["spec"]["template"]["spec"]["containers"]
    return container


def _caller(app: str) -> str:
    """The text of the file through which `app` calls the shared seed Job."""
    role = K8S_ROLES / app
    return (role / (BUILDER_FILE if has_builder(role) else TEMPLATE)).read_text()


def test_the_apps_call_the_one_shared_seed_job():
    """One tracked seed Job body, so a fix to one app's seed Job cannot miss another's.

    An app on a builder calls `servarr.notification_seed`, which
    `test_builder_job_shapes_match_templates.py` holds to the macro.
    """
    # fact: k8s/roles/arr-notification/CLAUDE.md#The Job form
    built = {app for app in APPS if has_builder(K8S_ROLES / app)}
    assert all("servarr.notification_seed(" in _caller(app) for app in built)
    callers = {_caller(app) for app in APPS if app not in built}
    assert len(callers) == 1
    (caller,) = callers
    assert (
        "{% from 'arr-notification-seed.yml.j2' import arr_notification_seed" in caller
    )
    assert "apiVersion:" not in caller


@pytest.mark.parametrize("app", APPS)
def test_the_flipped_seed_job_passes_every_job_census_row(flipped, app):
    _seed(flipped[app])
    assert problems({f"{app}-verify": flipped[app]}) == []


@pytest.mark.parametrize("app", APPS)
def test_the_job_declares_what_the_ansible_seed_declares(flipped, app):
    """The non-secret inputs match what the role's defaults declare for the same app."""
    # fact: k8s/roles/arr-notification/CLAUDE.md#The Job form
    env = {e["name"]: e.get("value") for e in _container(flipped[app])["env"]}
    username = jinja2.Template(DEFAULTS["arr_notification_username"]).render(
        arr_notification_app=app
    )
    assert {k: env[k] for k in env if k.startswith("ARR_") and env[k] is not None} == {
        "ARR_APP": app,
        "ARR_HOST": f"{app}.homelab.svc.cluster.local",
        "ARR_NOTIFICATION_NAME": DEFAULTS["arr_notification_name"],
        "ARR_NOTIFICATION_USERNAME": username,
        "ARR_NOTIFICATION_TRIGGERS": json.dumps(DEFAULTS["arr_notification_triggers"]),
        "ARR_NOTIFICATION_INCLUDE_HEALTH_WARNINGS": "false",
        "ARR_DEPLOYMENT_DIGEST8": env["ARR_DEPLOYMENT_DIGEST8"],
        "ARR_WEBHOOK_DIGEST8": env["ARR_WEBHOOK_DIGEST8"],
    }


@pytest.mark.parametrize("app", APPS)
def test_every_secret_the_job_reads_is_rendered_before_it_runs(flipped, stubs, app):
    """The key from `<app>`'s own render, the webhook from a Secret in `<app>-verify`."""
    # fact: k8s/roles/arr-notification/CLAUDE.md#The Job form
    refs = {
        (e["name"], ref["name"], ref["key"])
        for e in _container(flipped[app])["env"]
        if (ref := (e.get("valueFrom") or {}).get("secretKeyRef"))
    }
    assert refs == {
        ("ARR_API_KEY", f"{app}-exportarr", "api_key"),
        ("ARR_DISCORD_WEBHOOK_URL", f"{app}-notification", "webhook_url"),
    }
    rendered: list[dict] = [
        as_object(doc, f"{app} manifest")
        for text in cluster.render_tag(app, stubs).files.values()
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]
    own = {
        (doc["metadata"]["name"], key)
        for doc in rendered
        if doc.get("kind") == "Secret"
        for key in doc.get("stringData") or {}
    }
    assert (f"{app}-exportarr", "api_key") in own
    (secret,) = [doc for doc in flipped[app] if doc["kind"] == "Secret"]
    assert secret["metadata"]["name"] == f"{app}-notification"
    assert secret["stringData"] == {"webhook_url": stubs["arr_discord_webhook_url"]}


@pytest.mark.parametrize("app", APPS)
def test_the_seed_job_reads_no_role_but_its_app_and_arr_notification(app):
    """`land.sh`'s cross-role scan routes an arr-notification change to both apps through it."""
    # fact: k8s/roles/arr-notification/CLAUDE.md#k8s/arr-notification — the shared *arr Discord Connect declaration
    assert {path.split("/")[2] for path in cross_role_files(_caller(app))} == {
        "arr-notification"
    }


def _verify_docs(rendered) -> list[dict]:
    return [
        as_object(doc, f"{name} manifest")
        for name, text in sorted(rendered.kinds[VERIFY].items())
        if name != "kustomization.yaml"
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]


def _render_tree_copy(tree, stubs, app: str, rotate: bool) -> list[dict]:
    """`<app>-verify` rendered from a copy of the two roles and of `cluster-vars.source`.

    `render_tag` sets `role_path` to the copy, so the Job's lookups read the copy. `scripts/`
    links to the tree's, for a template that ships a renderer job file through `repo_file`, as
    prowlarr's app-keys ConfigMap does. With `rotate`, the copy's `arr_discord_webhook_url`
    digest is replaced first, as a rotation replaces it, and nothing else in the tree changes.
    """
    for role in (app, "arr-notification"):
        shutil.copytree(K8S_ROLES / role, tree / "k8s" / "roles" / role)
    (tree / "scripts").symlink_to(SCRIPTS)
    (tree / "secrets").mkdir()
    source = tree / "secrets" / "cluster-vars.source"
    shutil.copy(SECRETS / "cluster-vars.source", source)
    if rotate:
        lines = source.read_text().splitlines()
        (row,) = [
            n
            for n, line in enumerate(lines)
            if line.startswith("arr_discord_webhook_url ")
        ]
        key, _digest, *rest = lines[row].split()
        lines[row] = " ".join([key, "0" * 64, *rest])
        source.write_text("\n".join(lines) + "\n")
    return _verify_docs(cluster.render_tag(app, stubs, roles=tree / "k8s" / "roles"))


@pytest.mark.parametrize("app", APPS)
def test_a_webhook_rotation_alone_renames_the_seed_job(stubs, tmp_path, app):
    """The app stores the URL in its own database, so a rotation must re-run the seed."""
    # fact: k8s/roles/arr-notification/CLAUDE.md#The Job form
    before = _seed(_render_tree_copy(tmp_path / "a", stubs, app, rotate=False))
    after = _seed(_render_tree_copy(tmp_path / "b", stubs, app, rotate=True))
    assert before["spec"] != after["spec"]
    assert before["metadata"]["name"] != after["metadata"]["name"]


class _Arr:
    """A local server keeping Connect notifications as the *arr API does, and counting writes."""

    def __init__(self, rows: list[dict], version: str):
        self.rows = [dict(row) for row in rows]
        self.writes: list[str] = []
        state = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self, code, body):
                payload = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def _body(self):
                return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

            def do_GET(self):
                bodies = {
                    f"/api/{version}/notification": state.rows,
                    f"/api/{version}/notification/schema": [SCHEMA],
                }
                if self.headers.get("X-Api-Key") != KEY:
                    self._answer(401, {"message": "Unauthorized"})
                elif self.path not in bodies:
                    self._answer(404, {})
                else:
                    self._answer(200, bodies[self.path])

            def do_POST(self):
                row = {**self._body(), "id": len(state.rows) + 1}
                state.rows.append(row)
                state.writes.append("POST")
                self._answer(201, row)

            def do_PUT(self):
                row = self._body()
                state.rows = [row if r["id"] == row["id"] else r for r in state.rows]
                state.writes.append("PUT")
                self._answer(202, row)

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _run(docs: list[dict], directory, arr: _Arr) -> subprocess.CompletedProcess:
    """The rendered seed, run with the Job's own environment pointed at `arr`."""
    env = {e["name"]: e["value"] for e in _container(docs)["env"] if "value" in e}
    env |= {
        "ARR_HOST": "127.0.0.1",
        "ARR_PORT": str(arr.server.server_address[1]),
        "ARR_API_KEY": KEY,
        "ARR_DISCORD_WEBHOOK_URL": URL,
    }
    return subprocess.run(
        [sys.executable, "-E", "-s", str(directory / "seed_arr_notification.py")],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _unpack(docs: list[dict], directory) -> None:
    """Write the Job's ConfigMap files, the seed and its helper, into `directory`."""
    (volume,) = _seed(docs)["spec"]["template"]["spec"]["volumes"]
    configmap = next(
        doc
        for doc in docs
        if doc["kind"] == "ConfigMap"
        and doc["metadata"]["name"] == volume["configMap"]["name"]
    )
    for key, text in configmap["data"].items():
        (directory / key).write_text(text)


@pytest.mark.parametrize(
    ("served", "seeds"), [("v1", True), ("v3", False)], ids=["v1", "v3"]
)
def test_lidarr_seeds_over_api_v1_and_only_v1(flipped, tmp_path, served, seeds):
    """Lidarr serves `/api/v1`: a server answering only that path is seeded, one answering only
    sonarr's `/api/v3` is refused, so the script cannot have kept its old hardcoded version."""
    # fact: k8s/roles/arr-notification/CLAUDE.md#Tests: every rule is an accept/reject pair, and a second Job run must write nothing
    _unpack(flipped["lidarr"], tmp_path)
    arr = _Arr([], served)
    try:
        result = _run(flipped["lidarr"], tmp_path, arr)
    finally:
        arr.close()
    assert (result.returncode == 0) is seeds, result.stderr
    assert arr.writes == (["POST"] if seeds else [])


def _drifted(app: str) -> dict:
    """A live row the seed must rewrite: a trigger turned on by hand and a stale webhook."""
    row = {key: value for key, value in SCHEMA.items() if key != "presets"}
    row = json.loads(json.dumps(row))
    row |= {"id": 1, "name": DEFAULTS["arr_notification_name"], "onGrab": True}
    row["fields"][0]["value"] = "https://discord.example/api/webhooks/0/stale"
    row["fields"][1]["value"] = app.capitalize()
    return row


@pytest.mark.parametrize("start", ["no-row", "drifted-row"])
@pytest.mark.parametrize("app", APPS)
def test_a_second_run_changes_nothing(flipped, tmp_path, app, start):
    """`homelab/rerun-safe` names this test: the Job's second run writes nothing."""
    # fact: k8s/roles/arr-notification/CLAUDE.md#Tests: every rule is an accept/reject pair, and a second Job run must write nothing
    _unpack(flipped[app], tmp_path)
    arr = _Arr([] if start == "no-row" else [_drifted(app)], API_VERSIONS[app])
    try:
        first = _run(flipped[app], tmp_path, arr)
        assert first.returncode == 0, first.stderr
        (decision,) = first.stdout.splitlines()
        assert decision.startswith(
            f"{app}: {DEFAULTS['arr_notification_name']!r} "
            + ("created" if start == "no-row" else "updated")
        )
        assert arr.writes == ["POST" if start == "no-row" else "PUT"]
        second = _run(flipped[app], tmp_path, arr)
    finally:
        arr.close()
    assert second.returncode == 0, second.stderr
    assert second.stdout.splitlines() == [
        f"{app}: {DEFAULTS['arr_notification_name']!r} already declares this spec — no change"
    ]
    assert len(arr.writes) == 1
    (row,) = arr.rows
    assert sorted(k for k in row if k.startswith("on") and row[k]) == sorted(
        DEFAULTS["arr_notification_triggers"]
    )
    assert URL not in first.stdout + first.stderr + second.stdout + second.stderr


def _admits(policy: dict, pod: dict, namespace: str) -> bool:
    """Whether a `podSelector` peer of `policy` matches `pod` in `namespace`.

    A bare `podSelector` peer matches pods in the policy's own namespace only, so a Job that
    moved namespace would be refused however its labels read.
    """
    if namespace != policy["metadata"]["namespace"]:
        return False
    labels = pod["metadata"]["labels"]
    return any(
        (peer.get("podSelector") or {}).get("matchLabels", {}).items() <= labels.items()
        for rule in policy["spec"].get("ingress") or []
        for peer in rule.get("from") or []
        if "podSelector" in peer and "namespaceSelector" not in peer
    )


@pytest.mark.parametrize("app", APPS)
def test_the_apps_fence_admits_every_flipped_job(flipped, stubs, app):
    """Each Job in `<app>-verify` dials the app's API, so the app's own fence must admit its pod.

    The fence is the NetworkPolicy the tree renders for the app, with the `<app>-verify` peer
    its `netpol_from` lists.
    """
    # fact: k8s/roles/arr-notification/CLAUDE.md#The Job form
    rendered: list[dict] = [
        as_object(doc, f"{app} manifest")
        for text in cluster.render_tag(app, stubs).files.values()
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]
    (policy,) = [
        doc
        for doc in rendered
        if doc.get("kind") == "NetworkPolicy" and doc["metadata"]["name"] == app
    ]
    jobs = [doc for doc in flipped[app] if doc["kind"] == "Job"]
    assert _seed(flipped[app]) in jobs
    refused = [
        job["metadata"]["name"]
        for job in jobs
        if not _admits(policy, job["spec"]["template"], job["metadata"]["namespace"])
    ]
    assert refused == []
