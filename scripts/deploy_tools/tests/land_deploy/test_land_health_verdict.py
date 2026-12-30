"""Step 6: the health gate, the half `ansible-playbook` exiting 0 cannot speak to.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_health_verdict.py
"""

from dataclasses import replace
from pathlib import Path

import pytest

from _land_attempt_fakes import Attempts
from _land_fakes import MERGE_SHA, Fakes
from deploy_tools.land_lib.health_gate import Failure, GateResult
from deploy_tools.land_lib import health_verdict, outcome
from deploy_tools.land_lib.outcome import Outcome
from deploy_tools.land_lib.landing import Classification


def _deployed(landing, fakes=None):
    ln, calls = landing(fakes)
    ln.merge_sha, ln.flux_tags = MERGE_SHA, ["sonarr"]
    ln.classification = Classification(
        plane=(fakes or Fakes()).plane,
    )
    return ln, calls


def _gates(ln, *results):
    """Answer the landing's successive gates with `results`, repeating the last; return sleeps.

    The clock moves only when the landing sleeps, so the retry bound is reached by sleeping.
    """
    answers = list(results)
    now, sleeps = [0.0], []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    ln.tools = replace(
        ln.tools,
        gate=lambda tags, cwd=None: answers.pop(0) if len(answers) > 1 else answers[0],
        clock=lambda: now[0],
        sleep=sleep,
    )
    return sleeps


NOT_GRADED = ["sonarr: not graded -- probe.py health could not read its store"]
UNREADABLE = GateResult(False, NOT_GRADED, unreadable=True)


def test_a_gate_unreadable_past_the_retry_bound_defers(landing, capsys):
    """No reading is no failure."""
    ln, _ = _deployed(landing, Fakes())
    sleeps = _gates(ln, UNREADABLE)
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    assert (exc.value.rc, exc.value.verdict) == (75, "deferred")
    assert "could not read its store" in exc.value.detail
    out = capsys.readouterr().out
    assert outcome.UNREADABLE_GATE_NOTE in out
    assert outcome.STALE_GATE_NOTE not in out
    assert sum(sleeps) == health_verdict.GATE_RETRY_S


def test_a_store_that_answers_within_the_retry_bound_settles(landing):
    """The store rolls with the deploy it gates, so the next ask grades the landing."""
    ln, _ = _deployed(landing, Fakes())
    sleeps = _gates(ln, UNREADABLE, GateResult(True, ["sonarr: healthy"]))
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    assert (exc.value.rc, exc.value.verdict) == (0, "settled")
    assert sleeps == [health_verdict.GATE_POLL_S]


ROLLING = GateResult(
    False, ["loki: 0/1 ready"], failures=(Failure("loki", rolling=True),)
)


def test_a_rollout_that_finishes_within_the_retry_bound_settles(landing, capsys):
    """A later merge's promotion restarts a workload while this landing waits for a host."""
    ln, _ = _deployed(landing, Fakes())
    sleeps = _gates(ln, ROLLING, GateResult(True, ["loki: healthy"]))
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    assert (exc.value.rc, exc.value.verdict) == (0, "settled")
    assert sleeps == [health_verdict.GATE_POLL_S]
    assert "loki still rolling out" in capsys.readouterr().out


def test_a_rollout_unfinished_past_the_retry_bound_is_unhealthy(landing):
    """The landing's record names the tag, so a later landing of it can clear the flag."""
    ln, _ = _deployed(landing, Fakes())
    sleeps = _gates(ln, ROLLING)
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    assert exc.value.verdict == "unhealthy"
    assert sum(sleeps) == health_verdict.GATE_RETRY_S
    assert ln.ledger.ending(1).failed == ("loki",)


def test_a_failure_beside_a_rollout_and_an_ungraded_tag_ends_at_once(landing):
    """An ungraded tag may be unhealthy too, so the record names no failed tag."""
    ln, _ = _deployed(landing, Fakes())
    failures = (*ROLLING.failures, Failure("sonarr"))
    sleeps = _gates(ln, GateResult(False, NOT_GRADED, True, failures=failures))
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    assert (exc.value.verdict, sleeps) == ("unhealthy", [])
    assert ln.ledger.ending(1).failed == ()


