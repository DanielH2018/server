"""host_lib's shared log helpers: `logfmt`, `log`, the crash hook, the textfile writes.

Every host-shipped script prints through the one journald-aware `log`, and the logfmt emitters share
one quoting rule. The deploy annotation line comes from one function, so a failure and a success match.
"""

import os
import stat
import subprocess
import sys
from pathlib import Path


import host_lib
import pytest

CHECK_LIB = (
    Path(__file__).resolve().parents[3]
    / "components/check-lib/files/homelab-check-lib.sh"
)


def _journal(monkeypatch, path):
    """Make `path` the stream systemd's `JOURNAL_STREAM` names, and return it open."""
    path.touch()
    st = path.stat()
    monkeypatch.setenv("JOURNAL_STREAM", f"{st.st_dev}:{st.st_ino}")
    return open(path, "w")


def test_logfmt_quotes_only_a_value_a_logfmt_parser_would_split():
    fields = {"a": "x", "b": "", "c": "two words", "d": 'q"t', "e": None, "f": "k=v"}
    assert host_lib.logfmt(fields) == 'a=x b= c="two words" d="q\\"t" e= f="k=v"'


def test_log_prefixes_the_tag_and_appends_fields(capsys, monkeypatch):
    monkeypatch.delenv("JOURNAL_STREAM", raising=False)
    host_lib.log("built", host_lib.WARNING, tag="homelab-builder", sha="abc", n=2)
    assert capsys.readouterr().out == "homelab-builder: built sha=abc n=2\n"


def test_a_leveled_line_carries_its_priority_on_every_line_on_the_journal(
    tmp_path, monkeypatch
):
    with _journal(monkeypatch, tmp_path / "journal") as out:
        host_lib.log("failed:\nTraceback", host_lib.ERR, tag="x", stream=out)
        host_lib.log("plain", tag="x", stream=out)
    assert (
        tmp_path / "journal"
    ).read_text() == "<3>x: failed:\n<3>Traceback\nx: plain\n"


def test_the_excepthook_files_an_uncaught_traceback_at_err_on_the_journal(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    with _journal(monkeypatch, tmp_path / "journal") as err:
        monkeypatch.setattr(sys, "stderr", err)
        host_lib.install_excepthook()
        try:
            raise RuntimeError("tick crashed")
        except RuntimeError as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)
    lines = (tmp_path / "journal").read_text().splitlines()
    assert lines[0] == "<3>Traceback (most recent call last):"
    assert lines[-1] == "<3>RuntimeError: tick crashed"
    assert all(line.startswith("<3>") for line in lines)


def test_write_textfile_writes_0644_and_leaves_only_the_target(tmp_path):
    path = tmp_path / "check.prom"
    host_lib.write_textfile(str(path), "a 1\n")
    host_lib.write_textfile(str(path), b"a 2\n")
    assert path.read_text() == "a 2\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert os.listdir(tmp_path) == ["check.prom"]


def _list_one_check(monkeypatch, tmp_path, check: str, deadline_s: int) -> None:
    listed = tmp_path / "expected-checks.list"
    listed.write_text(
        f'homelab_check_expected_deadline_seconds{{check="{check}",severity="warning"}} '
        f"{deadline_s}\n"
    )
    monkeypatch.setenv("CHECK_LIST", str(listed))


def test_a_check_the_list_does_not_hold_raises_and_writes_nothing(
    monkeypatch, tmp_path
):
    _list_one_check(monkeypatch, tmp_path, "cc", 60)
    with pytest.raises(OSError, match="no deadline for check c in "):
        host_lib.write_check_textfile(tmp_path / "c.prom", "c", success=True, started=0)
    assert not (tmp_path / "c.prom").exists()


def test_the_check_textfile_declares_what_homelab_check_lib_declares(
    monkeypatch, tmp_path
):
    # node-exporter drops every series whose file disagrees with another on HELP or TYPE.
    _list_one_check(monkeypatch, tmp_path, "c", 60)
    (tmp_path / "py").mkdir()
    (tmp_path / "sh").mkdir()
    host_lib.write_check_textfile(
        tmp_path / "py" / "c.prom",
        "c",
        success=False,
        started=0,
        now=5,
        causes=["a", "b"],
    )
    subprocess.run(
        ["bash", "-c", f'source "{CHECK_LIB}" && write_check_textfile c 0 5 60'],
        env={
            **os.environ,
            "TEXTFILE_DIR": str(tmp_path / "sh"),
            "CHECK_DURATION_S": "5",
            "CHECK_CAUSES": "a b",
        },
        check=True,
        timeout=30,
    )
    assert (tmp_path / "py" / "c.prom").read_text() == (
        tmp_path / "sh" / "c.prom"
    ).read_text()
