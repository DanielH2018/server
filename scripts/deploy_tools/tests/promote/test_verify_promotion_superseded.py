"""A verdict on T counts only while `prod` names T's digest (slice D7.2), as clean/flagged pairs.

`verify` reads `prod`'s digest each poll and before a `failed` verdict, and prints
`superseded` once a later run has moved `prod`. `land-wait` keeps waiting on a soak failure
read after `homelab` moved past R. ADR-0020 records the supersession rule.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_verify_promotion_superseded.py
"""

import argparse

from deploy_tools import forge
from _land_wait_fakes import D, M, at
from _promote_fakes import FakeTransport
from deploy_tools.promote_lib import verify_promotion as vp
from test_promote_land_wait import SOAK_FAILED, _soak_sim
from test_verify_promotion import CHANGED, PRIOR, PROD, T, Clock, ok

DIGEST = "sha256:" + "1a" * 32
LATER = "sha256:" + "2b" * 32


def reads(states: dict[str, str], prod: list, clock: Clock | None = None):
    """Status reads of T answering `states`, and `prod`'s digest, one answer per read."""
    clock = clock or Clock()
    answers = iter(prod)
    last = [prod[-1]]

    def read_prod():
        answer = next(answers, last[0])
        if isinstance(answer, Exception):
            raise answer
        return answer

    return vp.StatusReads(
        lambda sha, since: dict(states) if sha == T else {},
        clock.sleep,
        clock,
        prod=read_prod,
    )


EXPECTED = vp.expected_set(CHANGED, PROD)
GOOD = ok("homelab", "bento-pdf", "bento-pdf-deferred")
FAILING = {**ok("homelab", "bento-pdf-deferred"), "flux/bento-pdf": "failure"}


def test_prod_moved_past_t_reads_superseded_before_the_statuses_is_flagged():
    verdict = vp.verify(reads(GOOD, [LATER]), T, PRIOR, EXPECTED, digest=DIGEST)
    assert verdict.verdict == "superseded"


def test_a_failure_read_after_prod_moved_is_superseded_is_flagged():
    """The superseded soak posts `failure` on T at once, so the move is read again first."""
    verdict = vp.verify(
        reads(FAILING, [DIGEST, LATER]), T, PRIOR, EXPECTED, digest=DIGEST
    )
    assert verdict.verdict == "superseded"


def test_a_timeout_after_prod_moved_is_superseded():
    clock = Clock()
    states = ok("homelab")
    # One read per poll up to the timeout, then the move, read just before `failed`.
    prod = [DIGEST] * (EXPECTED.timeout_s + 1) + [LATER]
    verdict = vp.verify(
        reads(states, prod, clock), T, PRIOR, EXPECTED, digest=DIGEST, poll_s=1
    )
    assert verdict.verdict == "superseded"
    assert clock.now >= EXPECTED.timeout_s


def _run_verify(tmp_path, stamp: str, prod_404s: int = 0) -> tuple[int, Clock]:
    """`verify.run` on T moved at 01:00:00Z, each status stamped `stamp`."""
    clock = Clock()
    fake = FakeTransport(
        tags={"prod": DIGEST}, statuses={T: GOOD}, status_times={T: stamp}
    )
    not_found = [forge.Response(404)] * prod_404s

    def transport(method, url, headers):
        if method == "HEAD" and url.endswith("/manifests/prod") and not_found:
            return not_found.pop()
        return fake(method, url, headers)

    vp.write_handoff(tmp_path, PROD, CHANGED)
    args = argparse.Namespace(
        target=T,
        prior=PRIOR,
        bundle_dir=tmp_path,
        moved_at="2026-10-15T01:00:00Z",
        digest=DIGEST,
    )
    clients = forge.Forge(
        registry=forge.Registry(transport, "job-token"),
        github=forge.GitHub(transport, lambda: "job-token"),
        cosign=forge.Cosign(),
    )
    return vp.run(clients, args, None, sleep=clock.sleep, clock=clock), clock


def test_one_404_on_prod_is_a_failed_read_and_the_verdict_is_good(tmp_path, capsys):
    """No run deletes `prod`, so a 404 on it is the registry's error, not a later run's move."""
    exit_code, _ = _run_verify(tmp_path, "2026-10-15T01:02:00Z", prod_404s=1)
    out = capsys.readouterr().out
    assert exit_code == 0 and f"target={T} verdict=good" in out
    assert "prod's digest could not be read" in out


def test_a_status_github_stamps_just_before_the_move_time_counts(tmp_path):
    """GitHub's clock may run behind the runner's, so `--moved-at` is not a hard bound."""
    exit_code, clock = _run_verify(tmp_path, "2026-10-15T00:59:30Z")
    assert (exit_code, clock.sleeps) == (0, 0)


def test_a_soak_failure_on_r_after_homelab_moved_past_r_keeps_waiting_is_flagged():
    """The soak still reads R's failure once `homelab` is at D, so only the move excuses it."""
    sim = _soak_sim(soak={M: ["failure"], D: ["success"]})
    sim.polls = [at(M, "bento-pdf"), [*at(D, "bento-pdf"), SOAK_FAILED]]
    result = sim.wait()
    assert result.verdict == "settled" and result.revision == D
