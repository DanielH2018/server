"""The root-run worktree holder scan, against a fake /proc and a real unix socket.

A fake entry's `cwd` is a symlink, which `os.readlink` reads the way it reads the kernel's.
A `socket.socketpair()` stands in for the connection systemd hands the service: its
`SO_PEERCRED` names this test's own uid, so the root map names that uid's user.

Run: uv run pytest hosts/components/worktree-holders/tests/test_worktree_holders.py
"""

import json
import os
import pwd
import socket
import threading
from pathlib import Path

import pytest
import worktree_holders
from lib.socket_testing import listening, short_socket_path
from lib.worktrees import (
    WORKTREE_HOLDER_ROOTS,
    escape_holder,
    privileged_holders,
    read_answer,
)
from worktree_holders import answer, escape, main, render, scan, serve

# The shebang names /usr/bin/python3: root must not run an interpreter a non-root user can write.
ME = pwd.getpwuid(os.getuid()).pw_name


def _entry(proc: Path, pid: int, cwd: Path | None = None, environ: bytes | None = None):
    entry = proc / str(pid)
    entry.mkdir(parents=True)
    if cwd is not None:
        (entry / "cwd").symlink_to(cwd)
    if environ is not None:
        (entry / "environ").write_bytes(environ)
    return entry


def _mapped(tmp_path: Path, mapping) -> Path:
    roots = tmp_path / "worktree-holders.json"
    roots.write_text(json.dumps(mapping))
    return roots


def test_a_process_with_its_cwd_in_a_worktree_is_flagged(tmp_path):
    root = tmp_path / "worktrees"
    (root / "a").mkdir(parents=True)
    _entry(tmp_path / "proc", 7, cwd=root / "a", environ=b"")
    _entry(tmp_path / "proc", 8, cwd=tmp_path, environ=b"")

    assert scan(root, proc=tmp_path / "proc") == [(7, "cwd", str(root / "a"))]


def test_only_the_project_dir_value_leaves_environ_is_flagged(tmp_path):
    # A Claude process carries tokens in its environ, and the sweep journals this output.
    root = tmp_path / "worktrees"
    (root / "a").mkdir(parents=True)
    environ = f"TOKEN=secret\0CLAUDE_PROJECT_DIR={root / 'a'}\0".encode()
    _entry(tmp_path / "proc", 7, cwd=tmp_path, environ=environ)

    found = scan(root, proc=tmp_path / "proc")

    assert found == [(7, "CLAUDE_PROJECT_DIR", str(root / "a"))]
    assert "secret" not in repr(found)


def test_a_process_root_cannot_read_is_reported_unreadable_is_flagged(tmp_path):
    root = tmp_path / "worktrees"
    root.mkdir()
    (_entry(tmp_path / "proc", 7) / "cwd").write_text("")
    # Its cwd reads as outside the tree, so only its environ could name a worktree.
    (_entry(tmp_path / "proc", 8, cwd=tmp_path) / "environ").mkdir()

    found = scan(root, proc=tmp_path / "proc")

    assert sorted((pid, kind, why.split(":")[0]) for pid, kind, why in found) == [
        (7, "unreadable", "cwd"),
        (8, "unreadable", "environ"),
    ]


def test_a_process_that_exited_mid_scan_is_skipped_is_clean(tmp_path):
    root = tmp_path / "worktrees"
    root.mkdir()
    _entry(tmp_path / "proc", 7)

    assert scan(root, proc=tmp_path / "proc") == []


def _caller_reads(tree: Path, text: str):
    """What the caller makes of the service sending `text`, for `tree`."""
    return read_answer(text.encode("ascii"), tree, "worktree-holders.sock")


# Each name a line-at-a-time reader would misread: bare newline, forged holder line, U+2028
# (splitlines), tab.
LINE_BREAKERS = (
    "a\nnot a holder line",
    "a\n4242\tcwd\t/b",
    "a\u2028x",
    "a\tcwd",
    "a\x85",
)


@pytest.mark.parametrize("name", LINE_BREAKERS, ids=repr)
def test_a_cwd_with_a_line_break_is_reported_on_one_line_and_holds_only_its_tree_is_clean(
    tmp_path, name
):
    root = tmp_path / "worktrees"
    held, unrelated = root / name, root / "b"
    held.mkdir(parents=True)
    unrelated.mkdir()
    _entry(tmp_path / "proc", 7, cwd=held, environ=b"")
    text = f"ok\n{render(scan(root, proc=tmp_path / 'proc'))}end\n"

    assert len(text.split("\n")) == 4
    assert _caller_reads(held, text) == [(7, f"cwd {escape(str(held))}")]
    assert _caller_reads(unrelated, text) == []


