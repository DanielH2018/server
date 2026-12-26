from lib.progress import OnChange


def test_a_repeated_line_is_emitted_once_and_a_changed_line_again():
    out = []
    progress = OnChange(out.append)
    for line in ["waiting on a, b", "waiting on a, b", "waiting on a", "waiting on a"]:
        progress(line)
    assert out == ["waiting on a, b", "waiting on a"]
