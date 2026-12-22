import datetime as dt
import re

from lib.exit_codes import RECOVERY_KIT_BAD_ARGS, RECOVERY_KIT_OK, RECOVERY_KIT_STALE
from lib.repo_paths import REPO
from lib import yaml_fast
from secrets_mgmt.recovery_kit import (
    AUDIT_PERIOD_DAYS,
    KIT,
    MAX_AGE_DAYS,
    VAULT_EXPORT,
    VAULT_EXPORT_CADENCE_DAYS,
    VAULT_EXPORT_GRACE_DAYS,
    VAULT_EXPORT_MAX_AGE_DAYS,
    main,
    read_dates,
)

TODAY = dt.date(2026, 11, 14)
AUDIT_TIMER = (
    REPO / "hosts/components/secret-rotation/units/homelab-secret-rotation-audit.timer"
)


def _stamp(
    tmp_path, refreshed: dt.date | None = TODAY, vault_export: dt.date | None = TODAY
):
    stamp = tmp_path / "recovery_kit.yml"
    lines = []
    if refreshed is not None:
        lines.append(f"refreshed: '{refreshed}'")
    if vault_export is not None:
        lines.append(f"vault-export: '{vault_export}'")
    stamp.write_text("".join(f"{line}\n" for line in lines))
    return stamp


def _check(stamp, capsys) -> tuple[int, str]:
    rc = main(["check"], stamp=stamp, today=TODAY)
    return rc, capsys.readouterr().out


def test_a_kit_refreshed_within_the_limit_is_clean(tmp_path, capsys):
    refreshed = TODAY - dt.timedelta(days=MAX_AGE_DAYS)

    rc, out = _check(_stamp(tmp_path, refreshed=refreshed), capsys)

    assert rc == RECOVERY_KIT_OK
    assert f"{MAX_AGE_DAYS} days ago" in out


def test_a_kit_past_the_limit_is_flagged(tmp_path, capsys):
    refreshed = TODAY - dt.timedelta(days=MAX_AGE_DAYS + 1)

    rc, out = _check(_stamp(tmp_path, refreshed=refreshed), capsys)

    assert rc == RECOVERY_KIT_STALE
    assert f"last done {refreshed}, {MAX_AGE_DAYS + 1} days ago" in out
    assert "recovery_kit.py record" in out


def test_a_missing_stamp_is_flagged(tmp_path, capsys):
    rc, out = _check(tmp_path / "recovery_kit.yml", capsys)

    assert rc == RECOVERY_KIT_STALE
    assert "no date for the off-site recovery kit refresh is recorded" in out


def test_a_stamp_without_a_date_is_flagged(tmp_path, capsys):
    stamp = tmp_path / "recovery_kit.yml"
    stamp.write_text(f"refreshed: soon\nvault-export: '{TODAY}'\n")

    rc, out = _check(stamp, capsys)

    assert rc == RECOVERY_KIT_STALE
    assert "no date for the off-site recovery kit refresh is recorded" in out


def test_a_stamp_dated_after_today_is_flagged(tmp_path, capsys):
    stamp = _stamp(tmp_path, refreshed=TODAY + dt.timedelta(days=1))

    rc, out = _check(stamp, capsys)

    assert rc == RECOVERY_KIT_STALE
    assert "after today" in out


def test_a_vault_export_at_its_cadence_plus_grace_is_clean(tmp_path, capsys):
    exported = TODAY - dt.timedelta(days=VAULT_EXPORT_MAX_AGE_DAYS)

    rc, out = _check(_stamp(tmp_path, vault_export=exported), capsys)

    assert rc == RECOVERY_KIT_OK
    assert f"the offline vault export {exported}" in out


def test_a_vault_export_past_its_cadence_plus_grace_is_flagged(tmp_path, capsys):
    exported = TODAY - dt.timedelta(days=VAULT_EXPORT_MAX_AGE_DAYS + 1)

    rc, out = _check(_stamp(tmp_path, vault_export=exported), capsys)

    assert rc == RECOVERY_KIT_STALE
    assert f"the offline vault export was last done {exported}" in out
    assert "recovery_kit.py record --vault-export" in out


