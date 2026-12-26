"""Every stderr line `fanout.py place` prints carries argparse's `<prog>:` prefix.

One `place launch` run mixed `fanout.py: error:` lines with lines that carried no prefix at
all, so a grep for the prefix missed part of what a run reported. Each case drives one path
through `main` and checks every stderr line the run printed, not only the one it expects.
Several cases feed multi-line remote stderr, because a message that embeds it unflattened
leaves its second line unprefixed.

Run: uv run pytest scripts/dev/tests/fanout/test_fanout_place_stderr.py
"""

import pytest

from dev.fanout_lib.manifest import Batch, Manifest, save
from dev.fanout_lib.place import main
from _fanout_fakes import fake_tools

RUN_ID = "20260101T000010Z"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("not json", "Expecting value"),
        (f'{{"run_id": "{RUN_ID}", "batches": []}}', "no 'orchestrator_branch' field"),
        (None, "batch worktree '/w 1' is not a plain word"),
    ],
    ids=["not-json", "missing-field", "worktree-with-a-space"],
)
def test_a_refused_manifest_is_one_line_rather_than_a_traceback(
    tmp_path, capsys, monkeypatch, text, reason
):
    monkeypatch.setattr("sys.argv", ["fanout.py"])
    batch = Batch("1", "daniel-box", "/w1", "b", "fanout-1", [1], "t")
    manifest = save(Manifest(RUN_ID, "worktree-orch", [batch]), root=tmp_path)
    manifest.write_text(text or manifest.read_text().replace('"/w1"', '"/w 1"'))
    tools, calls = fake_tools()
    for command, *rest in (
        ["status"],
        ["stop"],
        ["clean"],
        ["abandon", "1"],
        ["resume", "1"],
    ):
        argv = [command, RUN_ID, *rest, "--manifest-root", str(tmp_path)]
        assert main(argv, tools) == 64
        assert not calls.calls
        [line] = capsys.readouterr().err.splitlines()
        assert line.startswith(f"fanout.py: error: fan-out run {RUN_ID}: {reason}")
