"""Each state's usual length, as the daemon measures it from the landings it watches."""

from deploy_ui_lib.deploy_ui_ages import FLOOR_S, MIN_SAMPLES, Ages
from deploy_ui_lib.deploy_ui_states import Landing, Passed


def _landing(pr: str, testing_s: float, merging_s: float = 5) -> Landing:
    """A landing that spent `testing_s` testing and `merging_s` merging, and is promoting."""
    passed = (
        Passed("testing", "Testing", 0),
        Passed("merging", "Merging", testing_s),
    )
    return Landing(
        pr=pr,
        host="daniel-box",
        pid=1,
        state="promoting",
        label="Promoting",
        since=testing_s + merging_s,
        history=passed,
        progress=None,
        alive=True,
        queue="",
        position=None,
        merged=True,
        reason="",
    )


def test_a_state_reads_its_high_percentile_once_enough_passages_are_watched_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    ages = Ages()
    lengths = [100, 200, 300, 400, 500, 600, 700, 800, 900, 1000]
    ages.observe([_landing(str(n), n) for n in lengths[: MIN_SAMPLES - 1]])
    assert ages.usual() == {}
    for _ in range(3):
        ages.observe([_landing(str(n), n) for n in lengths])
    assert ages.usual() == {"testing": 900, "merging": FLOOR_S}
