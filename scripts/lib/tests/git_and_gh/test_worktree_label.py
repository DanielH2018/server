from lib.worktree_label import (
    read_label,
    with_label,
    write_label,
)


def test_a_written_label_reads_back_and_is_shown_beside_the_name(tmp_path):
    write_label(tmp_path, "  #1345 Fix the cert watcher\n")
    assert read_label(tmp_path) == "#1345 Fix the cert watcher"
    assert with_label("agent-a1", tmp_path) == "agent-a1 [#1345 Fix the cert watcher]"
