from lib.fanout_branch import batch_issues


def test_batch_issues_reads_every_shape_a_batch_name_takes():
    assert batch_issues("fanout-12183") == (12183,)
    assert batch_issues("worktree-fanout-11187-12043") == (11187, 12043)
    assert batch_issues("worktree-agent+fanout-7") == (7,)
    assert batch_issues("claude/landing-queue-model") == ()
