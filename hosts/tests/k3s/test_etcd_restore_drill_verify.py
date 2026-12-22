"""The etcd restore drill's verification thresholds.

`scripts/backup/etcd_restore_drill.sh` restores a snapshot into a throwaway data-dir, brings up a
scratch API server on it, and then asserts the object graph came back: >=3 namespaces, >=1
These tests feed it a degraded snapshot and confirm it refuses. The cron's wiring and the
monitor that reads its result stamp are covered elsewhere; neither drives the thresholds
themselves. CLAUDE.md's rule bites hardest here: a restore drill is the check you find out
about only when you need it, and three thresholds that fire on nothing would report a healthy
drill against an empty snapshot.

The verification stage is pulled into its own function, `verify_restored_objects()`, specifically
so it can be driven here without a real restore. Sourcing the script for that would otherwise run
the whole drill — argument parsing, the root check, live S3 credentials — so the script itself
carries a `BASH_SOURCE` guard (the same one `verify_staging_gate_key.sh` uses) that returns before
any of that when it is sourced rather than executed. A stub `k3s` function stands in for the real
`kubectl get ... | wc -l` pipeline: it reports the counts the test hands it.
"""

import ipaddress
import subprocess

from _helpers import REPO
from lib.proc_testing import run

_SCRIPT = REPO / "scripts" / "backup" / "etcd_restore_drill.sh"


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


def test_a_loopback_advertise_address_runs_with_the_endpoint_reconciler_off():
    """From k3s v1.37.1 the API server refuses a loopback advertise address unless the endpoint
    reconciler is `none`, the one reconciler whose ValidateIP accepts any address."""
    listen = _array("LISTEN_ARGS")
    advertise = ipaddress.ip_address(listen[listen.index("--advertise-address") + 1])
    assert advertise.is_loopback, (
        "without --await-agent the scratch server must not advertise a routable address"
    )
    assert "--kube-apiserver-arg=endpoint-reconciler-type=none" in _array(
        "ISOLATION_ARGS"
    ), "a loopback advertise address with the endpoint reconciler on exits at startup"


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


def test_zero_namespaces_is_refused():
    # REJECT: an empty snapshot restoring with no namespaces at all.
    result = _run_verify(ns=0, deploys=12, pvcs=8)
    assert result.returncode == 1
    assert "VERIFY_OK" not in result.stdout
    assert "only 0 namespaces" in result.stderr
    assert "carries no cluster" in result.stderr


def test_zero_deployments_is_refused():
    # REJECT: namespaces came back but no workloads did — the second threshold, on its own.
    result = _run_verify(ns=5, deploys=0, pvcs=8)
    assert result.returncode == 1
    assert "VERIFY_OK" not in result.stdout
    assert "no deployments in the restored set" in result.stderr


def test_zero_pvcs_is_refused():
    # REJECT: the third threshold, on its own — a rebuild would have nothing to reattach.
    result = _run_verify(ns=5, deploys=12, pvcs=0)
    assert result.returncode == 1
    assert "VERIFY_OK" not in result.stdout
    assert "no PVCs in the restored set" in result.stderr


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


def test_an_agent_that_never_registered_is_refused():
    # REJECT: the handshake failed, so no Node exists.
    result = _run_agent_check(registered=False, bound=0)
    assert result.returncode == 1
    assert "AGENT_OK" not in result.stdout
    assert "no agent registered node etcd-drill-agent" in result.stderr


def test_a_restored_pod_bound_to_the_agent_is_refused():
    # REJECT: the agent's kubelet would start a restored workload with its real credentials.
    result = _run_agent_check(registered=True, bound=2)
    assert result.returncode == 1
    assert "AGENT_OK" not in result.stdout
    assert "2 restored pod(s) are bound to etcd-drill-agent" in result.stderr


def test_a_failed_pod_list_is_refused_rather_than_read_as_none_bound():
    # REJECT: an API error must not pass the check that keeps restored pods off the agent.
    result = _run_agent_check(registered=True, bound=0, list_fails=True)
    assert result.returncode == 1
    assert "AGENT_OK" not in result.stdout
    assert "could not list the pods bound to etcd-drill-agent" in result.stderr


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
