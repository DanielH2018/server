"""The crowdsec-jobs sidecar's modules, and the CrowdSec image, run in containers with `docker run`.

The other tests run the modules under the repo's interpreter. These run them where the pod
does: in `k8s_python_image`, with the rendered `/jobs` volume mounted read-only,
the root filesystem read-only, and every capability dropped, as `builder_lib/engine.py:deployment`
runs the sidecar. The AppSec verify and the home allowlist run end to end against stub `cscli`
and `kubectl` binaries, and the home-ips discovery answers `--help` under the same confinement
its CronJob gives it. The real `cscli`,
copied out of the CrowdSec image as the `jobs-cscli` initContainer copies it, must run in the
python image too, which is the linkage this test checks.

The CrowdSec image is built here from the context the renderer writes, so these legs run what
`promote` publishes. One leg starts the engine and a non-root log reader from it on a Docker
network with no way out, where the hub, the version lookup and the Central API all fail.

The `lapi-register` initContainer's script, taken from the rendered Deployment, runs in
that image twice with no network, so no LAPI can answer it. Its database directory
holds the entrypoint's links into the image's read-only `/staging` and no database yet. The
legs check that `cscli machines add` and `cscli allowlists create` work with no LAPI running.

What the sidecar's `cscli` reads from the live engine's
`/etc/crowdsec` and database is checked by the post-landing `--run` in the role's CLAUDE.md.

The `lapi-register` leg records what each cscli run printed as its `job_log` property, which
`k8s/roles/conftest.py` prints to CI's job log when the leg passes.

The Docker legs carry the `image` marker, so the pytest shards deselect them and
`.github/workflows/image-leg.yml` runs them. That workflow is no required check: a red run shows
on the pull request and blocks no merge. The legs skip when `docker` is missing and `CI` is
unset, and fail when `CI` is set. tests/leakguard.py hands an `image`-marked test the real
PATH. Every other test gets leakguard's `docker` shim, which exits 127.

Run: uv run pytest -m image k8s/roles/crowdsec/tests/test_jobs_image.py
"""

import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import time
from types import SimpleNamespace

import pytest
from _helpers import K8S_ROLES
from lib.proc_testing import write_exec
from lib.estate import shared_vars
from _jobs_layout import write_jobs_dir
from _k8s_render import render_role_template, rendered_role_docs
from lib import yaml_fast
from lib.json_types import as_object, as_object_list
from renderer.renderer_lib.images import render_images
from renderer.shadow_diff import stub_vars

# The conftest whose summary hook prints a passed leg's `job_log` property to the job log.
_SPEC = importlib.util.spec_from_file_location(
    "_roles_conftest", K8S_ROLES.parent / "conftest.py"
)
assert _SPEC and _SPEC.loader
_ROLES_CONFTEST = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_ROLES_CONFTEST)
# The property name that hook prints, `JOB_LOG_PROPERTY` there.
JOB_LOG_PROPERTY = "job_log"

_DOCKER_TIMEOUT_S = 300
_STUB_CSCLI = """#!/bin/sh
case "$1" in
  lapi) exit 0 ;;
  appsec-configs) echo '{"appsec-configs": [{"name": "c", "status": "enabled"}]}' ;;
  appsec-rules) echo '{"appsec-rules": [{"name": "r", "status": "enabled"}, {"name": "s", "status": "enabled"}]}' ;;
  *) exit 2 ;;
esac
"""


@pytest.fixture(scope="module")
def docker() -> str:
    found = shutil.which("docker")
    if found is None:
        if os.environ.get("CI"):
            pytest.fail("docker is missing under CI, so the image legs cannot run")
        pytest.skip("docker is missing and CI is unset")
    return found


JOBS_IMAGE = shared_vars()["k8s_python_image"]
CROWDSEC_IMAGE = "crowdsec-under-test"
# The build downloads the rules and their data files, about 60 MB.
_BUILD_TIMEOUT_S = 600


