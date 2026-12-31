import json
import re
from datetime import datetime, timezone

import pytest
import renovate_dashboard as rd
from _host_packages import installed_check_list

NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc).timestamp()
HOUR = 3600
CLEAN = """## Repository Problems

 - ⚠️ WARN: Some release(s) did not have a releaseTimestamp, but as we're running with minimumReleaseAgeBehaviour=timestamp-optional, proceeding. See debug logs for more information

## Detected Dependencies
"""
CALLOUT = """> [!WARNING]
> Renovate failed to look up the following dependencies: `Failed to look up pypi package ruff: no-result`, `Failed to look up docker package registry.k8s.io/kube-state-metrics/kube-state-metrics: no-result`.
>
> Files affected: `pyproject.toml`, `k8s/roles/observability/defaults/main.yml`

"""
FAILING = CALLOUT + CLEAN
RUFF = "pypi package ruff"
KSM = "docker package registry.k8s.io/kube-state-metrics/kube-state-metrics"


def issue(body=CLEAN, updated="2026-12-25T10:00:00Z", **extra):
    return {"title": rd.TITLE, "updated_at": updated, "body": body, **extra}


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run the check on `issues` at `now`; return each check's success value from its textfile."""
    monkeypatch.setenv("CHECK_LIST", installed_check_list(tmp_path))

    def _run(issues, now=NOW):
        def fetch(_repo):
            if isinstance(issues, Exception):
                raise issues
            return issues

        args = ["--state-dir", str(tmp_path), "--textfile-dir", str(tmp_path)]
        assert rd.main(args, fetch=fetch, now=now) == 0
        return {
            path.stem: re.findall(r"^homelab_check_success\{.*\} (\d)$", text, re.M)[0]
            for path in tmp_path.glob("*.prom")
            if (text := path.read_text())
        }

    return _run


def test_a_fresh_dashboard_with_only_the_release_timestamp_warning_is_clean(run):
    assert run([issue()]) == {rd.RUNNING: "1", rd.LOOKUPS: "1"}


@pytest.mark.parametrize(
    "issues",
    [
        [],
        [issue(pull_request={"url": "x"})],
        [issue(updated="2026-12-17T11:00:00Z")],
    ],
    ids=["missing", "only-a-pull-request", "older-than-8-days"],
)
def test_a_stopped_renovate_is_flagged(run, issues):
    assert run(issues) == {rd.RUNNING: "0", rd.LOOKUPS: "1"}


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (CLEAN, set()),
        (FAILING, {RUFF, KSM}),
        (
            " - `WARN: Failed to look up docker package ghcr.io/x/y`",
            {"docker package ghcr.io/x/y"},
        ),
        (" - ⚠️ WARN: Package lookup failures", {rd.UNNAMED}),
        (CALLOUT.split("`")[0], {rd.UNNAMED}),
    ],
    ids=["clean", "callout", "problems-list", "warning-only", "callout-without-names"],
)
def test_failed_lookups_reads_each_place_renovate_reports_one(body, expected):
    assert rd.failed_lookups(body) == expected


def test_a_lookup_that_fails_for_48_hours_is_flagged(run):
    assert run([issue(FAILING)])[rd.LOOKUPS] == "1"
    assert run([issue(FAILING)], NOW + 47 * HOUR)[rd.LOOKUPS] == "1"
    assert run([issue(FAILING)], NOW + 48 * HOUR)[rd.LOOKUPS] == "0"
    assert run([issue()], NOW + 49 * HOUR)[rd.LOOKUPS] == "1"


def test_a_lookup_that_recovers_starts_its_48_hours_again(run):
    run([issue(FAILING)])
    run([issue()], NOW + 24 * HOUR)
    run([issue(FAILING)], NOW + 25 * HOUR)
    assert run([issue(FAILING)], NOW + 49 * HOUR)[rd.LOOKUPS] == "1"


def test_a_dashboard_without_its_inventory_section_is_flagged(run):
    assert run([issue("a layout this does not parse")])[rd.LOOKUPS] == "0"


@pytest.mark.parametrize(
    "failure", [OSError("HTTP 502"), {"message": "Bad credentials"}]
)
def test_a_failed_read_writes_no_verdict_and_keeps_the_first_seen_times(
    run, tmp_path, failure
):
    assert run(failure) == {}
    run([issue(FAILING)])
    before = (tmp_path / "lookups.json").read_text()
    run(failure, NOW + HOUR)
    assert (tmp_path / "lookups.json").read_text() == before
    assert json.loads(before) == {RUFF: NOW, KSM: NOW}
