"""ghcr-mirror-pull.sh reports whether a node's ghcr.io mirror serves nut's manifest.

The script runs as the node-exporter DaemonSet's `ghcr-mirror-pull` sidecar and writes a
textfile check file the exporter reads from a third `--collector.textfile.directory`. These
tests run it once under `sh` against a local HTTP server standing in for the mirror, with
busybox's wget, the one the sidecar's image runs: GNU wget sends only the last of several
`Accept` headers. They read the rendered DaemonSet and nut's ConfigMap for the wiring.

Run: uv run pytest k8s/roles/node-exporter/tests/test_ghcr_mirror_pull.py
"""

import re
import shutil
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from _helpers import K8S_ROLES
from _k8s_render import rendered_k8s_text
from lib import yaml_fast
from lib.json_types import as_object
from lib.proc_testing import run

SCRIPT = K8S_ROLES / "node-exporter" / "files" / "ghcr-mirror-pull.sh"
RULES = K8S_ROLES / "observability" / "files" / "rules" / "registry.yaml"
SERVED = "/v2/danielh2018/nut/manifests/sha-0123456789ab"
# The same manifest as zot serves it, under its ghcr.io prefix.
SERVED_UNDER_PREFIX = "/v2/ghcr/danielh2018/nut/manifests/sha-0123456789ab"
DIGEST = "sha256:" + "a" * 64
BY_DIGEST = f"/v2/danielh2018/nut/manifests/{DIGEST}"
BY_DIGEST_UNDER_PREFIX = f"/v2/ghcr/danielh2018/nut/manifests/{DIGEST}"
# nut's image is a single Docker manifest, not an index.
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
# A port nothing listens on: the endpoint of the side of the node split a test must not use.
DEAD = "http://127.0.0.1:9"


class _Mirror(BaseHTTPRequestHandler):
    """Serves nut's manifest by tag and by digest to a request whose Accept admits it."""

    first_accept_line_only = False
    names_the_digest = True
    serves_by_digest = True

    def do_GET(self) -> None:
        lines = self.headers.get_all("Accept") or []
        if self.first_accept_line_only:
            lines = lines[:1]
        paths = (SERVED, SERVED_UNDER_PREFIX)
        if self.serves_by_digest:
            paths += (BY_DIGEST, BY_DIGEST_UNDER_PREFIX)
        ok = DOCKER_MANIFEST in ",".join(lines) and self.path in paths
        self.send_response(200 if ok else 404)
        if ok:
            self.send_header("Content-Type", DOCKER_MANIFEST)
            if self.names_the_digest:
                self.send_header("Docker-Content-Digest", DIGEST)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


class _FirstLineRelay(_Mirror):
    """A relay that forwards only the first Accept line upstream."""

    first_accept_line_only = True


class _NoDigestMirror(_Mirror):
    names_the_digest = False


class _TagOnlyMirror(_Mirror):
    """Serves the tag and answers 404 for every fetch by digest."""

    serves_by_digest = False


def _serve(handler: type[BaseHTTPRequestHandler]) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def mirror() -> Iterator[str]:
    yield from _serve(_Mirror)


@pytest.fixture(scope="module")
def relay() -> Iterator[str]:
    yield from _serve(_FirstLineRelay)


@pytest.fixture(scope="module")
def digestless() -> Iterator[str]:
    yield from _serve(_NoDigestMirror)


@pytest.fixture(scope="module")
def tag_only() -> Iterator[str]:
    yield from _serve(_TagOnlyMirror)


@pytest.fixture()
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    target, out = tmp_path / "target", tmp_path / "out"
    target.mkdir()
    out.mkdir()
    (target / "repository").write_text("danielh2018/nut")
    (target / "tag").write_text("sha-0123456789ab")
    return target, out


def _write_once(
    target: Path, out: Path, node: str, local: str, remote: str, **extra: str
) -> dict[str, str]:
    """Run the script once on `node`, with daniel-box as the registry node."""
    # leakguard shims a system wget; this one only talks to the loopback mirror.
    bin_dir = target.parent / "bin"
    bin_dir.mkdir(exist_ok=True)
    if not (bin_dir / "wget").exists():
        busybox = shutil.which("busybox")
        assert busybox is not None, "these tests need busybox, for its wget"
        (bin_dir / "wget").symlink_to(busybox)
    env = {
        "NODE_NAME": node,
        "REGISTRY_NODE": "daniel-box",
        "LOCAL_ENDPOINT": local,
        "REMOTE_ENDPOINT": remote,
        "TARGET_DIR": str(target),
        "TEXTFILE_DIR": str(out),
        "TIMEOUT_S": "5",
        "ONCE": "1",
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        **extra,
    }
    result = run(["sh", str(SCRIPT)], env=env, check=False)
    assert result.returncode == 0, result.stderr
    assert [p.name for p in out.iterdir()] == ["ghcr-mirror-pull.prom"]
    assert (out / "ghcr-mirror-pull.prom").stat().st_mode & 0o777 == 0o644
    text = (out / "ghcr-mirror-pull.prom").read_text()
    return dict(
        line.rsplit(" ", 1) for line in text.splitlines() if not line.startswith("#")
    )


SUCCESS = 'homelab_check_success{check="ghcr-mirror-pull"}'


