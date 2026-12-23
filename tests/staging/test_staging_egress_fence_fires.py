#!/usr/bin/env python3
"""Whether the staging egress fence FIRES, measured the way the monthly drill measures it.

test_staging_egress_fence.py holds the filter's shape and attachment, which is the ceiling of
what a check that never leaves the repo can see: a libvirt nwfilter that is defined and
unattached reads identical to a working one from the host. The leg that closes that gap dials
every fenced range plus an internet control target from INSIDE the drill guest, before the guest
is handed the cluster token or the R2 write credentials.

Each test here is one verdict of that leg, driven through _fence_probe's stub dials — so every
verdict has an input that must produce it, and the leg cannot quietly stop distinguishing them.
The fence's own accept/reject pair is the first two: a fence that holds, and the leak
that made the fence necessary.

Run: uv run pytest tests/staging/test_staging_egress_fence_fires.py
"""

from _fence_probe import (
    AGENT_IP,
    CONTROL,
    POD_IP,
    _all_vars,
    _load_host_vars,
    fence_reports,
    fence_textfile_success,
    host_reaches,
    run_fence,
    state,
)


def test_a_fence_that_holds_reports_hold_and_records_its_evidence(tmp_path):
    """The input it must ACCEPT: the control answers, every production target is refused.

    This is the leg's verify-by in miniature — the evidence names each fenced range refused and
    the internet control target reachable.
    """
    verdict, lines = run_fence(
        tmp_path, guest_reachable=[CONTROL], host_reachable=host_reaches()
    )

    assert verdict == "VERDICT hold", verdict
    assert state(lines, "INTERNET").startswith("REACHABLE"), lines
    for line in (l for l in lines if not l.startswith("INTERNET")):
        assert "refused" in line, f"a production target was not refused: {line}"
    assert {l.split()[0] for l in lines} == {
        "INTERNET",
        "PRODVIP",
        "K3SAPI",
        "PIEXPORTER",
        "SERVICECIDR",
        "PODNET",
    }, f"the evidence does not name the targets this leg is supposed to dial: {lines}"


def test_a_production_target_answering_from_the_guest_aborts_the_run(tmp_path):
    """REJECT: the leak the fence exists to stop.

    The Pi's node exporter is unauthenticated and LAN-only, so reaching it from the guest is the
    leak. It has to abort rather than note it — the next thing the orchestrator does is hand
    that guest the cluster token and the R2 write credentials.
    """
    pi = _load_host_vars("daniel-pi")["server_ip"]
    verdict, lines = run_fence(
        tmp_path,
        guest_reachable=[CONTROL, f"http://{pi}:9100/metrics"],
        host_reachable=host_reaches(),
    )

    assert verdict.startswith("FAIL egress fence BROKEN"), verdict
    assert "PIEXPORTER" in verdict, verdict
    assert "Nothing was staged" in verdict, verdict
    assert state(lines, "PIEXPORTER").startswith("REACHABLE"), lines


def test_a_guest_with_no_egress_at_all_is_a_broken_fence_not_a_pass(tmp_path):
    """REJECT: the shape that makes every other assertion here meaningless.

    A rule that lost its destination drops everything, so every production target is refused and
    the run reads like a perfect pass. The control target is the only thing telling the two
    apart, which is why a lost control is a failure rather than a clean sweep.
    """
    verdict, lines = run_fence(tmp_path, guest_reachable=[])

    assert verdict.startswith("FAIL egress fence UNPROVEN"), verdict
    assert "internet control target" in verdict, verdict
    assert state(lines, "INTERNET").startswith("refused"), lines


def test_a_target_that_answers_from_neither_side_is_named_and_not_fatal(tmp_path):
    """A ClusterIP that moved is a probe-maintenance fault, not a leak and not a drill failure.

    Staleness only degrades the meaning of a NEGATIVE: a target answering from inside the guest
    is a leak whether or not it is stale. So the run continues with the label in its verdict,
    and the orchestrator's DECIDED comment carries the trade.
    """
    vip = _all_vars()["k3s_metallb_ingress_vip"]
    verdict, lines = run_fence(
        tmp_path,
        guest_reachable=[CONTROL],
        # Everything daniel-server can still reach except the Service-CIDR target.
        host_reachable=[CONTROL, f"http://{vip}", POD_IP],
    )

    assert verdict == "VERDICT hold,unproven=SERVICECIDR", verdict
    assert "stale" in state(lines, "SERVICECIDR"), lines
    assert "refused" in state(lines, "PRODVIP"), (
        "a target the host itself can still reach was proven, so it must read as refused rather "
        f"than stale: {lines}"
    )


def test_a_dial_whose_tool_is_missing_reads_as_unproven_not_refused(tmp_path):
    """This issue's own bug shape, one level down.

    A guest without `ping` refuses nothing — it cannot dial at all. Counting that as a block is
    how a gate reports a fence it never tested, so it lands in the same `unproven` list as a
    stale address rather than in the refused column.
    """
    verdict, lines = run_fence(
        tmp_path,
        guest_reachable=[CONTROL],
        host_reachable=host_reaches(),
        guest_tools=("curl",),
    )

    assert verdict == "VERDICT hold,unproven=PODNET", verdict
    assert "UNPROVEN" in state(lines, "PODNET"), lines


