"""The Discord page `claude-triage-report-alert@` posts when a triage run finishes.

The runner's `--page` mode builds it from the run record, and the unit posts it with curl.
"""

import json
import re
import shlex
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

import claude_triage_run as run
import pytest
from _setup_render import render_component_text

EPISODE = "20261221t2357-alert-k8scontainercrashlooping-k3s"
BASE = "https://artifacts.example.test/a/daniel-box-claude-triage/"
LINK = f"{BASE}triage-{EPISODE}.html"
UNIT = "claude-triage-report-alert@.service.j2"
# A quote, a backslash, newlines, control characters, a lone surrogate, mentions, links and the
# unit's own curl variable.
HOSTILE = (
    'a "quote" \\ \n@everyone [click](https://evil.example) `out` https://evil.example '
    "\u202e\x07\ud800 discord.gg/x {{webhook:trim}} "
)


def _record(**overrides) -> dict:
    return {
        "episode_id": EPISODE,
        "episode": {"monitor": "K8sContainerCrashLooping", "service": "k3s"},
        "state": "diagnosed",
        "diagnosis": {
            "root_cause": "The node ran short of memory. The leases expired.",
            "proposed_fix": "Move the test work to daniel-server.",
            "confidence": "high",
        },
        "error": "",
        "report": "https://attacker.example/x.html",
        "finished": "2026-12-21 23:59 UTC",
        **overrides,
    }


def _hostile_record() -> dict:
    return _record(
        state="failed",
        episode={"monitor": HOSTILE, "service": HOSTILE},
        diagnosis={"root_cause": HOSTILE * 40, "proposed_fix": HOSTILE * 40},
        error=HOSTILE * 40,
        finished=HOSTILE,
    )


def _page(record: dict) -> str:
    return run.page_message(run.parse_page(json.dumps(record), EPISODE), LINK)


def _build(tmp_path, record: str | None) -> tuple[int, str]:
    """(`--page`'s exit code, what the message file holds) for one record's text."""
    (tmp_path / "runs").mkdir(exist_ok=True)
    if record is not None:
        (tmp_path / "runs" / f"{EPISODE}.json").write_text(record)
    config = tmp_path / "config.env"
    config.write_text(f"STATE_DIR={tmp_path}\nREPORT_BASE_URL={BASE}\n")
    message = tmp_path / "message"
    message.write_text("the plain message")
    rc = run.main(
        ["claude_triage_run.py", "--page", str(message), f"{EPISODE}:diagnosed"],
        str(config),
    )
    return rc, message.read_text()


def test_a_diagnosed_run_pages_its_cause_fix_and_report_link(tmp_path) -> None:
    rc, page = _build(tmp_path, json.dumps(_record()))
    assert rc == 0
    assert page.splitlines() == [
        "Triage diagnosed `K8sContainerCrashLooping` on `k3s`.",
        "Cause: `The node ran short of memory. The leases expired.`",
        "Suggested fix: `Move the test work to daniel-server.`",
        f"Report: {LINK}",
        "Finished at 2026-12-21 23:59 UTC.",
    ]


def test_a_run_with_no_diagnosis_says_so_and_links_the_report(tmp_path) -> None:
    record = _record(
        state="timeout",
        diagnosis=None,
        error="the session ran past the run's wall clock and was stopped",
    )
    _, page = _build(tmp_path, json.dumps(record))
    assert "ended without a diagnosis (timeout)" in page
    assert "Why: `the session ran past" in page
    assert f"Report: {LINK}" in page
    assert "Cause" not in page


def test_session_text_stays_inside_code_spans() -> None:
    # fact: hosts/components/claude-code/CLAUDE.md#Autonomous-role contract (`claude-triage@`, a session started by a monitor episode)
    page = _page(_hostile_record())
    assert len(page) < 1600
    assert page.encode()
    assert not any(c in page for c in "\u202e\x07")
    # The header, why, cause, fix and link; the finish time is not in the runner's shape.
    assert len(page.splitlines()) == 5
    outside = re.sub(r"`[^`\n]*`", "", page)
    assert outside.count("`") == 0
    assert re.findall(r"https?://\S+|@\w+|\]\(|discord\.gg|\{\{", outside) == [LINK]


