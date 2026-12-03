import urllib.error
import urllib.request

import pytest

from lib import check_exporter


def _samples(body: bytes) -> dict[str, float]:
    """`name{labels}` to value for each sample line of an exposition body."""
    return {
        line.rsplit(" ", 1)[0]: float(line.rsplit(" ", 1)[1])
        for line in body.decode().splitlines()
        if line and not line.startswith("#")
    }


def test_before_a_first_run_the_timestamp_is_the_start_and_there_is_no_verdict():
    exposition = check_exporter.Exposition({"job-a": 900}, started=1000.0)
    assert _samples(exposition.body()) == {
        'homelab_check_last_run_timestamp_seconds{check="job-a"}': 1000.0,
        'homelab_check_deadline_seconds{check="job-a"}': 900.0,
    }


def test_a_run_replaces_its_jobs_row_in_place():
    exposition = check_exporter.Exposition({"job-a": 900, "job-b": 900}, started=1000.0)
    exposition.record("job-a", False, 1500.0)
    exposition.record("job-a", True, 1800.0)
    exposition.record("job-b", False, 1700.0)
    exposition.record("not-covered", True, 1900.0)
    samples = _samples(exposition.body())
    assert samples['homelab_check_success{check="job-a"}'] == 1.0
    assert samples['homelab_check_last_run_timestamp_seconds{check="job-a"}'] == 1800.0
    assert samples['homelab_check_success{check="job-b"}'] == 0.0
    assert not [k for k in samples if "not-covered" in k]


def test_the_server_answers_get_metrics_and_nothing_else():
    exposition = check_exporter.Exposition({"job-a": 900}, started=1000.0)
    server = exposition.serve(0)
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with urllib.request.urlopen(base + "/metrics") as reply:
            assert b"homelab_check_deadline_seconds" in reply.read()
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(base + "/other")
        assert err.value.code == 404
        err.value.close()
    finally:
        server.shutdown()
        server.server_close()
