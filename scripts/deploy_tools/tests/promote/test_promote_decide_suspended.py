"""D5.1d's race in `promote.py decide`: a revision that changes a suspended tag holds.

A PR whose checks ran before a suspend merged can still merge after it, so `decide` holds a
revision whose `own` digest differs from `last-good`'s for a tag suspended at both ends. The
cases run the CLI over the fake forge in `_promote_fakes.py`. The hold's post
(#5359) runs through `promote.main` with a fake sender in place of Discord.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_promote_decide_suspended.py
"""

from deploy_tools import forge
from deploy_tools import promote
import pytest
from _promote_fakes import World, bundle_files


def _bundle(headlamp: str, suspended: bool, texbrain: str = "t") -> dict[str, bytes]:
    return bundle_files(
        {
            "headlamp": {
                "own": headlamp,
                "footprint": headlamp,
                "suspended": suspended,
            },
            "texbrain": {"own": texbrain, "footprint": texbrain, "suspended": False},
            "_unclassified": {"own": "u", "footprint": "u"},
        }
    )


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path, size=2)
    base = w.commits[-1]
    w.set_prod(base, files=_bundle("a", suspended=True))
    w.set_last_good(base)
    return w


def _decide(world, monkeypatch, capsys):
    return world.decide(monkeypatch, capsys, trigger=world.commits[-1])


def test_a_revision_that_changes_a_tag_suspended_at_both_ends_holds(
    world, monkeypatch, capsys
):
    r = world.commit("change headlamp while it is suspended")
    world.publish(r, files=_bundle("b", suspended=True))
    result = _decide(world, monkeypatch, capsys)
    assert (result.exit_code, result.outputs["verdict"]) == (0, "held"), result.stderr
    assert world.run.written == [("DEPLOY_HOLD", f"{r} suspended-changed=headlamp")]
    assert result.outputs["suspended_hold"] == f"{r} suspended-changed=headlamp"


@pytest.mark.parametrize(
    "files",
    [_bundle("b", suspended=False), _bundle("a", suspended=True, texbrain="t2")],
    ids=["resumes-the-tag", "changes-another-tag"],
)
def test_a_revision_that_resumes_or_leaves_alone_the_suspended_tag_is_promoted(
    world, monkeypatch, capsys, files
):
    r = world.commit("another change")
    world.publish(r, files=files)
    result = _decide(world, monkeypatch, capsys)
    assert result.outputs["verdict"] == "promote", result.stderr
    assert result.outputs["target"] == r and world.run.written == []
    assert result.outputs["suspended_hold"] == ""


R = "ab" * 20


def _hold(hold: str, post) -> int:
    return promote.main(["hold", R, "--hold", hold], post=post)


def test_the_hold_posts_its_tags_and_the_way_out():
    sent: list[str] = []
    assert _hold(f"{R} suspended-changed=headlamp,texbrain", sent.append) == 0
    (message,) = sent
    assert f"DEPLOY_HOLD set to `{R} suspended-changed=headlamp,texbrain`" in message
    assert "changes headlamp, texbrain" in message and "prod did not move" in message
    assert "reverts the change or resumes the tag" in message
    assert len(message) <= forge.DISCORD_MAX
