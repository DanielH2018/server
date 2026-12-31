"""The etcd restore drill's verification thresholds.

`hosts/components/hypervisor/files/etcd-drill-guest-run.sh` restores a snapshot into a throwaway
data-dir, brings up a scratch API server on it, and then asserts the object graph came back. These
tests feed it a degraded snapshot and confirm it refuses.

The script's `BASH_SOURCE` guard returns before argument parsing, the root check and the live S3
credentials when it is sourced, so a test can call one of its functions. A stub `k3s` function
stands in for the real `kubectl get ... | wc -l` pipeline: it reports the counts the test hands it.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest
from _helpers import REPO
from lib.proc_testing import fake_bin, path_with, run, write_exec

_SCRIPT = REPO / "hosts/components/hypervisor/files/etcd-drill-guest-run.sh"


def _run_verify(ns: int, deploys: int, pvcs: int) -> subprocess.CompletedProcess:
    """Source the drill script and call verify_restored_objects() against a stub kubectl.

    The stub answers `k3s kubectl --kubeconfig ... get <resource> [-A] --no-headers` by printing
    `ns`/`deploys`/`pvcs` lines for namespaces/deployments/pvc respectively (secrets and crds are
    fixed at 1 line — this test is only about the three thresholds that gate the drill). Each
    line stands for one object, since the real check only ever counts `wc -l` output.
    """
    script = f"""
    source "{_SCRIPT}"
    k3s() {{
      # args land as: kubectl --kubeconfig <path> get <resource> [-A] --no-headers
      local resource=""
      for arg in "$@"; do
        case "$arg" in
          namespaces|deployments|pvc|secrets|crd) resource="$arg" ;;
        esac
      done
      local n=1
      case "$resource" in
        namespaces)  n={ns} ;;
        deployments) n={deploys} ;;
        pvc)         n={pvcs} ;;
      esac
      local i=0
      while [ "$i" -lt "$n" ]; do echo x; i=$((i + 1)); done
    }}
    KUBECTL=(k3s kubectl --kubeconfig /tmp/does-not-matter.kubeconfig)
    SNAPSHOT=test-snapshot
    verify_restored_objects
    echo "VERIFY_OK"
    """
    return run(["bash", "-c", script, "_"])


def _ports() -> dict[str, int]:
    out = run(
        [
            "bash",
            "-c",
            f'source "{_SCRIPT}"; echo "$PORT $SUPERVISOR_PORT $LB_PORT"',
            "_",
        ],
        check=True,
    ).stdout.split()
    return dict(zip(("api", "supervisor", "lb"), map(int, out), strict=True))


def test_the_isolation_listeners_are_colocated_and_distinct():
    """Three flags, four listeners: the API server's internal port is https-listen-port + 1 and
    the API-server client LB is lb-server-port - 1. The supervisor must share the API server's
    port — split, k3s binds only the internal port and the kubeconfig points at nothing
    ("connection refused")."""
    p = _ports()
    assert p["api"] == p["supervisor"], (
        "split ports leave the kubeconfig's port unbound"
    )
    listeners = {
        "api": p["api"],
        "api-internal": p["api"] + 1,
        "supervisor-lb": p["lb"],
        "apiserver-lb": p["lb"] - 1,
    }
    assert len(set(listeners.values())) == len(listeners), (
        f"port collision: {listeners}"
    )
    assert not {6443, 6444} & set(listeners.values()), "the live k3s ports"


def _array(name: str) -> list[str]:
    out = run(
        [
            "bash",
            "-c",
            f'source "{_SCRIPT}"; printf "%s\\0" "${{{name}[@]}}"',
            "_",
        ],
        check=True,
    ).stdout
    return out.split("\0")[:-1]


def test_the_restore_stage_hands_k3s_the_token_through_the_environment():
    """<data-dir>/server/token existing is only a pre-check: k3s takes the value from --token or
    K3S_TOKEN and otherwise mints a random one and overwrites the file, so the restore
    succeeds and then fails on "encrypted with different token"."""
    script = _SCRIPT.read_text()
    export_at = script.index("export K3S_TOKEN")
    reset_at = script.index("--cluster-reset \\")
    assert export_at < reset_at, (
        "K3S_TOKEN must be exported before the restore stage runs k3s"
    )
    code = [ln for ln in script.splitlines() if not ln.lstrip().startswith("#")]
    assert not [ln for ln in code if "--token" in ln], "the token never goes in argv"


def test_a_healthy_restore_passes():
    # ACCEPT: a plausible cluster's worth of objects clears all three thresholds.
    result = _run_verify(ns=5, deploys=12, pvcs=8)
    assert result.returncode == 0, result.stderr
    assert "VERIFY_OK" in result.stdout


@pytest.mark.parametrize(
    ("missing", "says"),
    [
        ("ns", ["only 0 namespaces", "carries no cluster"]),
        ("deploys", ["no deployments in the restored set"]),
        ("pvcs", ["no PVCs in the restored set"]),
    ],
)
def test_a_restore_missing_one_kind_of_object_is_refused(missing: str, says: list[str]):
    result = _run_verify(**{"ns": 5, "deploys": 12, "pvcs": 8, missing: 0})
    assert result.returncode == 1
    assert "VERIFY_OK" not in result.stdout
    for text in says:
        assert text in result.stderr


def _run_agent_check(
    registered: bool, bound: int, list_fails: bool = False
) -> subprocess.CompletedProcess:
    """Source the drill script and call verify_agent_node() against a stub kubectl.

    The stub reports the agent's Node only when `registered`, and lists `bound` pods on it, or
    fails the pod list when `list_fails`. An empty list prints what kubectl prints: nothing on
    stdout, `No resources found` on stderr, exit 0. AGENT_TIMEOUT=0 makes a missing Node fail at once, and
    AGENT_SETTLE=0 skips the wait before the pod list.
    """
    node = "echo v1.37.3+k3s1" if registered else "return 1"
    if list_fails:
        pods = "echo 'error: the server is unavailable' >&2; return 1"
    elif bound:
        pods = f'seq {bound} | sed "s|^|pod/pod-|"'
    else:
        pods = "echo 'No resources found' >&2"
    script = f"""
    source "{_SCRIPT}"
    k3s() {{
      case " $* " in
        *" node "*) {node} ;;
        *" pods "*) {pods} ;;
      esac
    }}
    KUBECTL=(k3s kubectl --kubeconfig /tmp/does-not-matter.kubeconfig)
    AWAIT_AGENT=etcd-drill-agent
    AGENT_TIMEOUT=0
    AGENT_SETTLE=0
    verify_agent_node
    echo AGENT_OK
    """
    return run(["bash", "-c", script, "_"])


def test_an_agent_that_registered_with_no_pod_bound_passes():
    # ACCEPT: the Node came back from the agent's kubelet and nothing restored is bound to it.
    result = _run_agent_check(registered=True, bound=0)
    assert result.returncode == 0, result.stderr
    assert "AGENT_OK" in result.stdout
    assert (
        "etcd-drill-agent registered, kubelet v1.37.3+k3s1, 0 pod(s) bound after 0s"
        in result.stdout
    )


@pytest.mark.parametrize(
    ("agent", "says"),
    [
        pytest.param(
            {"registered": False, "bound": 0},
            "no agent registered node etcd-drill-agent",
            id="the-handshake-failed",
        ),
        pytest.param(
            {"registered": True, "bound": 2},
            "2 restored pod(s) are bound to etcd-drill-agent",
            id="its-kubelet-would-start-a-restored-workload",
        ),
        pytest.param(
            {"registered": True, "bound": 0, "list_fails": True},
            "could not list the pods bound to etcd-drill-agent",
            id="a-failed-pod-list-is-not-none-bound",
        ),
    ],
)
def test_an_agent_not_proven_empty_is_refused(agent: dict, says: str):
    result = _run_agent_check(**agent)
    assert result.returncode == 1
    assert "AGENT_OK" not in result.stdout
    assert says in result.stderr


def test_both_k3s_stages_run_without_a_scheduler():
    """The agent can join during the reset stage too, and a scheduler there binds DaemonSet pods
    to its node, which its kubelet then starts with their real credentials."""
    assert "--disable-scheduler" in _array("ISOLATION_ARGS")


def test_sourcing_the_script_runs_no_live_side_effects():
    """The BASH_SOURCE guard must fire on a plain source — proves the test harness above is
    actually safe to run as a non-root, credential-less user, not merely that it happens to."""
    result = run(["bash", "-c", f'source "{_SCRIPT}"; echo "SOURCED_OK"', "_"])
    assert result.returncode == 0, result.stderr
    assert "SOURCED_OK" in result.stdout
    assert "must run as root" not in result.stderr


_RUNBOOK = REPO / "docs" / "recovery" / "k3s-etcd-restore.md"


def _runbook_s3_flags() -> list[str]:
    """The S3 flags of the runbook's restore command, with `b` and `e` for the two variables."""
    [block] = [
        block
        for block in _RUNBOOK.read_text().split("```bash")
        if "--cluster-reset-restore-path=<snapshot-name-from-the-list>" in block
    ]
    words = block.split("```")[0].replace("\\\n", " ").split()
    flags = words[words.index("--etcd-s3") :]
    assert "--etcd-s3-region" in flags, flags
    values = {'"$ETCD_S3_BUCKET"': "b", '"$ETCD_S3_ENDPOINT"': "e"}
    return [values.get(word, word) for word in flags]


