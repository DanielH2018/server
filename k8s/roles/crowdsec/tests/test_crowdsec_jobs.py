"""The crowdsec-jobs sidecar's scheduler, and the pod layout it runs from.

`files/crowdsec_jobs.py` runs the bouncer prune and the home allowlist in the crowdsec pod, each
on its schedule. The first tests drive its schedule and its verdict handling with stubs. The last ones read the rendered Deployment and
ConfigMap, build the sidecar's `/jobs` directory exactly as the kubelet mounts it, and run every
module from it, so a module the ConfigMap stops carrying fails here rather than in the pod.

Run: uv run pytest k8s/roles/crowdsec/tests/test_crowdsec_jobs.py
"""

import subprocess
import sys

import pytest
from _jobs_layout import crowdsec_pod, jobs_configmaps, write_jobs_dir
from _k8s_render import render_role_template
from lib import check_exporter, yaml_fast
from lib.json_types import as_object_list

import bouncer_prune
import crowdsec_jobs as cj
import home_allowlist

JOBS = {job.tag: job for job in cj.JOBS}


def _minutes(tag: str) -> list[int]:
    return [minute for minute in range(60) if cj.due(JOBS[tag], minute)]


def test_the_home_allowlist_runs_two_minutes_after_each_discovery_slot(cronjob):
    # The CronJob writes at minutes 0, 5, ...; the kubelet refreshes the mounted ConfigMap about
    # once a minute, so the job reads two minutes later.
    period = int(cronjob["spec"]["schedule"].split()[0].removeprefix("*/"))
    assert _minutes("crowdsec-home-allowlist") == list(range(2, 60, period))


def test_a_job_that_hangs_twice_reports_inside_its_deadline():
    for job in cj.JOBS:
        assert job.timeout_s < job.period * 60, job.tag
        # A slot lost to the second run starts the next one a period later.
        two_runs = 2 * job.timeout_s + cj.RECHECK_S
        deadline_s = job.period * 60 * check_exporter.DEADLINE_PERIODS
        assert job.period * 60 + two_runs < deadline_s, job.tag


def _run(job_tag, *codes, stdout="", raises=None):
    """Runs one job whose child exits with each of `codes` in turn, or raises `raises`.

    Returns:
        (code, printed, exported, slept)
    """
    left = list(codes)
    printed, exported, slept = [], [], []

    def runner(argv, **kwargs):
        assert argv == [sys.executable, str(cj.JOBS_DIR / JOBS[job_tag].script)]
        assert kwargs["timeout"] == JOBS[job_tag].timeout_s
        if raises:
            raise raises
        return subprocess.CompletedProcess(argv, left.pop(0), stdout)

    rc = cj.run_job(
        JOBS[job_tag],
        runner=runner,
        out=printed.append,
        export=lambda tag, ok, at: exported.append((tag, ok)),
        sleep=slept.append,
    )
    assert left == []
    return rc, printed, exported, slept


def test_a_clean_run_prints_up_with_its_last_line_and_exports_success():
    rc, printed, exported, _ = _run(
        "crowdsec-home-allowlist", 0, stdout="noise\nhome IPs unchanged\n"
    )
    assert rc == 0
    assert printed == ["crowdsec-home-allowlist: status=up home IPs unchanged"]
    assert exported == [("crowdsec-home-allowlist", True)]


def test_a_failed_run_prints_down_and_logs_the_lines_above_its_summary():
    rc, printed, exported, _ = _run(
        "crowdsec-home-allowlist",
        1,
        1,
        stdout="Traceback line\nIPv6: 2 distinct global /64s\n",
    )
    assert rc == 1
    assert printed == [
        "crowdsec-home-allowlist: Traceback line",
        "crowdsec-home-allowlist: running again in 30s, "
        "first run: IPv6: 2 distinct global /64s",
        "crowdsec-home-allowlist: Traceback line",
        "crowdsec-home-allowlist: status=down IPv6: 2 distinct global /64s",
    ]
    assert exported == [("crowdsec-home-allowlist", False)]


def test_one_failed_run_exports_no_failure():
    rc, _, exported, slept = _run("crowdsec-home-allowlist", 1, 0, stdout="x\n")
    assert (rc, exported, slept) == (
        0,
        [("crowdsec-home-allowlist", True)],
        [cj.RECHECK_S],
    )


