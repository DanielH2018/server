import json

from state_push import main, verdict

# The good state file is stamped at this epoch and `main` measures its age from the same one,
# so the `up` line does not depend on how fast the suite runs.
NOW = 1_780_000_000

HOUR = 3600.0


def test_failed_run_is_down_with_its_own_message():
    ok, msg = verdict(
        {"ok": False, "msg": "Sonarr unreachable"}, 1 * HOUR, 26 * HOUR, "scan"
    )
    assert not ok
    assert "Sonarr unreachable" in msg


def test_stale_success_is_down():
    ok, msg = verdict({"ok": True, "msg": "clean"}, 40 * HOUR, 26 * HOUR, "scan")
    assert not ok
    assert "40.0h ago" in msg


def test_main_prints_an_up_line_for_a_fresh_good_state(tmp_path, capsys):
    good = tmp_path / "a.json"
    good.write_text(json.dumps({"ts": NOW, "ok": True, "msg": "fine"}))
    main(["state_push.py", "repair", str(good), "1.2"], now=NOW)
    assert capsys.readouterr().out == "up\trepair ok 0.0h ago: fine\n"


def test_main_prints_a_down_line_for_a_missing_state(tmp_path, capsys):
    main(["state_push.py", "repair", str(tmp_path / "missing.json"), "1.2"])
    assert capsys.readouterr().out.startswith("down\tno state file at ")
