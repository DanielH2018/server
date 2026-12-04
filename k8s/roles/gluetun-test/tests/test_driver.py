from driver import Results, verdicts


def _passing() -> Results:
    return Results(
        baseline_tunnel=True,
        dns={"baseline:lidarr": True, "afterB:lidarr": True},
        recovered_after_a=True,
        recovered_after_b=True,
        gluetun_restarted=True,
    )


def test_a_clean_run_passes_the_three_in_pod_requirements() -> None:
    lines = verdicts(_passing())

    assert [line.split(":")[0] for line in lines[:3]] == [
        "REQ1 PASS",
        "REQ2 PASS",
        "REQ3 PASS",
    ]
    assert lines[3].startswith("REQ4 CHECK")


def test_a_tunnel_that_never_came_up_reads_inconclusive_not_fail() -> None:
    results = _passing()
    results.baseline_tunnel = False
    results.recovered_after_b = False

    assert all("INCONCLUSIVE" in line for line in verdicts(results))


def test_one_leaked_probe_fails_requirement_1() -> None:
    results = _passing()
    results.leaks.append("B 12:00:01 uid1000 tcp 1.1.1.1:443")

    assert verdicts(results)[0].startswith("REQ1 FAIL")


def test_a_tunnel_that_stays_down_after_the_kill_fails_requirement_2() -> None:
    results = _passing()
    results.recovered_after_b = False

    assert verdicts(results)[1].startswith("REQ2 FAIL")


def test_a_kill_that_never_restarted_gluetun_fails_requirement_2() -> None:
    results = _passing()
    results.gluetun_restarted = False

    assert verdicts(results)[1].startswith("REQ2 FAIL")


def test_one_failed_lookup_fails_requirement_3_and_names_it() -> None:
    results = _passing()
    results.dns["afterB:lidarr"] = False

    line = verdicts(results)[2]
    assert line.startswith("REQ3 FAIL")
    assert "afterB:lidarr" in line
