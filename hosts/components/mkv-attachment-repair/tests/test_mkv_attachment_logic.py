"""The attachment names ffmpeg refuses, their replacements, and the sweep's verdict."""

import mkv_attachment_logic as mal


def test_name_with_space_is_flagged():
    assert not mal.is_safe("Nexa Bold.otf")
    assert mal.plan(["Nexa Bold.otf"]) == [("Nexa Bold.otf", "Nexa_Bold.otf")]


def test_underscores_and_dashes_are_clean():
    assert mal.is_safe("Nexa-Bold_2.otf")
    assert mal.plan(["Nexa-Bold_2.otf"]) == []


def test_non_ascii_name_is_flagged():
    assert not mal.is_safe("ゴシック.ttf")
    ((old, new),) = mal.plan(["ゴシック.ttf"])
    assert old == "ゴシック.ttf"
    assert mal.is_safe(new)


def test_two_unsafe_names_collide_to_distinct_outputs():
    """`Nexa Bold.otf` and `Nexa+Bold.otf` both map to `Nexa_Bold.otf` — mkvpropedit selects the
    attachment to rewrite BY NAME, so a duplicate would make the second rewrite ambiguous."""
    renames = mal.plan(["Nexa Bold.otf", "Nexa+Bold.otf"])
    news = [new for _, new in renames]
    assert len(set(n.lower() for n in news)) == 2, news
    assert all(mal.is_safe(n) for n in news)


def test_rename_never_lands_on_an_existing_safe_name():
    renames = mal.plan(["Nexa_Bold.otf", "Nexa Bold.otf"])
    assert renames == [("Nexa Bold.otf", "Nexa_Bold_1.otf")]


def test_zero_scanned_is_down():
    ok, msg = mal.verdict(0, 0, [])
    assert not ok
    assert "no mkv files" in msg


def test_a_failure_is_down_even_with_files_scanned():
    ok, msg = mal.verdict(61, 20, ["x.mkv: mkvpropedit rc=2"])
    assert not ok
    assert "FAILED" in msg
    assert "x.mkv" in msg


def test_a_directory_root_is_walked_recursively(tmp_path):
    (tmp_path / "tv" / "Show").mkdir(parents=True)
    (tmp_path / "tv" / "Show" / "a.mkv").touch()
    (tmp_path / "tv" / "Show" / "b.mp4").touch()
    assert mal.iter_targets([tmp_path]) == [tmp_path / "tv" / "Show" / "a.mkv"]
