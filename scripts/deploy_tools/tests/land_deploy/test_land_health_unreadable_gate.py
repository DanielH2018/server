"""The health verdict when `probe.py health` cannot read its store: exit 75 is no verdict (#5543).

PR #5533's landing read `VERDICT: unhealthy` because Prometheus was rolling and Traefik
answered `no available server`, while the workload was `1/1 Running` and a re-run a minute
later read healthy. Only the probe subprocess is faked here: `health_gate.gate` and
`check_one` run as land.sh runs them, so these grade what the landing does with an unreadable
gate rather than a GateResult this file made up.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_health_unreadable_gate.py
"""

import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from _land_fakes import MERGE_SHA
from deploy_tools.land_lib import health_gate
from deploy_tools.land_lib import outcome
from deploy_tools.land_lib import health_verdict, land_probe, ledger
from deploy_tools.land_lib.landing import Classification
from deploy_tools.land_lib.outcome import Outcome
from diagnostics.probe_lib import health_checkout
from lib.exit_codes import PROBE_UNREADABLE


_STALE_STDERR = (
    f"homelab-mcp: {health_checkout.STALE_CHECKOUT}: origin/master changed the k8s role "
    "'homelab-mcp' at 4f2204fdb1, after this checkout's HEAD\n"
)


def _unreadable_landing(landing, stderr="no available server\n", then=None):
    """A landing of homelab-mcp whose probe.py health run exits 75, saying `stderr`.

    Every run answers so, unless `then` is what each run after the first answers.
    """
    ln, _ = landing()
    ln.merge_sha, ln.flux_tags = MERGE_SHA, ["homelab-mcp"]
    ln.classification = Classification(plane="")

    first = subprocess.CompletedProcess(
        [],
        returncode=PROBE_UNREADABLE,
        stdout="PROBE-VERDICT: unreadable (probe.py health, exit 75)\n",
        stderr=stderr,
    )
    answers = [first]

    def run(argv, **kwargs):
        return answers.pop(0) if answers else (then or first)

    tools = health_gate.GateTools(run=run)
    ln.tools = replace(
        ln.tools,
        gate=lambda tags, cwd=None: health_gate.gate(tags, tools=tools, cwd=cwd),
    )
    return ln


def test_a_store_that_does_not_answer_defers_with_the_stores_own_line(landing, capsys):
    ln = _unreadable_landing(landing)
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    out = capsys.readouterr().out
    assert (exc.value.rc, exc.value.verdict) == (75, "deferred")
    assert "could not grade" in exc.value.detail
    assert "could not read its store" in out
    assert outcome.UNREADABLE_GATE_NOTE in out


def test_a_gate_tree_master_moved_past_is_asked_again_and_settles(landing):
    healthy = subprocess.CompletedProcess([], 0, "all 1 workload healthy\n", "")
    ln = _unreadable_landing(landing, stderr=_STALE_STDERR, then=healthy)
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    assert (exc.value.rc, exc.value.verdict) == (0, "settled")


def test_a_gate_tree_stale_past_the_bound_defers_without_blaming_the_store(
    landing, capsys
):
    """A deferral that names the store sends the operator to look at a healthy Prometheus."""
    ln = _unreadable_landing(landing, stderr=_STALE_STDERR)
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    out = capsys.readouterr().out
    assert (exc.value.rc, exc.value.verdict) == (75, "deferred")
    assert "older than origin/master" in out
    assert "could not read its store" not in exc.value.detail + out


def _gate_give_up_cause(landing, stderr: str, logs: Path) -> tuple[str, Path]:
    """The ledger cause the gate deferral records, and a log of it carrying no note."""
    ln = _unreadable_landing(landing, stderr=stderr)
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    logs.mkdir()
    log = logs / "land999-20261111-120000.log"
    log.write_text(
        f"{ledger.result_line(ln.ledger, exc.value)}\nVERDICT: deferred ({exc.value.detail})\n"
    )
    log.with_suffix(".rc").write_text(f"{exc.value.rc}\n")
    return ln.ledger.cause, log


@pytest.mark.parametrize(
    "stderr", ["no available server\n", _STALE_STDERR], ids=["unreadable", "stale"]
)
def test_a_gate_deferral_records_a_cause_that_reads_gave_up_without_its_note(
    landing, stderr, tmp_path
):
    """#7911: a reworded note must not turn a gate give-up into a plain deferral."""
    cause, log = _gate_give_up_cause(landing, stderr, tmp_path / "logs")
    assert cause in outcome.CAUSES and cause != outcome.Cause.INVALID
    assert land_probe.read(log).state == land_probe.State.GAVE_UP