def test_the_helper_and_the_callers_escape_one_way_is_clean():
    # The shell caller compares escaped forms, so both sides must escape identically.
    for value in (*LINE_BREAKERS, "/plain/path", "caf\u00e9", "\udcff", "back\\slash"):
        assert escape(value) == escape_holder(value)
        assert escape(value).isascii() and escape(value).isprintable()


def test_main_answers_under_the_callers_mapped_root_is_flagged(tmp_path):
    # The root comes from the uid-keyed map: the agent user's removal in its clone sees the
    # operator's process.
    root = tmp_path / "clone" / ".claude" / "worktrees"
    (root / "a").mkdir(parents=True)
    _entry(tmp_path / "proc", 7, cwd=root / "a", environ=b"")
    service, caller = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with caller:
        code = main(
            ["worktree-holders"],
            roots=_mapped(tmp_path, {ME: str(root)}),
            proc=tmp_path / "proc",
            fd=service.detach(),
        )
        sent = caller.recv(65536).decode()

    assert (code, sent) == (0, f"ok\n7\tcwd\t{root / 'a'}\nend\n")


def test_a_uid_the_map_does_not_root_is_refused_is_flagged(tmp_path):
    # Fail closed: each refusal carries no `end`, so a caller cannot read it as "no holders".
    proc = tmp_path / "proc"
    proc.mkdir()

    for roots in (
        tmp_path / "absent.json",
        _mapped(tmp_path, {"someone-else": str(tmp_path)}),
        _mapped(tmp_path, {ME: "relative/worktrees"}),
    ):
        text = answer(os.getuid(), roots=roots, proc=proc)
        assert text.startswith("refused\t") and text.count("\n") == 1, roots
        assert _caller_reads(tmp_path / "a", text)[0][0] == 0, roots


def test_only_a_root_that_resolves_to_itself_is_scanned_is_flagged(tmp_path):
    root = tmp_path / "clone" / "worktrees"
    (root / "a").mkdir(parents=True)
    (tmp_path / "linked-root").symlink_to(root)
    (tmp_path / "linked-parent").symlink_to(tmp_path / "clone")
    proc = tmp_path / "proc"
    _entry(proc, 7, cwd=root / "a", environ=b"")

    scanned = answer(os.getuid(), _mapped(tmp_path, {ME: str(root)}), proc)

    assert scanned == f"ok\n7\tcwd\t{root / 'a'}\nend\n"
    for linked in (tmp_path / "linked-root", tmp_path / "linked-parent" / "worktrees"):
        text = answer(os.getuid(), _mapped(tmp_path, {ME: str(linked)}), proc)
        assert text.startswith("refused\t") and text.count("\n") == 1, linked
        assert _caller_reads(linked / "a", text)[0][0] == 0, linked


def test_the_helper_and_the_caller_read_one_root_map_is_clean():
    assert worktree_holders.ROOTS == Path(WORKTREE_HOLDER_ROOTS)


def _serving(sock: Path, roots: Path, proc: Path) -> threading.Thread:
    """A listener at `sock` that answers one connection the way the service does."""
    listener = listening(sock)

    def one():
        with listener:
            conn, _ = listener.accept()
            with conn:
                serve(conn, roots, proc)

    thread = threading.Thread(target=one, daemon=True)
    thread.start()
    return thread


def test_the_caller_reads_the_service_over_a_real_socket_is_flagged(tmp_path):
    # The transport end to end: connect, the kernel's SO_PEERCRED, the framed answer, the parse.
    root = tmp_path / "worktrees"
    (root / "a\u2028b").mkdir(parents=True)
    _entry(tmp_path / "proc", 7, cwd=root / "a\u2028b", environ=b"")
    with short_socket_path() as sock:
        thread = _serving(sock, _mapped(tmp_path, {ME: str(root)}), tmp_path / "proc")
        found = privileged_holders(root / "a\u2028b", sock=str(sock), root=root)
        thread.join(timeout=10)

    assert found == [(7, f"cwd {escape(str(root / 'a\u2028b'))}")]