def test_a_missing_vault_export_is_flagged(tmp_path, capsys):
    rc, out = _check(_stamp(tmp_path, vault_export=None), capsys)

    assert rc == RECOVERY_KIT_STALE
    assert "no date for the offline vault export is recorded" in out
    assert "record --vault-export --date YYYY-MM-DD" in out


def test_a_vault_export_dated_after_today_is_flagged(tmp_path, capsys):
    stamp = _stamp(tmp_path, vault_export=TODAY + dt.timedelta(days=1))

    rc, out = _check(stamp, capsys)

    assert rc == RECOVERY_KIT_STALE
    assert "dates the offline vault export" in out
    assert "after today" in out


def test_every_stale_date_is_reported_on_one_line(tmp_path, capsys):
    rc, out = _check(_stamp(tmp_path, refreshed=None, vault_export=None), capsys)

    assert rc == RECOVERY_KIT_STALE
    assert out.count("\n") == 1
    assert "kit refresh" in out
    assert "vault export" in out


def test_the_vault_export_grace_is_one_audit_period(capsys):
    """The grace is the gap to the next audit, so the timer must stay daily."""
    on_calendar = re.findall(r"^OnCalendar=(.+)$", AUDIT_TIMER.read_text(), re.M)

    assert on_calendar == ["*-*-* 08:30:00"], (
        "the audit timer's schedule changed; re-derive AUDIT_PERIOD_DAYS from it"
    )
    assert AUDIT_PERIOD_DAYS == 1
    assert VAULT_EXPORT_GRACE_DAYS == AUDIT_PERIOD_DAYS
    assert VAULT_EXPORT_MAX_AGE_DAYS == VAULT_EXPORT_CADENCE_DAYS + AUDIT_PERIOD_DAYS


def test_record_writes_a_stamp_check_reads_as_fresh(tmp_path, capsys):
    stamp = tmp_path / "recovery_kit.yml"

    assert main(["record"], stamp=stamp, today=TODAY) == RECOVERY_KIT_OK
    assert (
        main(["record", "--vault-export"], stamp=stamp, today=TODAY) == RECOVERY_KIT_OK
    )
    assert read_dates(stamp) == {KIT: TODAY, VAULT_EXPORT: TODAY}
    assert _check(stamp, capsys)[0] == RECOVERY_KIT_OK


def test_record_takes_an_earlier_date(tmp_path):
    stamp = tmp_path / "recovery_kit.yml"

    main(["record", "--date", "2026-10-01"], stamp=stamp, today=TODAY)

    assert read_dates(stamp)[KIT] == dt.date(2026, 10, 1)


def test_record_refuses_a_date_after_today(tmp_path):
    stamp = tmp_path / "recovery_kit.yml"

    rc = main(["record", "--date", "2026-11-15"], stamp=stamp, today=TODAY)

    assert rc == RECOVERY_KIT_BAD_ARGS
    assert not stamp.exists()


def test_record_refuses_a_stamp_that_does_not_parse(tmp_path):
    stamp = tmp_path / "recovery_kit.yml"
    original = "refreshed: '2026-10-01'\nvault-export: [unclosed\n"
    stamp.write_text(original)

    rc = main(["record", "--vault-export"], stamp=stamp, today=TODAY)

    assert rc == RECOVERY_KIT_BAD_ARGS
    assert stamp.read_text() == original


def test_recording_the_kit_keeps_the_fields_it_does_not_own(tmp_path):
    stamp = tmp_path / "recovery_kit.yml"
    stamp.write_text("vault-export: '2026-11-01'\nnote: kept\n")

    main(["record"], stamp=stamp, today=TODAY)

    assert yaml_fast.safe_load(stamp.read_text()) == {
        "vault-export": "2026-11-01",
        "note": "kept",
        "refreshed": str(TODAY),
    }


def test_recording_the_vault_export_keeps_the_kit_date(tmp_path):
    stamp = _stamp(tmp_path, refreshed=dt.date(2026, 10, 1), vault_export=None)

    main(["record", "--vault-export", "--date", "2026-11-10"], stamp=stamp, today=TODAY)

    assert read_dates(stamp) == {
        KIT: dt.date(2026, 10, 1),
        VAULT_EXPORT: dt.date(2026, 11, 10),
    }