def test_a_run_past_its_timeout_is_down():
    _, printed, exported, _ = _run(
        "crowdsec-home-allowlist",
        raises=subprocess.TimeoutExpired(cmd="x", timeout=1),
    )
    assert printed[-1] == (
        "crowdsec-home-allowlist: status=down "
        "home_allowlist.py killed after its 180s timeout"
    )
    assert exported == [("crowdsec-home-allowlist", False)]


def test_a_failed_call_in_a_job_names_its_verb_and_never_the_address(
    monkeypatch, capsys
):
    def main():
        raise subprocess.CalledProcessError(
            1,
            [
                "/tools/cscli",
                "allowlists",
                "add",
                "home-ips",
                "203.0.113.9",
                "-d",
                "home",
            ],
            stderr="level=info msg=starting\nlevel=fatal msg=database is locked\n",
        )

    monkeypatch.setattr(sys, "argv", ["home_allowlist.py"])
    with pytest.raises(SystemExit) as exited:
        cj.entrypoint(main, __doc__)
    assert exited.value.code == 1
    assert capsys.readouterr().err == (
        "cscli allowlists add failed rc=1: level=fatal msg=database is locked\n"
    )


class _Alive:
    def __init__(self, alive):
        self.alive = alive

    def is_alive(self):
        return self.alive


def test_a_job_still_running_at_its_next_slot_is_skipped():
    started, printed = [], []

    def start(job):
        started.append(job.tag)
        return _Alive(True)

    running: dict[str, cj.Running] = {"crowdsec-home-allowlist": _Alive(True)}
    # Minute 17 is a slot of both jobs.
    cj.tick(17, running, start=start, out=printed.append)
    assert started == ["crowdsec-bouncer-prune"]
    assert printed == [
        "crowdsec-home-allowlist: skipped minute 17, the previous run is still going"
    ]
    running["crowdsec-home-allowlist"] = _Alive(False)
    cj.tick(22, running, start=start)
    assert started == ["crowdsec-bouncer-prune", "crowdsec-home-allowlist"]


