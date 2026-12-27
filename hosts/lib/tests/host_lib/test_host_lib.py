"""Behavioural tests for host_lib — the shared I/O shell for the host components' scripts.

test_host_lib_discord_spool.py holds discord_post, and test_host_lib_log.py the log helpers.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import host_lib


def _import_alone(directory: Path) -> subprocess.CompletedProcess:
    """`import host_lib` with `directory` as the only first-party sys.path entry.

    `-I` drops the cwd, PYTHONPATH and user site; `-S` skips site-packages, whose
    editable-install `.pth` would put `scripts/` on the path.
    """
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            f"import sys; sys.path.insert(0, {str(directory)!r}); import host_lib",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_host_lib_imports_with_no_sibling_module(tmp_path):
    # configarr's health pod and every /opt copy carry host_lib.py alone.
    shutil.copy(host_lib.__file__, tmp_path / "host_lib.py")
    proc = _import_alone(tmp_path)
    assert proc.returncode == 0, proc.stderr


def test_a_first_party_import_fails_the_standalone_import(tmp_path):
    """Red-proof: the standalone import cannot reach a module under `scripts/`."""
    source = Path(host_lib.__file__).read_text()
    (tmp_path / "host_lib.py").write_text("from lib import git\n" + source)
    proc = _import_alone(tmp_path)
    assert proc.returncode != 0
    assert "No module named 'lib'" in proc.stderr, proc.stderr


def test_parse_env_file_skips_comments_and_splits_on_first_equals(tmp_path):
    p = tmp_path / "config.env"
    p.write_text("# a comment\nA=1\nB=x=y\n\n  \nNOEQUALS\n")
    assert host_lib.parse_env_file(str(p)) == {"A": "1", "B": "x=y"}


def _kubectl(outcome: subprocess.CompletedProcess | Exception):
    """What a `kubectl get pod` whose subprocess gives `outcome` returns, and that call."""
    run = mock.Mock(side_effect=[outcome])
    with mock.patch("host_lib.subprocess.run", run):
        result = host_lib.kubectl_runner("k3s kubectl", "homelab", 30)("get", "pod")
    return result, run.call_args


def test_a_call_returns_stdout_on_success_and_stderr_on_failure():
    """The caller reports the reason without branching, so the failing half must carry it."""
    result, _ = _kubectl(subprocess.CompletedProcess([], 0, "pods", "noise"))
    assert result == (0, "pods")
    result, _ = _kubectl(subprocess.CompletedProcess([], 1, "", "NotFound"))
    assert result == (1, "NotFound")


def test_the_binary_namespace_and_args_reach_the_subprocess():
    _, call = _kubectl(subprocess.CompletedProcess([], 0, "", ""))
    assert call.args[0] == ["k3s", "kubectl", "-n", "homelab", "get", "pod"]


def test_a_timeout_is_distinct_from_a_cluster_refusal():
    (rc, msg), _ = _kubectl(subprocess.TimeoutExpired(cmd="kubectl", timeout=30))
    assert rc == host_lib.KUBECTL_TIMEOUT_RC
    assert "timed out" in msg


def test_an_unrunnable_binary_is_distinct_from_a_timeout():
    (rc, msg), _ = _kubectl(OSError("No such file or directory: 'k3s'"))
    assert rc == host_lib.KUBECTL_UNRUNNABLE_RC
    assert rc != host_lib.KUBECTL_TIMEOUT_RC
    assert "could not run kubectl" in msg


def test_local_bin_is_prepended_when_the_path_omits_it(monkeypatch):
    """Cron's default PATH omits /usr/local/bin, where both k3s and kubectl live."""
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("KUBECONFIG", "/home/ubuntu/.kube/config")
    _, call = _kubectl(subprocess.CompletedProcess([], 0, "", ""))
    env = call.kwargs["env"]
    assert env["PATH"].split(":")[0] == host_lib.LOCAL_BIN
    # KUBECONFIG is the caller's job, so the runner must not drop it.
    assert env["KUBECONFIG"] == "/home/ubuntu/.kube/config"


# journal_reader: a cron's `logger` line is only evidence once something reads it back


def test_journal_reader_returns_the_windows_messages_one_per_line():
    reader = host_lib.journal_reader("/bin/echo", 26, 10)
    lines = reader("b2-retention")
    assert lines is not None
    # /bin/echo prints the argv back, which is enough to assert the tag and the window reach it.
    assert "-t b2-retention" in lines[0]
    assert "--since -26h" in lines[0]
    assert "--output=cat" in lines[0]


def test_journal_reader_returns_none_when_the_read_itself_failed():
    """None and [] are different answers: a broken journalctl must not read as a quiet cron."""
    assert host_lib.journal_reader("/bin/false", 26, 10)("b2-retention") is None
    assert host_lib.journal_reader("/nonexistent/journalctl", 26, 10)("x") is None


# file_mtime: "the file is gone" and "I could not look" are different answers


def test_file_mtime_separates_a_missing_file_from_one_it_cannot_stat(tmp_path):
    """A missing cron entry is a fault; an unstattable one is a permissions problem."""
    assert host_lib.file_mtime(str(tmp_path / "no-such-cron")) == (None, False)
    # A path under a non-directory: the stat raises ENOTDIR, not FileNotFoundError.
    not_a_dir = tmp_path / "file"
    not_a_dir.write_text("")
    os.utime(not_a_dir, (1_700_000_000, 1_700_000_000))
    assert host_lib.file_mtime(str(not_a_dir)) == (1_700_000_000, False)
    assert host_lib.file_mtime(str(not_a_dir / "child")) == (None, True)


def test_an_exported_transcript_is_cut_at_the_cap(tmp_path):
    """A session cannot fill the controller's disk through the transcript it leaves."""
    transcript = tmp_path / ".claude" / "projects" / "-clone" / "s1.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("0123456789abcdef")

    host_lib.export_transcript(str(tmp_path), str(tmp_path), limit=8)

    assert (tmp_path / host_lib.TRANSCRIPT_NAME).read_bytes() == b"01234567"