def test_a_low_confidence_finding_is_not_called_a_diagnosis() -> None:
    page = _page(_record(state="inconclusive"))
    assert "ended without a diagnosis (inconclusive)" in page
    assert "Possible cause: `The node ran short of memory." in page


def test_a_storm_episode_pages_the_alerts_it_covers() -> None:
    down = [{"monitor": "ScrapeTargetDown"}, {"monitor": "IngressProbeFailed"}]
    page = _page(_record(episode={"storm": True, "down": down}))
    assert "2 alerts at once `ScrapeTargetDown, IngressProbeFailed`." in page


def test_a_long_field_is_cut_after_a_sentence() -> None:
    cause = "1. " + "word " * 40 + "ends here. " + "more " * 40
    record = _record(diagnosis={"root_cause": cause, "proposed_fix": ""})
    assert "ends here. …`" in _page(record)


@pytest.mark.parametrize(
    "record",
    [
        None,
        "{not json",
        "[1]",
        '{"state": "merged"}',
        "[" * 100_000,
        " " * (run.PAGE_RECORD_MAX + 1),
    ],
    ids=["missing", "malformed", "not-an-object", "bad-state", "nested", "huge"],
)
def test_an_unreadable_record_leaves_the_plain_message(tmp_path, record) -> None:
    assert _build(tmp_path, record) == (1, "the plain message")


class _Webhook(BaseHTTPRequestHandler):
    posts: ClassVar[list[bytes]] = []

    def do_POST(self) -> None:
        self.posts.append(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(204)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


def _run_unit(tmp_path, config: str, webhook: str) -> None:
    """Run the unit's commands as systemd would, with the builder in this process."""
    runtime = tmp_path / "claude-triage-report-alert" / f"{EPISODE}:diagnosed"
    runtime.mkdir(parents=True)
    (tmp_path / "discord_webhook").write_text(webhook + "\n")
    # leakguard stubs curl; a test's own link to the real one is its choice to run it.
    (tmp_path / "curl").symlink_to("/usr/bin/curl")
    unit = render_component_text("claude-code", UNIT, {"domain": "example.test"})
    for line in re.sub(r"\\\n\s*", " ", unit).splitlines():
        key, _, command = line.partition("=")
        if key not in ("ExecStartPre", "ExecStart"):
            continue
        for spec, value in {
            "%t": str(tmp_path),
            "%i": f"{EPISODE}:diagnosed",
            "%d": str(tmp_path),
            "%%": "%",
            "$$": "$",
        }.items():
            command = command.replace(spec, value)
        argv = shlex.split(command.removeprefix("-"))
        script = "/opt/claude-triage/claude_triage_run.py"
        if script in argv:
            assert command.startswith("-"), "a failed build must not stop the post"
            run.main(["claude_triage_run.py", *argv[argv.index(script) + 1 :]], config)
        elif "python" not in argv:
            if argv[0] == "/usr/bin/curl":
                argv[0] = str(tmp_path / "curl")
            subprocess.run(argv, check=True, timeout=30)


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (_record(), f"Report: {LINK}"),
        (_hostile_record(), _page(_hostile_record())),
        (None, "an unattended triage run on"),
    ],
    ids=["record", "hostile-record", "no-record"],
)
def test_the_unit_posts_the_built_page_or_the_plain_one(
    tmp_path, record, expected
) -> None:
    (tmp_path / "runs").mkdir()
    if record:
        (tmp_path / "runs" / f"{EPISODE}.json").write_text(json.dumps(record))
    config = tmp_path / "config.env"
    config.write_text(f"STATE_DIR={tmp_path}\nREPORT_BASE_URL={BASE}\n")
    _Webhook.posts.clear()
    server = HTTPServer(("127.0.0.1", 0), _Webhook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        _run_unit(tmp_path, str(config), f"http://127.0.0.1:{server.server_port}/")
    finally:
        server.shutdown()
        server.server_close()
    (posted,) = _Webhook.posts
    body = json.loads(posted)
    assert body["allowed_mentions"] == {"parse": []}
    assert expected in body["content"]