def test_no_job_starts_in_the_startup_grace():
    # The clock starts at 13:00:30 UTC and wakes 1 ms early once, which sleeps again. The slot at
    # 13:02 falls inside the grace.
    now = [1792303230.0]
    wakes = iter([-0.001])

    def sleep(seconds):
        now[0] += seconds + next(wakes, 0.0)

    started = []

    def start(job):
        started.append((job.tag, int(now[0] // 60) % 60))
        return _Alive(False)

    cj.main(clock=lambda: now[0], sleep=sleep, start=start, minutes=7)
    assert started == [("crowdsec-home-allowlist", 7)]


def test_a_late_wake_still_runs_the_minute_it_slept_to():
    # From 13:06:30 the sleep to 13:07 overshoots by 61 s and wakes at 13:08:01; the clock reads
    # minute 8, but the boundary slept to is minute 7.
    now = [1792328790.0]
    wakes = iter([61.0])

    def sleep(seconds):
        now[0] += seconds + next(wakes, 0.0)

    started = []

    def start(job):
        started.append(job.tag)
        return _Alive(False)

    cj.main(clock=lambda: now[0], sleep=sleep, start=start, minutes=2, grace_s=0)
    assert started == ["crowdsec-home-allowlist"]


@pytest.fixture(scope="module")
def cronjob():
    [doc] = yaml_fast.safe_load_all(
        render_role_template("crowdsec", "home-ips-cronjob.yaml")
    )
    return doc


@pytest.fixture(scope="module")
def pod() -> dict:
    return crowdsec_pod()


def _mounts(container):
    return {m["mountPath"]: m["name"] for m in container["volumeMounts"]}


def test_the_sidecar_runs_the_scheduler_from_the_configmap_with_the_tools_the_modules_name(
    pod,
):
    [sidecar] = [c for c in pod["containers"] if c["name"] == "crowdsec-jobs"]
    assert sidecar["command"] == ["python3", "/jobs/crowdsec_jobs.py"]
    volumes = {v["name"]: v for v in pod["volumes"]}
    mounts = _mounts(sidecar)
    assert volumes[mounts["/jobs"]]["configMap"]["name"] == "crowdsec-jobs"
    # The paths each module runs its binaries from are the copies the initContainers make.
    copies = {
        c["command"][-1]: _mounts(c)["/tools"]
        for c in pod["initContainers"]
        if c["name"].startswith("jobs-")
    }
    for path in (bouncer_prune.CSCLI, home_allowlist.CSCLI):
        assert copies[path] == mounts["/tools"]
    # The engine's config and database, which cscli reads in the sidecar as in the engine.
    [engine] = [c for c in pod["containers"] if c["name"] == "crowdsec"]
    for path in ("/etc/crowdsec", "/var/lib/crowdsec/data"):
        assert mounts[path] == _mounts(engine)[path]


def test_the_engines_trace_link_resolves_to_a_writable_directory_in_the_sidecar(pod):
    # cscli creates its trace directory through the engine image's /staging link on every call, so
    # the sidecar mounts a directory there.
    [sidecar] = [c for c in pod["containers"] if c["name"] == "crowdsec-jobs"]
    [mount] = [
        m
        for m in sidecar["volumeMounts"]
        if m["mountPath"] == "/staging/var/lib/crowdsec/data/trace"
    ]
    assert not mount.get("readOnly")
    volumes = {v["name"]: v for v in pod["volumes"]}
    assert "emptyDir" in volumes[mount["name"]]


def test_the_pod_holds_no_kubernetes_token(pod):
    assert pod["automountServiceAccountToken"] is False
    assert pod["serviceAccountName"] == "default"
    assert not [v for v in pod["volumes"] if "serviceAccountToken" in str(v)]


def test_the_home_allowlist_reads_the_configmap_the_cronjob_writes(pod, cronjob):
    [sidecar] = [c for c in pod["containers"] if c["name"] == "crowdsec-jobs"]
    volumes = {v["name"]: v for v in pod["volumes"]}
    mounted = volumes[_mounts(sidecar)[str(home_allowlist.LOOKUP_DIR)]]
    [discovery] = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"][
        "containers"
    ]
    env = {e["name"]: e.get("value") for e in discovery["env"]}
    assert mounted["configMap"]["name"] == env["HOME_IPS_CONFIGMAP"]
    assert {e["name"]: e.get("value") for e in sidecar["env"]}[
        "PYTHONUNBUFFERED"
    ] == "1"


def test_every_module_imports_from_the_pods_mounted_layout(tmp_path):
    write_jobs_dir(tmp_path)
    assert {job.script for job in cj.JOBS} <= set(jobs_configmaps()["crowdsec-jobs"])
    # `--help` exits after every module-level import has run, so exit 0 proves the import closure
    # resolves from the mounted files alone.
    # `-S` drops the venv's site-packages (the pod's python image has no wheels); `-E` and `-s` drop
    # PYTHONPATH and the user site.
    for script in ["crowdsec_jobs.py", *(job.script for job in cj.JOBS)]:
        proc = subprocess.run(
            [sys.executable, "-E", "-s", "-S", str(tmp_path / script), "--help"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, (script, proc.stderr)


def test_the_discovery_imports_from_the_files_its_cronjob_mounts(cronjob, tmp_path):
    """The CronJob mounts some keys of the crowdsec-jobs ConfigMap; the module needs no other."""
    data = jobs_configmaps()["crowdsec-jobs"]
    pod = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    [volume] = pod["volumes"]
    assert volume["configMap"]["name"] == "crowdsec-jobs"
    for item in volume["configMap"]["items"]:
        (tmp_path / item["path"]).write_text(data[item["key"]])
    [container] = pod["containers"]
    assert container["command"] == ["python3", "/jobs/home_ips_discover.py"]
    proc = subprocess.run(
        [
            sys.executable,
            "-E",
            "-s",
            "-S",
            str(tmp_path / "home_ips_discover.py"),
            "--help",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr


def test_the_discovery_runs_on_the_host_network_of_the_primary_node(cronjob):
    pod = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert pod["hostNetwork"] is True
    assert pod["dnsPolicy"] == "ClusterFirstWithHostNet"
    assert pod["nodeSelector"] == {"kubernetes.io/hostname": "daniel-box"}


def test_the_home_ips_configmap_renders_no_field_the_cronjob_writes():
    """A key in the render would be reset on every deploy, clobbering the CronJob's lookup."""
    configmaps: list[dict] = as_object_list(
        list(
            yaml_fast.safe_load_all(
                render_role_template("crowdsec", "home-ips-configmap.yaml")
            )
        ),
        "home-ips-configmap.yaml",
    )
    [configmap] = configmaps
    assert configmap["metadata"]["name"] == "crowdsec-home-ips"
    assert configmap.keys().isdisjoint({"data", "binaryData"})
