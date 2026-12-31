"""When the landing queue and *Changes* may say they are empty, over every mix of failed and
lagging reads."""

import itertools
import json
import shutil

import pytest
from test_deploy_ui_page_js import STAGES, _inflight, page_eval

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

NOTES = ("", "land.sh exited 1")


def _said_empty(
    view: str, sentence: str, body: dict, keys: tuple[str, ...]
) -> list[tuple[dict[str, str], bool]]:
    """Each mix of notes over `keys`, and whether `view` says `sentence` for it."""
    mixes: list[dict[str, str]] = [
        dict(zip(keys, notes, strict=True))
        for notes in itertools.product(NOTES, repeat=len(keys))
    ]
    bodies = json.dumps([body | mix for mix in mixes])
    said = page_eval(f"{bodies}.map(b => {view}(b).includes('>{sentence}<'))")
    return list(zip(mixes, said, strict=True))


def test_only_a_complete_read_says_no_landings_are_in_flight():
    body = _inflight([]) | {"turn": None, "stages": []}
    keys = ("landings_unavailable", "landings_lagging")
    for mix, said in _said_empty("queue", "no landings in flight", body, keys):
        assert said is not any(mix.values()), mix


def test_only_complete_sources_say_no_changes_are_open():
    body = {"changes": [], "stages": STAGES}
    keys = (
        "prs_unavailable",
        "landings_unavailable",
        "landings_lagging",
        "batches_unavailable",
        "batches_lagging",
    )
    for mix, said in _said_empty("changes", "no open changes", body, keys):
        assert said is not any(mix.values()), mix
