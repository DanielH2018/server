"""traefik's bouncer-key precheck: the LAPI request, the `traefik-precheck` render and its fence peer.

The script tests drive `check` with a stub opener. The render tests render a copy of the role,
so one of them can rotate the key, and check the Job sits in front of `traefik`.

Run: uv run pytest k8s/roles/traefik/tests/test_traefik_bouncer_key_precheck.py
"""

import io
import re
import shutil
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

import traefik_bouncer_key_precheck as precheck
from _helpers import rotate_secret
from _k8s_render import render_role_template
from _role_copy import manifest_docs, only_job, render_role_copy
from lib import yaml_fast
from lib.json_types import as_object
from lib.k8s_roles import K8S_ROLES
from renderer.renderer_lib import cluster
from renderer.renderer_lib.bundle import bundle_files

TAG = "traefik"
PRECHECK = f"{TAG}-precheck"
ENV = {"LAPI_URL": "http://crowdsec:8080/", "BOUNCER_KEY": "k3y"}


class Answer:
    """A response `open_url` returns, as a context manager."""

    def __init__(self, status: int):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _opener(status: int, sent: list):
    def opener(request, timeout):
        sent.append(request)
        if status >= 400:
            raise urllib.error.HTTPError(
                request.full_url, status, "error", Message(), io.BytesIO(b"")
            )
        return Answer(status)

    return opener


def test_an_accepted_key_passes_and_is_sent_as_a_head():
    """A 200 passes, and the request is a HEAD, which adds no bouncer row and no `last_pull`."""
    sent = []
    assert precheck.main([], ENV, _opener(200, sent)) == 0
    (request,) = sent
    # HEAD: a GET stamps the bouncer's last_pull, which bouncer_prune.py reads as the edge pulling.
    assert request.get_method() == "HEAD"
    assert request.full_url == "http://crowdsec:8080/v1/decisions?ip=127.0.0.1"
    assert request.get_header("X-api-key") == "k3y"


def test_a_rejected_key_fails_naming_the_prune_to_wait_for(capsys):
    """A 403 is the LAPI holding another key's hash, and the failure names the fix."""
    assert precheck.main([], ENV, _opener(403, [])) == 1
    assert "wait for the hourly bouncer prune" in capsys.readouterr().err


def test_a_connect_with_no_answer_fails():
    """No answer past the helper's retries fails closed rather than passing."""

    def opener(request, timeout):
        raise urllib.error.URLError(ConnectionRefusedError())

    assert precheck.main([], ENV, opener) == 1


def _render_copy(tree: Path, rotate: str | None = None) -> dict[str, dict[str, str]]:
    """The render of a copy of the role, with the secret named `rotate` rotated."""

    def edit(role: Path) -> None:
        # The pod runs crowdsec's image, whose tag hashes the Dockerfile and its inputs, and the
        # traefik-crowdsec Secret embeds crowdsec's whitelists.
        for part in ("defaults", "templates", "files"):
            shutil.copytree(
                K8S_ROLES / "crowdsec" / part, role.parent / "crowdsec" / part
            )
        if rotate:
            rotate_secret(tree, rotate)

    return render_role_copy(tree, TAG, edit).directories()


def _job(files: dict[str, str]) -> dict:
    return only_job(manifest_docs(files))


def _seconds(duration: str) -> int:
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", duration)
    assert match, f"{duration!r} is not a duration of h, m and s"
    hours, minutes, secs = match.groups()
    return int(hours or 0) * 3600 + int(minutes or 0) * 60 + int(secs or 0)


@pytest.fixture(scope="module")
def switched_on(tmp_path_factory) -> dict[str, dict[str, str]]:
    return _render_copy(tmp_path_factory.mktemp("on"))


def test_traefik_waits_on_the_precheck_and_the_precheck_on_crowdsec(switched_on):
    """A failing precheck holds `traefik`, and it runs only once the LAPI is applied."""
    ordering = cluster.bundle_ordering()
    files = bundle_files(switched_on, {}, [TAG], "300s", {}, (), ordering)
    flux = {
        doc["metadata"]["name"]: doc
        for doc in manifest_docs({"flux": files[f"flux/{TAG}.yaml"]})
    }
    assert {"name": PRECHECK} in flux[TAG]["spec"]["dependsOn"]
    assert {"name": "crowdsec"} in flux[PRECHECK]["spec"]["dependsOn"]
    deadline = _job(switched_on[PRECHECK])["spec"]["activeDeadlineSeconds"]
    assert _seconds(flux[PRECHECK]["spec"]["timeout"]) > deadline


def test_a_key_rotation_renames_the_job(switched_on, tmp_path):
    """A Job that kept its name would satisfy `dependsOn` with the old key's pass."""
    rotated = _render_copy(tmp_path, rotate="crowdsec_k8s_bouncer_api_key")
    before = _job(switched_on[PRECHECK])["metadata"]["name"]
    assert _job(rotated[PRECHECK])["metadata"]["name"] != before


def test_the_lapi_fence_admits_the_precheck_on_the_lapi_port_alone():
    """The peer the switched-on Job dials through, on the LAPI port and not AppSec's."""
    policies: list[dict] = [
        as_object(d, "networkpolicy-callers.yaml")
        for d in yaml_fast.safe_load_all(
            render_role_template("netpol-baseline", "networkpolicy-callers.yaml")
        )
    ]
    (policy,) = [p for p in policies if p["metadata"]["name"] == "crowdsec"]
    rules = [
        rule
        for rule in policy["spec"]["ingress"]
        if {"podSelector": {"matchLabels": {"app": PRECHECK}}} in rule.get("from", [])
    ]
    assert len(rules) == 1
    assert [port["port"] for port in rules[0]["ports"]] == [8080]
