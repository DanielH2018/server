"""Each state's usual length, as the daemon measures it from one status read."""

from deploy_ui_lib.deploy_ui_ages import FLOOR_S, MIN_SAMPLES, usual
from deploy_ui_lib.deploy_ui_states import Ended, Landing, Passed


def _ended(pr: str, testing_s: float, merging_s: float = 5) -> Ended:
    """A landing that spent `testing_s` testing and `merging_s` merging before its verdict."""
    return Ended(
        pr=pr,
        host="daniel-box",
        state="verdict",
        verdict="settled",
        since=testing_s + merging_s,
        cause="",
        tags=frozenset(),
        next="",
        merged_at=None,
        history=(("testing", 0.0), ("merging", testing_s)),
    )


def _live(pr: str, testing_s: float) -> Landing:
    """A landing that spent `testing_s` testing and is merging."""
    return Landing(
        pr=pr,
        host="daniel-box",
        pid=1,
        state="merging",
        label="Merging",
        since=testing_s,
        history=(Passed("testing", "Testing", 0),),
        progress=None,
        alive=True,
        queue="turn",
        position=None,
        bulk=False,
        merged=False,
        reason="",
    )


def test_a_state_reads_its_high_percentile_once_enough_passages_are_read_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    lengths = [100, 200, 300, 400, 500, 600, 700, 800, 900]
    few = [_ended(str(n), n) for n in lengths[: MIN_SAMPLES - 1]]
    assert usual(few, []) == {}
    ended = [_ended(str(n), n) for n in lengths]
    assert usual(ended, [_live("1000", 1000)]) == {"testing": 900, "merging": FLOOR_S}
