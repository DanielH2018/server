"""`promote.py decide`'s half of verification: the pulls, the wait and the revert rule.

The tests run `decide` against the real forge clients over the fake transport in
`_promote_fakes.py`, as `test_promote_decide.py` does. The in-flight wait and the revert rule
call `promote.decide` directly, with a fake clock in `Reads` and the rule passed as an
argument rather than patched.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_decide_verification.py
"""

import argparse
import dataclasses
import json
from datetime import UTC, datetime, timedelta

import pytest
import yaml
from _promote_fakes import (
    GHCR_404_TRACE,
    GHCR_404_TRACE_TEXT,
    NOW,
    World,
    bundle_files,
    digest_of,
)
from renderer.renderer_lib.bundle import tag_kustomization

from deploy_tools import forge
from deploy_tools import promote
from deploy_tools.promote_lib import verify_handoff
from deploy_tools.promote_lib import verify_promotion as vp


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def _digests(unclassified: str = "u", **footprints: str) -> dict[str, bytes]:
    body = {
        n.replace("_", "-"): {"own": v, "footprint": v} for n, v in footprints.items()
    }
    body["_unclassified"] = {"own": unclassified, "footprint": unclassified}
    return bundle_files(body)


def _sonarr_at_an_hour(**footprints: str) -> dict[str, bytes]:
    """A bundle of bento-pdf at 10m and sonarr at 60m, each at its given footprint."""
    flux = {
        name: yaml.safe_dump(tag_kustomization(name, False, timeout))
        for name, timeout in (("bento-pdf", "10m"), ("sonarr", "60m"))
    }
    return {
        **_digests(**footprints),
        **{f"flux/{name}.yaml": text.encode() for name, text in flux.items()},
    }


def _decide(world, monkeypatch, capsys, trigger: str = ""):
    """`decide` through the CLI with `--bundle-dir`, as the promote job runs it."""
    bundle_dir = world.tmp_path / "verify-input"
    output = world.tmp_path / "github_output"
    output.write_text("")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    argv = ["decide", "--trigger", trigger, "--repo", str(world.repo)]
    argv += ["--master-ref", "master", "--bundle-dir", str(bundle_dir)]
    exit_code = promote.main(argv, f=world.clients(), now=NOW)
    err = capsys.readouterr().err
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    return exit_code, outputs, bundle_dir, err


class Clock:
    def __init__(self, on_sleep=None) -> None:
        self.now = 0.0
        self.on_sleep = on_sleep

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(self.now)


def _reads(world, clock: Clock | None = None) -> promote.Reads:
    clock = clock or Clock()
    reads = promote.live_reads(world.clients(), world.repo, "master", NOW)
    return dataclasses.replace(reads, sleep=clock.sleep, clock=clock)


def test_a_promotion_hands_both_bundles_to_verify(world, monkeypatch, capsys):
    c0, *_, tip = world.commits
    world.set_prod(c0, files=_digests(bento_pdf="a"))
    world.set_last_good(c0)
    world.publish(tip, files=_digests(bento_pdf="b"))
    exit_code, outputs, bundle_dir, _ = _decide(world, monkeypatch, capsys, tip)
    assert (exit_code, outputs["verdict"], outputs["prior"]) == (0, "promote", c0)
    assert outputs["reset_digest"] == digest_of(c0)
    assert outputs["prior_digest"] == digest_of(c0), "tag compares prod against this"
    prod, target = verify_handoff.read_handoff(bundle_dir)
    assert prod is not None
    assert json.loads(prod["digests.json"])["bento-pdf"]["footprint"] == "a"
    assert json.loads(target["digests.json"])["bento-pdf"]["footprint"] == "b"


def test_a_promotion_after_a_kept_hold_waits_for_what_the_soak_judges(world):
    """`prod` was left on a failed sonarr change, whose hold is cleared, and T changes
    bento-pdf. The soak compares T with `last-good`, so it also waits for sonarr."""
    good, held, *_, tip = world.commits
    world.publish(good, files=_sonarr_at_an_hour(sonarr="a", bento_pdf="a"))
    world.set_last_good(good)
    world.set_prod(held, files=_sonarr_at_an_hour(sonarr="b", bento_pdf="a"))
    world.transport.tags["held"] = digest_of(held)
    world.publish(tip, files=_sonarr_at_an_hour(sonarr="b", bento_pdf="b"))
    decision = promote.decide(_reads(world))
    assert decision.verdict == "promote", decision.reason
    bundle_dir = world.tmp_path / "verify-input"
    promote.hand_off(decision, bundle_dir)
    prod, target = verify_handoff.read_handoff(bundle_dir)
    last_good = verify_handoff.read_last_good(bundle_dir)
    expected = vp.expected_set(target, prod, last_good)
    assert expected.names == {"homelab", "bento-pdf"}
    assert expected.timeout_s > 60 * 60 > vp.expected_set(target, prod).timeout_s


