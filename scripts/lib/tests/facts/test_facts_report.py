"""`fact_status.py report`: the backlog ranked by reads, the heads and the session bytes."""

from datetime import datetime, timedelta, timezone

from lib.facts.citations import Citation
from lib.facts.report import doc_reads, ranked_backlog

# A fixed epoch: the log rows and commit dates are set against it, never the live clock.
_NOW = datetime(2026, 10, 10, 12, tzinfo=timezone.utc)


def test_the_backlog_is_the_sections_citing_nothing_ranked_by_their_docs_reads(
    tmp_path,
):
    now = _NOW
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    old = (now - timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
    log = tmp_path / "instructions.log"
    (tmp_path / "instructions.log.1").write_text(
        f"{stamp} [aaaaaaaa] session_start    Project  CLAUDE.md\n"
    )
    log.write_text(
        f"{stamp} [aaaaaaaa] session_start    Project  CLAUDE.md\n"
        f"{stamp} [bbbbbbbb] path_glob_match  Project  "
        "/srv/repo/.claude/worktrees/claude+x/a/CLAUDE.md trigger=a/x.py\n"
        f"{stamp} [        ] bash_path_match  Project  /srv/repo/a/CLAUDE.md\n"
        f"{stamp} [bbbbbbbb] path_glob_match  Project  a/CLAUDE.md\n"
        f"{old} [cccccccc] path_glob_match  Project  b/CLAUDE.md\n"
        f"{stamp} [cccccccc] session_start    User     /home/u/.claude/CLAUDE.md\n"
    )
    by_unit = {
        "CLAUDE.md#Root": [],
        "a/CLAUDE.md#Rule": [],
        "a/CLAUDE.md#Gate": [Citation("path", "a/x.py", "a/x.py", "")],
        "b/CLAUDE.md#Old": [],
    }
    reads = doc_reads(
        log,
        {"CLAUDE.md", "a/CLAUDE.md", "b/CLAUDE.md"},
        now - timedelta(days=30),
        ("/srv/repo",),
    )

    assert ranked_backlog(by_unit, reads) == [
        ("a/CLAUDE.md#Rule", 3),
        ("CLAUDE.md#Root", 2),
        ("b/CLAUDE.md#Old", 0),
    ]
