"""`role_dirs` skips a retired role's debris, and an empty directory is not debris."""

from _role_census import role_dirs


def test_an_empty_directory_is_still_a_role(tmp_path):
    """git cannot leave an empty directory behind, so one exists because a person or a script
    made it — and a caller passing its own `roles_dir` (the Renovate guards build synthetic
    roles) must still see what it built."""
    (tmp_path / "hand-made").mkdir()

    assert [p.name for p in role_dirs(tmp_path)] == ["hand-made"]