def _run_whole(tmp_path, k3s: str, **replaced: str):
    """Run the whole script with its host paths under `tmp_path` and its commands stubbed.

    The listing answers out of order. `replaced` maps a constant the script assigns to its value.
    """
    body = _SCRIPT.read_text()
    for path in (
        "/var/lib/rancher/k3s/server/token",
        "/etc/rancher/k3s/etcd-s3.env",
        "/var/tmp/etcd-restore-drill",
    ):
        assert path in body
        body = body.replace(path, str(tmp_path / Path(path).name))
    for name, value in replaced.items():
        body, count = re.subn(rf"^{name}=.*$", f"{name}={value}", body, flags=re.M)
        assert count == 1, name
    (tmp_path / "token").write_text("t\n")
    (tmp_path / "etcd-s3.env").write_text(
        "AWS_ACCESS_KEY_ID=k\nAWS_SECRET_ACCESS_KEY=s\n"
        "ETCD_S3_BUCKET=b\nETCD_S3_ENDPOINT=e\n"
    )
    keys = "".join(
        f"<Key>etcd-snapshots/offbox-node-{n}.zip</Key>" for n in (1789, 1801, 1795)
    )
    stubs = fake_bin(
        tmp_path / "bin",
        id="echo 0\n",
        ip="echo '1.1.1.1 via 10.0.0.1 dev eth0 src 10.0.0.2 uid 0'\n",
        curl=f"cat >/dev/null\necho '{keys}'\n",
        k3s=f"[[ $1 == --version ]] && exit 0\n{k3s}",
    )
    return run(
        [
            "bash",
            str(write_exec(tmp_path / "drill.sh", body)),
            "--await-agent",
            "etcd-drill-agent",
        ],
        env={**os.environ, "PATH": path_with(stubs)},
    )


def test_the_guest_has_k3s_restore_the_newest_listed_snapshot_as_the_runbook_does(
    tmp_path,
):
    argv = tmp_path / "argv"

    result = _run_whole(tmp_path, f"printf '%s\\n' \"$@\" > {argv}\nexit 1\n")

    assert "restore stage failed" in result.stderr, result.stdout + result.stderr
    words = argv.read_text().split()
    assert "--cluster-reset-restore-path=offbox-node-1801.zip" in words
    flags = _runbook_s3_flags()
    start = words.index("--etcd-s3")
    assert words[start : start + len(flags)] == flags


def test_a_restore_that_outruns_its_bound_is_reported_as_killed(tmp_path):
    result = _run_whole(tmp_path, "exec sleep 30\n", RESTORE_TIMEOUT="1")

    assert result.returncode == 1
    assert "restore stage exceeded 1s and was killed" in result.stderr