def test_a_failed_pull_of_sha_t_is_an_error_and_moves_nothing(
    world, monkeypatch, capsys
):
    c0, *_, tip = world.commits
    world.set_prod(c0)
    world.publish(tip)
    layer = world.transport.manifests[digest_of(tip)]["layers"][0]["digest"]
    del world.transport.blobs[layer]
    exit_code, outputs, bundle_dir, err = _decide(world, monkeypatch, capsys, tip)
    assert (exit_code, outputs["verdict"], outputs["target"]) == (1, "error", "")
    assert f"blob {layer}: HTTP 404" in err
    assert not bundle_dir.exists()


def test_a_first_run_has_no_reset_target_and_hands_on_no_prod(
    world, monkeypatch, capsys
):
    tip = world.commits[-1]
    world.publish(tip)
    _, outputs, bundle_dir, _ = _decide(world, monkeypatch, capsys, tip)
    assert (outputs["verdict"], outputs["reset_digest"]) == ("promote", "")
    assert verify_handoff.read_handoff(bundle_dir)[0] is None


def test_decide_waits_until_prod_and_last_good_agree_then_promotes(world):
    c0, c1, _, tip = world.commits
    world.set_prod(c1)
    world.set_last_good(c0)
    world.publish(tip)

    def settle(now: float) -> None:
        if now >= 90:  # the in-flight run's `settle` moves last-good to prod
            world.set_last_good(c1)

    clock = Clock(settle)
    decision = promote.decide(_reads(world, clock), supersede_on=False)
    assert (decision.verdict, decision.target) == ("promote", tip)
    assert clock.now == 90


def test_a_hold_written_during_the_wait_ends_it_as_held(world):
    c0, c1, _, tip = world.commits
    world.set_prod(c1)
    world.set_last_good(c0)
    world.publish(tip)

    def fail(now: float) -> None:
        world.run.hold = f"{c1} failed=bento-pdf"

    decision = promote.decide(_reads(world, Clock(fail)), supersede_on=False)
    assert decision.verdict == "held"
    assert decision.reason == f"DEPLOY_HOLD={c1} failed=bento-pdf"


_502 = "failed to get variable DEPLOY_HOLD: HTTP 502: Server Error"
_401 = "HTTP 401: Bad credentials"


def _in_flight(world) -> tuple[str, str]:
    """`prod` on c1 while `last-good` is still c0, so `decide` waits; returns (c1, tip)."""
    c0, c1, _, tip = world.commits
    world.set_prod(c1)
    world.set_last_good(c0)
    world.publish(tip)
    return c1, tip


@pytest.mark.parametrize(
    ("errors", "verdict", "reason", "unread"),
    [
        ([_502] * 2, "promote", "", 0),
        ([_502] * 4, "error", "HTTP 502", 1),
        ([_401] * 3, "error", "HTTP 401", 2),
    ],
    ids=["5xx-recovers", "5xx-gives-up-after-three-reads", "4xx-read-once"],
)
def test_a_5xx_reading_the_hold_mid_wait_is_retried_and_nothing_else_is(
    world, errors, verdict, reason, unread
):
    c1, _ = _in_flight(world)

    def settle(now: float) -> None:
        if now == vp.IN_FLIGHT_POLL_S:  # one poll in, GitHub errors on the next reads
            world.run.hold_errors = list(errors)
        if now >= 90:
            world.set_last_good(c1)

    decision = promote.decide(_reads(world, Clock(settle)), supersede_on=False)
    assert decision.verdict == verdict, decision.reason
    assert reason in decision.reason
    # `unread` pins how many reads ran: three for a 5xx, one for anything else.
    assert len(world.run.hold_errors) == unread


@pytest.mark.parametrize(
    ("tag", "status", "supersede_on"),
    [("prod", 502, False), ("superseding", 502, True), ("last-good", 404, False)],
    ids=["prod-5xx", "superseding-5xx", "last-good-404"],
)
def test_one_failed_read_of_a_digest_mid_wait_keeps_the_wait_going(
    world, tag, status, supersede_on
):
    c1, tip = _in_flight(world)
    # `prod`'s run itself superseded one, so T may not take it over and the wait goes on.
    world.transport.tags["superseding"] = digest_of(c1)

    def settle(now: float) -> None:
        if now == vp.IN_FLIGHT_POLL_S:  # the next read of `tag` fails once
            world.transport.forced[tag] = status
        else:
            world.transport.forced.pop(tag, None)
        if now >= 90:
            world.set_last_good(c1)

    clock = Clock(settle)
    decision = promote.decide(_reads(world, clock), supersede_on=supersede_on)
    assert (decision.verdict, decision.target) == ("promote", tip), decision.reason
    assert clock.now >= 90, "the failed read did not end the wait before the settle"