def test_a_pod_cidr_with_no_neighbour_to_dial_is_unproven_rather_than_absent(tmp_path):
    """REJECT: the failure a skipped target hides.

    The pod target is the one address the leg discovers at runtime, so on a bridge whose
    neighbour table holds nothing usable there is no address to dial. Dropping the row would
    leave no evidence line and no label, and the run would report a clean `hold` with the pod
    CIDR never measured — the failure this leg exists to catch, one level down.
    """
    verdict, lines = run_fence(
        tmp_path,
        guest_reachable=[CONTROL],
        host_reachable=host_reaches(),
        pod_ip="",
    )

    assert verdict == "VERDICT hold,unproven=PODNET", verdict
    assert "no usable neighbour" in state(lines, "PODNET"), lines


def test_a_finished_pods_stale_neighbour_is_passed_over_for_one_that_answers(tmp_path):
    """A STALE `cni0` entry can name a Job's pod that has exited, which answers from nowhere.

    The 2026-12-01 drill dialled such an entry and reported the pod CIDR unproven while live pods
    sat behind it in the table. The leg dials the first neighbour daniel-server itself reaches.
    """
    dead_pod = "10.42.1.215"
    verdict, lines = run_fence(
        tmp_path,
        guest_reachable=[CONTROL],
        host_reachable=host_reaches(),
        pod_ip=f"{dead_pod} {POD_IP}",
    )

    assert verdict == "VERDICT hold", verdict
    assert POD_IP in next(l for l in lines if l.startswith("PODNET")), lines


def test_an_unproven_range_alarms_on_a_check_of_its_own(tmp_path):
    """The verdict the drill does not fail on still has to reach the alert chain.

    An unproven target leaves the restore drill passing, so the drill's own verdict is `up` and
    the label rides along in a green message that alerts nobody. The fence check is what makes the
    same run read as an alarm — and it must read `up` on a clean hold, or it alarms every month.
    """
    vip = _all_vars()["k3s_metallb_ingress_vip"]
    run_fence(
        tmp_path,
        guest_reachable=[CONTROL],
        # The Service-CIDR target answers from neither side.
        host_reachable=[CONTROL, f"http://{vip}", POD_IP],
    )
    unproven = fence_reports(tmp_path)

    assert [status for status, _ in unproven] == ["down"], unproven
    assert "SERVICECIDR" in unproven[0][1], (
        f"the alarm must name the fence and the range it could not measure: {unproven}"
    )
    # The textfile is what EtcdRestoreDrillEgressFenceFailed reads.
    assert fence_textfile_success(tmp_path) == "0"

    held = tmp_path / "held"
    held.mkdir()
    run_fence(held, guest_reachable=[CONTROL], host_reachable=host_reaches())

    assert [status for status, _ in fence_reports(held)] == ["up"], fence_reports(held)
    assert fence_textfile_success(held) == "1"


def test_a_leak_alarms_on_the_fence_check_before_it_aborts_the_run(tmp_path):
    """The abort path exits, so a report made after it would never happen.

    The leak is already fatal to the drill, but the fence check is the one named for the fence:
    an operator reading it sees a guest that reached production rather than a failed restore.
    """
    pi = _load_host_vars("daniel-pi")["server_ip"]
    run_fence(
        tmp_path,
        guest_reachable=[CONTROL, f"http://{pi}:9100/metrics"],
        host_reachable=host_reaches(),
    )
    made = fence_reports(tmp_path)

    assert [status for status, _ in made] == ["down"], made
    assert "BROKEN" in made[0][1] and "PIEXPORTER" in made[0][1], made
    assert fence_textfile_success(tmp_path) == "0"


def test_a_fence_that_holds_for_both_guests_records_each_guests_dials(tmp_path):
    """ACCEPT: the agent guest is dialled from too, and its refusals are evidence of their own."""
    verdict, lines = run_fence(
        tmp_path,
        guest_reachable=[CONTROL],
        host_reachable=host_reaches(),
        agent_reachable=[CONTROL],
    )

    assert verdict == "VERDICT hold", verdict
    assert len([l for l in lines if l.endswith(f"from {AGENT_IP}")]) == 6, lines
    assert fence_reports(tmp_path) and fence_reports(tmp_path)[0][0] == "up"


def test_a_leak_from_the_agent_guest_alone_aborts_the_run(tmp_path):
    """REJECT: the agent guest is handed the cluster token too, so a leak from it alone is fatal.

    The drill guest's own dials all hold, so only the agent guest's measurement can catch it.
    """
    pi = _load_host_vars("daniel-pi")["server_ip"]
    verdict, _ = run_fence(
        tmp_path,
        guest_reachable=[CONTROL],
        host_reachable=host_reaches(),
        agent_reachable=[CONTROL, f"http://{pi}:9100/metrics"],
    )

    assert verdict.startswith("FAIL egress fence BROKEN"), verdict
    assert f"PIEXPORTER@{AGENT_IP}" in verdict, verdict
    assert fence_textfile_success(tmp_path) == "0"
