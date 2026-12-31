"""The `main` every verify script shares: one line per check, and exit 1 on `Failed`.

Run: uv run pytest scripts/renderer/tests/flux_jobs/test_flux_job_verify.py
"""

import pytest

import flux_job_verify


def _run(env):
    if env.get("FAIL"):
        raise flux_job_verify.Failed("a leg failed")
    return ["one", "two"]


@pytest.mark.parametrize(
    ("env", "code", "out", "err"),
    [
        ({}, 0, "app-verify: one\napp-verify: two\n", ""),
        ({"FAIL": "1"}, 1, "", "app-verify: a leg failed\n"),
    ],
    ids=["pass", "fail"],
)
def test_main_prefixes_each_line_and_maps_failed_to_exit_1(env, code, out, err, capsys):
    assert flux_job_verify.main("app-verify", "Doc.\n", _run, [], env) == code
    assert capsys.readouterr() == (out, err)