@pytest.mark.parametrize(
    ("tag", "reason"),
    [
        ("prod", "prod reads absent while last-good names"),
        ("last-good", "last-good reads absent while prod names"),
    ],
    ids=["prod-is-not-a-first-run", "last-good"],
)
def test_a_lasting_404_on_one_tag_beside_the_other_ends_the_wait_as_an_error(
    world, tag, reason
):
    _in_flight(world)
    world.transport.forced[tag] = 404
    world.transport.forced_headers = GHCR_404_TRACE
    decision = promote.decide(_reads(world), supersede_on=False)
    assert (decision.verdict, decision.target) == ("error", "")
    assert reason in decision.reason
    assert GHCR_404_TRACE_TEXT in decision.reason


@pytest.mark.parametrize(
    ("tag", "prod_index", "reason"),
    [
        ("prod", 0, "prod reads absent while last-good names"),
        ("last-good", 1, "last-good reads absent"),
    ],
    ids=["prod-after-the-wait", "last-goods-commit"],
)
def test_a_404_on_a_manifest_whose_digest_was_read_is_an_error(
    world, tag, prod_index, reason
):
    c0, *_, tip = world.commits
    world.set_last_good(c0)
    world.store(digest_of(c0))
    world.set_prod(world.commits[prod_index])
    world.transport.tags["held"] = digest_of(world.commits[prod_index])
    world.publish(tip)

    def get_404s(method, url, headers):
        if method == "GET" and url.endswith(f"/manifests/{tag}"):
            return forge.Response(404, GHCR_404_TRACE)
        return world.transport(method, url, headers)

    registry = forge.Registry(get_404s, "job-token")
    reads = promote.live_reads(world.clients(registry), world.repo, "master", NOW)
    decision = promote.decide(reads, supersede_on=False)
    assert decision.verdict == "error"
    assert reason in decision.reason
    assert GHCR_404_TRACE_TEXT in decision.reason


def _held_world(world, revert_files: dict[str, bytes]) -> tuple[str, str]:
    """T failed on bento-pdf and `prod` was reset to `last-good`; U is the revert after T."""
    good, _, t, u = world.commits
    world.set_prod(good, files=_digests(bento_pdf="a"))
    world.set_last_good(good)
    world.publish(t, files=_digests(bento_pdf="b"))
    world.publish(u, files=revert_files)
    world.run.hold = f"{t} failed=bento-pdf"
    return t, u


def test_with_the_flag_off_a_failed_hold_holds_a_matching_revert(world):
    _held_world(world, _digests(bento_pdf="a"))
    assert promote.REVERT_RULE is False
    decision = promote.decide(_reads(world))
    assert decision.verdict == "held"
    assert world.transport.registry_requests() == [], "a held run reads nothing else"


def test_with_the_flag_on_a_revert_matching_last_good_promotes_and_clears(world):
    _, u = _held_world(world, _digests(bento_pdf="a"))
    decision = promote.decide(_reads(world), revert_rule=True)
    assert (decision.verdict, decision.target, decision.clears_hold) == (
        "promote",
        u,
        True,
    )


def test_with_the_flag_on_a_candidate_whose_failed_footprint_differs_stays_held(world):
    _held_world(world, _digests(bento_pdf="c"))
    decision = promote.decide(_reads(world), revert_rule=True)
    assert decision.verdict == "held"
    assert "no descendant of it matches" in decision.reason


@pytest.mark.parametrize(
    "hold",
    ["{t} broke the drill", "{t} failed=soak", "{t} unverified"],
    ids=["free-text", "soak", "unverified"],
)
def test_with_the_flag_on_a_hold_in_another_form_stays_held(world, hold):
    t, _ = _held_world(world, _digests(bento_pdf="a"))
    world.run.hold = hold.format(t=t)
    assert promote.decide(_reads(world), revert_rule=True).verdict == "held"


@pytest.mark.parametrize(
    ("failed", "revert_files"),
    [
        ("homelab", _digests(bento_pdf="a")),
        ("bento-pdf", _digests(unclassified="u2", bento_pdf="a")),
    ],
    ids=["unkeyed-name", "unclassified-differs"],
)
def test_with_the_flag_on_a_failed_name_no_footprint_clears_stays_held(
    world, failed, revert_files
):
    t, _ = _held_world(world, revert_files)
    world.run.hold = f"{t} failed={failed}"
    assert promote.decide(_reads(world), revert_rule=True).verdict == "held"


MOVED_AT = datetime(2026, 10, 15, 1, 0, tzinfo=UTC)