@pytest.fixture(scope="module")
def crowdsec_image(docker, tmp_path_factory) -> str:
    """The CrowdSec image, built from its rendered context."""
    context = tmp_path_factory.mktemp("crowdsec-context")
    built = render_images(stub_vars(), tags=["crowdsec"])["crowdsec"]
    for name, text in built.data.items():
        (context / name).write_text(text)
    done = subprocess.run(
        [docker, "build", "-t", CROWDSEC_IMAGE, str(context)],
        capture_output=True,
        text=True,
        timeout=_BUILD_TIMEOUT_S,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    return CROWDSEC_IMAGE


# The leg cannot set the container's clock, so it passes a stale-after far past this fixed stamp.
_STUB_KUBECTL = """#!/bin/sh
echo '{"data": {"looked_up_at": "2026-10-18T13:05:00Z", "ipv4": "98.42.7.9", "ipv6_prefix": "2601:600:a:b::/64"}}'
"""
_STUB_ALLOWLIST_CSCLI = """#!/bin/sh
case "$2" in
  inspect) echo '{"items": [{"value": "98.42.7.9"}, {"value": "2601:600:a:b::/64"}]}' ;;
  *) exit 2 ;;
esac
"""


def _run_in_jobs_image(
    docker, jobs, tools, *command, env=()
) -> subprocess.CompletedProcess:
    """`command` in the sidecar's image, mounted and confined as the pod runs it."""
    return subprocess.run(
        [
            docker,
            "run",
            "--rm",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--network=none",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            *(arg for pair in env for arg in ("-e", pair)),
            "-v",
            f"{jobs}:/jobs:ro",
            "-v",
            f"{tools}:/tools:ro",
            JOBS_IMAGE,
            *command,
        ],
        capture_output=True,
        text=True,
        timeout=_DOCKER_TIMEOUT_S,
    )


@pytest.fixture
def jobs(tmp_path):
    """The `/jobs` directory as the kubelet writes it from the rendered volume."""
    root = tmp_path / "jobs"
    root.mkdir()
    return write_jobs_dir(root)


@pytest.mark.image
def test_the_appsec_verify_runs_in_the_jobs_image_against_a_stub_cscli(
    docker, jobs, tmp_path
):
    tools = tmp_path / "tools"
    tools.mkdir()
    write_exec(tools / "cscli", _STUB_CSCLI)
    proc = _run_in_jobs_image(docker, jobs, tools, "python3", "/jobs/appsec_verify.py")
    assert (proc.returncode, proc.stdout) == (
        0,
        "1 appsec-configs enabled, 2 enabled rules loaded\n",
    ), proc.stderr
    for script in (
        "crowdsec_jobs.py",
        "remote_allowlist.py",
        "bouncer_prune.py",
        "home_allowlist.py",
        "home_ips_discover.py",
    ):
        proc = _run_in_jobs_image(
            docker, jobs, tools, "python3", f"/jobs/{script}", "--help"
        )
        assert proc.returncode == 0, (script, proc.stderr)


@pytest.mark.image
def test_the_home_allowlist_runs_in_the_jobs_image_against_stub_tools(
    docker, jobs, tmp_path
):
    tools = tmp_path / "tools"
    tools.mkdir()
    write_exec(tools / "kubectl", _STUB_KUBECTL)
    write_exec(tools / "cscli", _STUB_ALLOWLIST_CSCLI)
    proc = _run_in_jobs_image(
        docker,
        jobs,
        tools,
        "python3",
        "/jobs/home_allowlist.py",
        env=(
            "HOME_IPS_CONFIGMAP=crowdsec-home-ips",
            "HOME_IPS_STALE_AFTER_S=999999999",
        ),
    )
    assert (proc.returncode, proc.stdout) == (0, "home IPs unchanged\n"), proc.stderr


@pytest.mark.image
def test_the_engines_cscli_runs_in_the_jobs_image(
    docker, crowdsec_image, jobs, tmp_path
):
    tools = tmp_path / "tools"
    tools.mkdir()
    created = subprocess.run(
        [docker, "create", crowdsec_image],
        capture_output=True,
        text=True,
        timeout=_DOCKER_TIMEOUT_S,
        check=True,
    ).stdout.strip()
    try:
        subprocess.run(
            [docker, "cp", f"{created}:/usr/local/bin/cscli", str(tools / "cscli")],
            capture_output=True,
            timeout=_DOCKER_TIMEOUT_S,
            check=True,
        )
    finally:
        subprocess.run([docker, "rm", created], capture_output=True, timeout=60)
    proc = _run_in_jobs_image(docker, jobs, tools, "/tools/cscli", "version")
    assert proc.returncode == 0, proc.stderr
    # cscli prints `version: v1.8.1-909b5157` at the pinned digest: lower case, then its tag.
    assert "version: v" in (proc.stdout + proc.stderr).lower()


def _lapi_register_command() -> list[str]:
    deployments: list[dict] = as_object_list(
        list(
            yaml_fast.safe_load_all(render_role_template("crowdsec", "deployment.yaml"))
        ),
        "crowdsec deployment.yaml",
    )
    [deployment] = deployments
    [init] = [
        c
        for c in deployment["spec"]["template"]["spec"]["initContainers"]
        if c["name"] == "lapi-register"
    ]
    return init["command"]


def _seed_etc(etc) -> None:
    """Install the config Secret's files into `etc` where config-install puts them.

    crowdsec-etc is an emptyDir, so lapi-register reads exactly this set and no config.yaml.
    discord.yaml is left out: it carries the webhook, and `cscli machines` never reads it.
    """
    docs: list[dict] = as_object_list(
        list(
            yaml_fast.safe_load_all(
                render_role_template("crowdsec", "config-secret.yaml")
            )
        ),
        "crowdsec config-secret.yaml",
    )
    [seed] = [
        doc["stringData"]
        for doc in docs
        if doc["metadata"]["name"] == "crowdsec-config"
    ]
    enrich = etc / "parsers" / "s02-enrich"
    enrich.mkdir(parents=True)
    # Modes set rather than left to the umask: root with every capability dropped reads these
    # through `other` bits.
    for directory in (etc, etc / "parsers", enrich):
        directory.chmod(0o755)
    for name, directory in (
        ("acquis.yaml", etc),
        ("profiles.yaml", etc),
        ("whitelist.yaml", enrich),
        ("trusted-remote-whitelist.yaml", enrich),
    ):
        (directory / name).write_text(seed[name])
        (directory / name).chmod(0o644)


def _lapi_machines() -> set[str]:
    group_vars = shared_vars()
    defaults: dict = as_object(
        yaml_fast.safe_load((K8S_ROLES / "crowdsec/defaults/main.yml").read_text()),
        "crowdsec defaults/main.yml",
    )
    return {
        *group_vars["crowdsec_k8s_sidecar_agents"].values(),
        *defaults["crowdsec_k8s_node_agent_machines"],
        "crowdsec-verify",
    }


# The image entrypoint's own loop over the staged data files (docker_start.sh).
_ENTRYPOINT_LINKS = """
for target in /staging/var/lib/crowdsec/data/*; do
  case "${target##*/}" in crowdsec.db*) continue ;; esac
  ln -s "$target" "/var/lib/crowdsec/data/${target##*/}"
done
"""


def _run_in_engine_image(docker, data, etc, *command) -> subprocess.CompletedProcess:
    """`command` in the engine's image, mounted and confined as the initContainer runs it."""
    entrypoint, *args = command
    return subprocess.run(
        [
            docker,
            "run",
            "--rm",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--network=none",
            "--tmpfs=/tmp",
            "-e",
            "AGENT_PASSWORD=a-test-password-0",
            "-v",
            f"{data}:/var/lib/crowdsec/data",
            "-v",
            f"{etc}:/etc/crowdsec:ro",
            f"--entrypoint={entrypoint}",
            CROWDSEC_IMAGE,
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=_DOCKER_TIMEOUT_S,
    )


@pytest.mark.image
def test_the_lapi_register_init_runs_against_a_fresh_database_with_no_lapi(
    docker, crowdsec_image, tmp_path, record_property
):
    # fact: k8s/roles/crowdsec/CLAUDE.md#The `lapi-register` initContainer holds the LAPI down if it fails
    # The pod's /etc/crowdsec holds the seed and no config.yaml when lapi-register runs; cscli opens
    # profiles.yaml before any `machines` command.
    etc = tmp_path / "etc"
    etc.mkdir()
    _seed_etc(etc)
    # Root with every capability dropped writes only where the mode lets `other` write.
    data = tmp_path / "data"
    data.mkdir()
    data.chmod(0o777)
    # The live claim's shape: the entrypoint has linked every staged data entry but the database, so
    # cscli reaches `trace` through a link into the read-only root.
    linked = _run_in_engine_image(docker, data, etc, "/bin/sh", "-c", _ENTRYPOINT_LINKS)
    assert linked.returncode == 0, linked.stderr
    command = _lapi_register_command()
    first = _run_in_engine_image(docker, data, etc, *command)
    assert first.returncode == 0, first.stderr
    again = _run_in_engine_image(docker, data, etc, *command)
    assert (again.returncode, again.stdout) == (0, ""), again.stderr
    listed = _run_in_engine_image(
        docker,
        data,
        etc,
        *("cscli", "-c", "/staging/etc/crowdsec/config.yaml"),
        *("machines", "list", "-o", "raw"),
    )
    assert listed.returncode == 0, listed.stderr
    machines = {line.split(",")[0] for line in listed.stdout.splitlines()[1:]}
    assert machines == _lapi_machines()
    # cscli lists allowlists only through the LAPI, so the database is read here; its file is root's
    # at 0640.
    subprocess.run(
        [docker, "run", "--rm", "-v", f"{data}:/data", "--entrypoint=chmod"]
        + [CROWDSEC_IMAGE, "-R", "a+rX", "/data"],
        capture_output=True,
        timeout=_DOCKER_TIMEOUT_S,
        check=True,
    )
    # Closed by hand: a connection's `with` commits but never closes, and its ResourceWarning fires
    # inside a later test.
    db = sqlite3.connect(data / "crowdsec.db")
    try:
        allowlists = {name for (name,) in db.execute("select name from allow_lists")}
    finally:
        db.close()
    assert allowlists == {"home-ips", "remote-ips"}
    record_property(
        JOB_LOG_PROPERTY,
        f"image: {CROWDSEC_IMAGE}\n"
        f"first run rc={first.returncode}\n{first.stdout}{first.stderr}"
        f"second run rc={again.returncode}\n{again.stdout}{again.stderr}"
        f"machines list -o raw rc={listed.returncode}\n{listed.stdout}"
        f"allow_lists: {sorted(allowlists)}",
    )


_START_DEADLINE_S = 180
_SSHD_LINE = "Dec 24 12:00:00 host sshd[1]: Failed password for root from 203.0.113.7 port 22 ssh2\n"


@pytest.fixture
def cut_off_network(docker):
    """A Docker network whose containers reach each other and nothing else."""
    name = "crowdsec-cut-off"
    subprocess.run(
        [docker, "network", "create", "--internal", name], check=True, timeout=60
    )
    yield name
    subprocess.run(
        [docker, "rm", "-f", "crowdsec", "reader"], capture_output=True, timeout=60
    )
    subprocess.run([docker, "network", "rm", name], check=True, timeout=60)


def _rendered_env(workload: str, container: str) -> dict[str, str]:
    """The literal env of one container of the role's own workloads."""
    for _role, _file, doc in rendered_role_docs("crowdsec"):
        if doc["kind"] in ("Deployment", "DaemonSet"):
            for c in doc["spec"]["template"]["spec"]["containers"]:
                if (doc["metadata"]["name"], c["name"]) == (workload, container):
                    return {e["name"]: e["value"] for e in c["env"] if "value" in e}
    raise AssertionError(f"{workload}/{container} did not render")


def _start_offline(docker, network, name, etc, env, *args) -> None:
    """Start the image's own entrypoint as container `name`, on a read-only root."""
    subprocess.run(
        [
            docker,
            "run",
            "-d",
            f"--name={name}",
            f"--network={network}",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--tmpfs=/tmp:mode=1777",
            "--tmpfs=/var/lib/crowdsec/data:mode=1777",
            "-v",
            f"{etc}:/etc/crowdsec",
            *(arg for k, v in env.items() for arg in ("-e", f"{k}={v}")),
            *args,
            CROWDSEC_IMAGE,
        ],
        capture_output=True,
        check=True,
        timeout=_DOCKER_TIMEOUT_S,
    )


def _exec(docker, name, *command) -> subprocess.CompletedProcess:
    return subprocess.run(
        [docker, "exec", name, *command], capture_output=True, text=True, timeout=60
    )


def _wait_until(docker, name, *command) -> str:
    """What `command` prints in container `name`, once it exits 0."""
    deadline = time.monotonic() + _START_DEADLINE_S
    while True:
        done = _exec(docker, name, *command)
        if done.returncode == 0:
            return done.stdout
        if time.monotonic() > deadline:
            logs = subprocess.run(
                [docker, "logs", name], capture_output=True, text=True, timeout=60
            )
            pytest.fail(f"{name}: {done.stderr}\n{(logs.stdout + logs.stderr)[-3000:]}")
        time.sleep(2)


@pytest.mark.image
def test_the_engine_and_a_non_root_reader_start_and_parse_with_no_internet(
    docker, crowdsec_image, cut_off_network, tmp_path
):
    # fact: k8s/roles/crowdsec/CLAUDE.md#One image runs every CrowdSec container, and its baked rules let it start with no internet
    machine = {"AGENT_USERNAME": "reader", "AGENT_PASSWORD": "a-test-password-0"}
    configs = {}
    for name in ("engine", "reader"):
        configs[name] = tmp_path / name
        configs[name].mkdir()
        configs[name].chmod(0o777)
    log = tmp_path / "auth.log"
    log.write_text("")
    log.chmod(0o644)
    (configs["engine"] / "acquis.yaml").write_text(
        "source: appsec\nlisten_addr: 0.0.0.0:7422\n"
        "appsec_config: crowdsecurity/appsec-default\nlabels:\n  type: appsec\n"
    )
    (configs["reader"] / "acquis.yaml").write_text(
        "source: file\nfilenames: [/logs/auth.log]\nlabels:\n  type: syslog\n"
    )

    _start_offline(
        docker,
        cut_off_network,
        "crowdsec",
        configs["engine"],
        {
            "COLLECTIONS": _rendered_env("crowdsec", "crowdsec")["COLLECTIONS"],
            **machine,
        },
        *("--cap-add=CHOWN", "--cap-add=DAC_OVERRIDE"),
        *("--cap-add=SETUID", "--cap-add=SETGID"),
    )
    _wait_until(docker, "crowdsec", "cscli", "lapi", "status")
    reader = _rendered_env("crowdsec-node-agent", "crowdsec-agent")
    _start_offline(
        docker,
        cut_off_network,
        "reader",
        configs["reader"],
        {
            **{
                k: reader[k]
                for k in ("COLLECTIONS", "DISABLE_LOCAL_API", "LOCAL_API_URL")
            },
            **machine,
        },
        *("--user=65532:65532", "-v", f"{log}:/logs/auth.log:ro"),
    )
    _wait_until(docker, "reader", "wget", "-qO-", "http://127.0.0.1:6060/metrics")
    with log.open("a") as f:
        f.write(_SSHD_LINE)

    _wait_until(
        docker,
        "reader",
        *(
            "sh",
            "-c",
            "wget -qO- http://127.0.0.1:6060/metrics | grep cs_parser_hits_ok",
        ),
    )
    rules = json.loads(
        _exec(docker, "crowdsec", "cscli", "appsec-rules", "list", "-o", "json").stdout
    )["appsec-rules"]
    assert "crowdsecurity/base-config" in {rule["name"] for rule in rules}
    assert _exec(docker, "crowdsec", "cscli", "capi", "status").returncode != 0


def test_a_passed_legs_job_log_is_printed_under_its_node_id():
    report = SimpleNamespace(
        nodeid="t.py::leg", user_properties=[(JOB_LOG_PROPERTY, "rc=0\nadded")]
    )
    lines = _ROLES_CONFTEST.job_log_lines([report])
    assert lines == ["--- job log: t.py::leg", "rc=0", "added"]


def test_another_property_prints_nothing():
    report = SimpleNamespace(nodeid="t.py::leg", user_properties=[("other", "x")])
    assert _ROLES_CONFTEST.job_log_lines([report]) == []