def test_a_served_manifest_keeps_the_check_green_on_each_side_of_the_node_split(
    dirs, mirror
):
    target, out = dirs
    assert _write_once(target, out, "daniel-box", mirror, DEAD)[SUCCESS] == "1"
    assert _write_once(target, out, "daniel-server", DEAD, mirror)[SUCCESS] == "1"


@pytest.mark.parametrize(
    ("node", "side"), [("daniel-server", "REMOTE"), ("daniel-box", "LOCAL")]
)
def test_the_nodes_prefix_is_prepended_to_the_repository(dirs, mirror, node, side):
    target, out = dirs
    endpoints = (mirror, DEAD) if side == "LOCAL" else (DEAD, mirror)
    good = _write_once(target, out, node, *endpoints, **{f"{side}_PREFIX": "ghcr/"})
    assert good[SUCCESS] == "1"
    bad = _write_once(target, out, node, *endpoints, **{f"{side}_PREFIX": "lscr/"})
    assert bad[SUCCESS] == "0"


def test_a_refused_endpoint_turns_the_check_red(dirs, mirror):
    target, out = dirs
    assert _write_once(target, out, "daniel-server", mirror, DEAD)[SUCCESS] == "0"


def test_a_tag_the_mirror_does_not_serve_turns_the_check_red(dirs, mirror):
    target, out = dirs
    (target / "tag").write_text("sha-ffffffffffff")
    assert _write_once(target, out, "daniel-server", DEAD, mirror)[SUCCESS] == "0"


def test_a_mirror_that_honours_only_the_first_accept_line_turns_the_check_red(
    dirs, relay
):
    # fact: k8s/roles/node-exporter/CLAUDE.md#The textfile collector directory
    target, out = dirs
    assert _write_once(target, out, "daniel-server", DEAD, relay)[SUCCESS] == "0"


def test_a_mirror_that_404s_every_digest_fetch_turns_the_check_red(dirs, tag_only):
    target, out = dirs
    assert _write_once(target, out, "daniel-server", DEAD, tag_only)[SUCCESS] == "0"


def test_a_manifest_served_with_no_digest_turns_the_check_red(dirs, digestless):
    target, out = dirs
    assert _write_once(target, out, "daniel-server", DEAD, digestless)[SUCCESS] == "0"


def test_a_missing_tag_file_writes_a_red_verdict_rather_than_none(dirs, mirror):
    target, out = dirs
    (target / "tag").unlink()
    assert _write_once(target, out, "daniel-server", DEAD, mirror)[SUCCESS] == "0"


def test_both_not_reporting_rules_carry_the_scripts_deadline(dirs, mirror):
    target, out = dirs
    deadline = _write_once(target, out, "daniel-server", DEAD, mirror)[
        'homelab_check_deadline_seconds{check="ghcr-mirror-pull"}'
    ]
    rule_file: dict = as_object(yaml_fast.safe_load(RULES.read_text()), RULES.name)
    [group] = rule_file["groups"]
    exprs = [
        r["expr"]
        for r in group["rules"]
        if r.get("alert") == "GhcrMirrorPullNotReporting"
    ]
    assert len(exprs) == 2
    for expr in exprs:
        assert re.findall(r"> (\d+)", expr) == [deadline]
        assert re.findall(r"\[(\d+)s\]", expr) == [deadline]


def test_the_daemonset_reads_the_tag_nut_renders_and_the_exporter_reads_its_file():
    daemonsets: list[dict] = [
        as_object(d, "daemonset.yaml.j2")
        for d in yaml_fast.safe_load_all(
            rendered_k8s_text("node-exporter", "daemonset.yaml.j2")
        )
        if d
    ]
    [ds] = daemonsets
    pod = ds["spec"]["template"]["spec"]
    containers = {c["name"]: c for c in pod["containers"]}
    sidecar, exporter = containers["ghcr-mirror-pull"], containers["node-exporter"]
    assert sidecar["command"][-1].strip() == SCRIPT.read_text().strip()
    volumes = {v["name"]: v for v in pod["volumes"]}
    mounts = {m["mountPath"]: m["name"] for m in sidecar["volumeMounts"]}
    [read] = [
        m
        for m in exporter["volumeMounts"]
        if m["name"] == mounts["/ghcr-mirror-textfile"]
    ]
    assert f"--collector.textfile.directory={read['mountPath']}" in exporter["args"]
    probe = volumes[mounts["/ghcr-mirror-probe"]]["configMap"]
    assert probe["optional"] is True

    config_maps: list[dict] = [
        as_object(d, "ghcr-mirror-probe-configmap.yaml.j2")
        for d in yaml_fast.safe_load_all(
            rendered_k8s_text("nut", "ghcr-mirror-probe-configmap.yaml.j2")
        )
        if d
    ]
    [config_map] = config_maps
    deployments: list[dict] = [
        as_object(d, "deployment.yaml.j2")
        for d in yaml_fast.safe_load_all(rendered_k8s_text("nut", "deployment.yaml.j2"))
        if d
    ]
    [nut] = deployments
    assert config_map["metadata"]["name"] == probe["name"]
    image = nut["spec"]["template"]["spec"]["containers"][0]["image"]
    assert image.endswith(f"/nut:{config_map['data']['tag']}")