def _repromoted(world) -> tuple[str, vp.Expected, vp.StatusReads]:
    """T held on `failure`, then promoted again: its statuses predate the second move."""
    t = world.commits[-1]
    world.transport.statuses[t] = {
        "flux/homelab": "success",
        "flux/bento-pdf": "failure",
    }
    world.transport.status_times[t] = "2026-10-15T00:30:00Z"
    expected = vp.Expected(frozenset({"homelab", "bento-pdf"}), frozenset(), "", 600)
    clock = Clock()
    return (
        t,
        expected,
        vp.StatusReads(world.clients().github.statuses, clock.sleep, clock),
    )


def test_a_failure_an_earlier_promotion_left_on_t_is_not_read_as_this_ones_is_clean(
    world,
):
    t, expected, reads = _repromoted(world)
    since = MOVED_AT - timedelta(seconds=vp.MOVED_AT_SKEW_S)
    assert vp.verify(reads, t, "", expected, since) == vp.Verdict(
        vp.VerifyVerdict.FAILED, ("bento-pdf", "homelab")
    ), "nothing fresh arrived, so the timeout names both, not the stale failure"
    world.transport.status_times[t] = "2026-10-15T01:02:00Z"
    world.transport.statuses[t]["flux/bento-pdf"] = "success"
    assert vp.verify(reads, t, "", expected, since) == vp.Verdict(vp.VerifyVerdict.GOOD)


def test_a_status_with_no_update_time_reads_as_none_once_bounded(world):
    t = world.commits[-1]
    world.transport.statuses[t] = {"flux/homelab": "success"}
    assert world.clients().github.statuses(t, MOVED_AT) == {}
    assert world.clients().github.statuses(t) == {"flux/homelab": "success"}


def _outage(cluster_base: str) -> dict[str, bytes]:
    """`longhorn` depending on `cluster-base`, whose footprint is `cluster_base`."""
    longhorn = tag_kustomization("longhorn", substitutes=False, timeout="10m")
    longhorn["spec"]["dependsOn"] = [{"name": "cluster-base"}]
    files = _digests(cluster_base=cluster_base, longhorn="l")
    files["flux/cluster-base.yaml"] = yaml.safe_dump(
        tag_kustomization("cluster-base", substitutes=False, timeout="10m")
    ).encode()
    files["flux/longhorn.yaml"] = yaml.safe_dump(longhorn).encode()
    return files


def _status_path(sha: str) -> str:
    return f"/repos/DanielH2018/server/commits/{sha}/statuses"


def test_verify_excuses_from_decides_record_and_never_reads_prods_commit(
    world, monkeypatch, capsys
):
    """The record is what `prod`'s commit read before the move; a later read cannot change it."""
    c0, *_, tip = world.commits
    world.set_prod(c0, files=_outage("a"))
    world.set_last_good(c0)
    world.publish(tip, files=_outage("b"))
    world.transport.statuses[c0] = {"flux/longhorn": "failure"}
    _, outputs, bundle_dir, err = _decide(world, monkeypatch, capsys, tip)
    assert outputs["verdict"] == "promote"
    assert f"recorded on prod's commit {c0}: flux/longhorn=failure" in err
    assert verify_handoff.read_recorded(bundle_dir) == {"longhorn": "failure"}

    world.transport.statuses[c0] = {"flux/longhorn": "success"}
    world.transport.statuses[tip] = {
        "flux/homelab": "success",
        "flux/cluster-base": "success",
        "flux/longhorn": "failure",
    }
    world.transport.status_times[tip] = "2026-10-15T01:02:00Z"
    sent = len(world.transport.requests)
    args = argparse.Namespace(
        target=tip,
        prior=c0,
        bundle_dir=bundle_dir,
        moved_at=MOVED_AT.isoformat(),
        digest="",
    )
    assert vp.run(world.clients(), args, None) == 0
    assert "excused longhorn" in capsys.readouterr().out
    after = [url for _, url in world.transport.requests[sent:]]
    assert not [url for url in after if _status_path(c0) in url]


def test_a_failed_read_of_prods_statuses_is_an_error_and_moves_nothing(
    world, monkeypatch, capsys
):
    c0, *_, tip = world.commits
    world.set_prod(c0, files=_outage("a"))
    world.set_last_good(c0)
    world.publish(tip, files=_outage("b"))
    world.transport.api_forced[_status_path(c0)] = 500
    exit_code, outputs, bundle_dir, err = _decide(world, monkeypatch, capsys, tip)
    assert (exit_code, outputs["verdict"], outputs["target"]) == (1, "error", "")
    assert f"statuses for {c0}: HTTP 500" in err
    assert not bundle_dir.exists()