@pytest.mark.parametrize(
    ("message", "verdict", "waits"),
    [
        (
            "Intended-Outage: sonarr SonarrDown",
            "intended-outage",
            [health_verdict.GATE_POLL_S],
        ),
        ("", "unhealthy", []),
    ],
    ids=["declared", "undeclared"],
)
def test_only_a_declared_failure_waits_for_the_store_to_answer(
    landing, message, verdict, waits
):
    commits = {"commits": [{"messageHeadline": "Drill", "messageBody": message}]}
    record = Attempts(heads={"a" * 40: [message]}, attempts=["a" * 40])
    ln, _ = _deployed(landing, Fakes(gh_views={"commits": commits}, record=record))
    down = (Failure("sonarr", frozenset({"SonarrDown"})),)
    sleeps = _gates(
        ln,
        GateResult(False, NOT_GRADED, unreadable=True, failures=down),
        GateResult(False, ["sonarr: down"], failures=down),
    )
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    assert (exc.value.verdict, sleeps) == (verdict, waits)


def test_needs_manual_apply_when_a_plane_remains(landing, capsys):
    ln, _ = _deployed(landing, Fakes(plane="initial_setup.yml --tags k3s"))
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    assert exc.value.verdict == "needs-manual-apply"
    assert "STILL UNAPPLIED" in capsys.readouterr().out


def test_the_gate_renders_the_tree_that_was_deployed(landing):
    """`probe.py health` enumerates workloads by rendering the role's manifests from its cwd.

    A landing that deployed a snapshot of its merge commit has not moved the primary checkout,
    so a role that commit ADDS enumerates nothing there and the whole gate reads `skipped` --
    green, on the first landing of a new service.
    """
    ln, calls = _deployed(landing)
    ln.deployed_at = MERGE_SHA
    with pytest.raises(Outcome):
        health_verdict.health(ln)
    assert next(c for c in calls if c[0] == "snapshot")[1][1] == MERGE_SHA
    assert next(c for c in calls if c[0] == "gate")[2] == {"cwd": Path("/snap")}


TIP = "e" * 40


def test_the_gate_renders_origin_master_when_it_contains_the_deployed_commit(landing):
    """The probe refuses a role master changed after its tree's HEAD, so a gate pinned
    to the merge commit deferred on every re-run once a later commit touched a landed role."""
    ln, calls = _deployed(landing, Fakes(tip=TIP))
    ln.deployed_at = MERGE_SHA
    with pytest.raises(Outcome):
        health_verdict.health(ln)
    assert next(c for c in calls if c[0] == "snapshot")[1][1] == TIP


def test_the_gate_keeps_the_deployed_commit_when_origin_master_lacks_it(landing):
    """CLEAN half, a regression guard that passes without the fix too: it goes red only if the
    advance drops its ancestor check, and a tip without the commit then grades a tree lacking
    the change."""
    ln, calls = _deployed(landing, Fakes(tip=TIP, is_ancestor_of={TIP: 1}))
    ln.deployed_at = MERGE_SHA
    with pytest.raises(Outcome):
        health_verdict.health(ln)
    assert next(c for c in calls if c[0] == "snapshot")[1][1] == MERGE_SHA


def test_a_snapshot_that_could_not_be_taken_fails_the_gate(landing, capsys):
    """FLAGGED half: no tree that can answer, so no verdict -- never a green one.

    Degrading to the primary is what the first cut did, and the primary is the one tree that
    cannot see a role the deployed commit ADDS: `check_one` returns `skipped` and the landing
    reads `settled` having gated nothing. That is the whole gap this path exists to close, so
    here it fails closed instead.
    """
    ln, _calls = _deployed(landing, Fakes(gate_snapshot=None, merge_applied_rc=1))
    ln.deployed_at = MERGE_SHA
    with pytest.raises(Outcome) as exc:
        health_verdict.health(ln)
    assert exc.value.verdict == "unhealthy"
    assert "does not carry it yet" in capsys.readouterr().out


def test_a_snapshot_that_failed_over_a_primary_that_has_the_commit_gates_there(
    landing, capsys
):
    """CLEAN half: an equivalent-or-newer primary answers the same question, so it may.

    Without this arm a tick that converged the checkout a second before the gate would turn a
    healthy landing unhealthy over a worktree that was never needed.
    """
    ln, calls = _deployed(landing, Fakes(gate_snapshot=None, merge_applied_rc=0))
    ln.deployed_at = MERGE_SHA
    with pytest.raises(Outcome):
        health_verdict.health(ln)
    # The primary itself, not land.sh's own checkout, which may predate the commit.
    assert next(c for c in calls if c[0] == "gate")[2] == {"cwd": ln.opts.primary}
    assert "already carries it" in capsys.readouterr().out
