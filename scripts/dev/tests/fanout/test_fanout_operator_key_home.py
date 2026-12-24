"""`launch` sends a batch that needs the operator's age key to daniel-box without a `--host` pin.

daniel-server reads as the roomier host in each test, so a batch lands on daniel-box only
because `operator_key_homes` pinned it there.
"""

from dev.fanout_lib.place import main
from _fanout_fakes import HOST_KEY, fake_tools, labelled_issue, ok

BOX = f"1\n12884901888\n1\n12884901888\n0\n33554432\n{HOST_KEY}\n"
ROOMIER_SERVER = f"1\n24884901888\n1\n24884901888\n0\n33554432\n{HOST_KEY}\n"


def _launched_on(issue_text: str, tmp_path) -> list[str]:
    tools, run = fake_tools(
        answers={"daniel-box": ok(BOX), "daniel-server": ok(ROOMIER_SERVER)},
        issues=[labelled_issue(5, issue_text)],
    )
    launch = ["launch", "--batch", "5", "--manifest-root", str(tmp_path)]
    assert main(launch, tools) == 0
    return [c[0] for c in run.host_calls if "worktree add" in c[1]]


def test_an_unpinned_batch_citing_a_secrets_file_is_placed_on_daniel_box(tmp_path):
    assert _launched_on("rotates `secrets/values/a_token.sops.env`", tmp_path) == [
        "daniel-box"
    ]


def test_an_unpinned_batch_whose_verify_by_runs_the_ui_marker_is_placed_on_daniel_box(
    tmp_path,
):
    verify_by = "## Verify-by\n`uv run pytest -m ui -k jupyter -n0`"
    assert _launched_on(verify_by, tmp_path) == ["daniel-box"]
