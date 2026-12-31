"""The deploy page's own script, run under node against a stubbed DOM.

The page's script runs whole, with every top-level poll and listener landing on a stub, so the
helpers under test are the ones the page loads. Skipped where node is absent.
"""

import json
import re
import shutil
import subprocess
from dataclasses import asdict
from pathlib import Path

import pytest

from deploy_ui_lib import deploy_ui_changes as changes
from deploy_tools.land_lib import land_status

PAGE = Path(__file__).resolve().parents[1] / "files" / "deploy_ui.html"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

# Every element is one inert object and fetch never resolves, so no poll renders anything.
_HARNESS = """
const vm = require("vm");
const el = new Proxy({}, {get: (t, k) => k in t ? t[k] : () => {}, set: (t, k, v) => (t[k] = v, true)});
globalThis.document = {getElementById: () => el, addEventListener: () => {}};
globalThis.window = {addEventListener: () => {}};
globalThis.reloads = 0;
globalThis.location = {hash: "", pathname: "/", reload: () => reloads++};
const marks = new Map();
globalThis.sessionStorage = {getItem: k => marks.get(k) ?? null, setItem: (k, v) => marks.set(k, v), removeItem: k => marks.delete(k)};
globalThis.history = {replaceState: () => {}};
globalThis.localStorage = {getItem: () => null, setItem: () => {}};
globalThis.fetch = () => new Promise(() => {});
globalThis.timers = {};
globalThis.setInterval = (f, ms) => { timers[ms] = f; };
vm.runInThisContext(process.argv[1]);
Promise.resolve(vm.runInThisContext(process.argv[2])).then(v => process.stdout.write(JSON.stringify(v)));
"""


def page_eval(expr: str):
    """The JSON value of `expr`, awaited, evaluated after the page's script has run."""
    found = re.search(r"<script>(.*)</script>", PAGE.read_text(), re.S)
    assert found, f"{PAGE.name} has no <script> block"
    out = subprocess.run(
        ["node", "-e", _HARNESS, found.group(1), expr],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(out.stdout)


def _row(
    pr: str,
    queue: str,
    position: int | None = None,
    alive: bool | None = True,
) -> dict:
    return {
        "pr": pr,
        "host": "daniel-server",
        "state": "queued",
        "label": land_status.label("queued"),
        "in_state_s": 65,
        "history": [{"state": "armed", "label": "Armed", "since": 0}],
        "progress": {"done": 2, "total": 3, "what": "checks finished"},
        "reason": "",
        "alive": alive,
        "queue": queue,
        "position": position,
        "bulk": False,
        "title": "",
    }


def _inflight(landings: list[dict], **turn) -> dict:
    return {
        "runs": [],
        "landings": landings,
        "landings_unavailable": "",
        "turn": {
            "turn_held": True,
            "slots": {"used": 2, "of": 6},
            "batch": None,
        }
        | turn,
        "ended_prs": [],
        "stages": [asdict(lane) for lane in land_status.stages()],
    }


def test_queue_renders_the_daemons_order_with_each_landings_place_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    inflight = _inflight(
        [
            _row("1", "turn"),
            _row("2", "waiting", 1),
            _row("3", "stepped-out"),
            _row("4", "", alive=False),
            _row("5", "", alive=None),
        ],
    )
    html = page_eval(f"queue({json.dumps(inflight)})")
    table = html[html.index("<table>") :]
    assert re.findall(r"/pull/(\d+)", table) == ["1", "2", "3", "4", "5"]
    for text in (
        "holds the turn",
        "waiting #1",
        "stepped out",
        "died",
        "liveness unknown",
        "Queued",
    ):
        assert text in table
    assert "2/3 checks finished" in table and "2/6 in use" in html


def test_text_from_outside_reaches_no_panel_as_markup_is_flagged():
    """A player types into a game's console, and the page can start games and cancel landings."""
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    tag = "<img src=x onerror=1>"
    row = _row("3", "stepped-out") | {"title": tag, "reason": tag}
    change = {"changes": [CHANGE | {"title": tag}], "stages": STAGES}
    console = {"game": "valheim", "lines": [{"ts": 0, "line": tag}]}
    for view, shown in (
        ("queue", _inflight([row])),
        ("attention", change),
        ("changes", change),
        ("consoleView", console),
    ):
        html = page_eval(f"{view}({json.dumps(shown)})")
        assert "<img" not in html and "&lt;img" in html, view


def test_a_failed_status_read_shows_its_reason_and_no_lock_gauges_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    failed = _inflight([]) | {
        "landings_unavailable": "land.sh --status: land.sh exited 1",
        "turn": None,
        "stages": [],
    }
    html = page_eval(f"queue({json.dumps(failed)})")
    assert "unavailable: land.sh --status: land.sh exited 1" in html
    assert "in use" not in html and "no landings in flight" not in html


def test_a_lagging_checkout_is_a_note_not_a_failure_or_an_empty_queue_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    note = (
        "land.sh --status: the checkout has not yet synced the code this daemon calls"
    )
    lagging = _inflight([]) | {"landings_lagging": note, "turn": None, "stages": []}
    html, strip = page_eval(
        f"[queue({json.dumps(lagging)}), statusLine({json.dumps(lagging)}, null, 4)]"
    )
    assert f'<p class="mute">{note}</p>' in html
    assert "unavailable" not in html and "no landings in flight" not in html
    assert '<a href="#inflight" class="warn-text">queue not read</a>' in strip
    assert "in flight" not in strip
    table = {"changes": [], "stages": [], "batches_lagging": "daniel-server: lags"}
    html = page_eval(f"changes({json.dumps(table)})")
    assert '<p class="mute">batches: daniel-server: lags</p>' in html
    assert "unavailable" not in html


STAGES = [str(s) for s in changes.Stage]


CHANGE = {
    "key": "pr:7",
    "pr": "7",
    "title": "",
    "stage": "ended",
    "in_state_s": 60,
    "batch": None,
    "label": "deploy-failed",
    "tone": "bad",
    "needs_action": True,
    "waits_on": "the operator",
}


def test_only_the_changes_that_need_an_action_are_listed_for_attention_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    row = {"title": "", "in_state_s": 59694, "tone": "", "needs_action": False}
    failed = row | {
        "pr": "7",
        "label": "deploy-failed",
        "tone": "bad",
        "needs_action": True,
        "waits_on": "master CI to clear",
    }
    rows = [row | {"pr": "5", "label": "settled", "waits_on": "nothing"}, failed]
    html = page_eval(f"attention({json.dumps({'changes': rows})})")
    assert re.findall(r"/pull/(\d+)", html) == ["7"]
    assert '<span class="chip tone-bad">deploy-failed</span>' in html
    assert "16h 34m" in html and "master CI to clear" in html
    calm = page_eval(f"attention({json.dumps({'changes': rows[:1]})})")
    assert "nothing needs you" in calm


@pytest.mark.parametrize(
    ("field", "source"),
    [
        ("prs_unavailable", "prs"),
        ("landings_unavailable", "landings"),
        ("landings_lagging", "landings"),
        ("batches_unavailable", "batches"),
        ("batches_lagging", "batches"),
    ],
)
def test_an_unread_source_is_named_and_never_reads_as_all_clear_is_flagged(
    field, source
):
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    # fact: hosts/components/deploy-ui/CLAUDE.md#Rules for editing the daemon and the page
    bodies = [
        {"changes": rows, "stages": STAGES, field: "timed out"}
        for rows in ([], [CHANGE])
    ]
    (calm, calm_strip), (flagged, flagged_strip) = page_eval(
        f"{json.dumps(bodies)}.map(b => (changes(b),"
        " [document.getElementById('attention').innerHTML,"
        f" statusLine({json.dumps(_inflight([]))}, b, 4)]))"
    )
    note = (
        '<p class="warn-text">what needs attention may be incomplete:'
        f" {source} not read</p>"
    )
    assert calm == note
    assert "attention not read" in calm_strip and "none need" not in calm_strip
    # Folding the block hides its table alone, so the note sits after the table.
    assert "/pull/7" in flagged and flagged.endswith(f"</table>{note}")
    assert "<b>1</b> needs attention" in flagged_strip


def test_the_status_strip_states_the_page_and_says_when_its_read_is_stale_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    body = _inflight([_row("1", "turn"), _row("2", "waiting", 1)]) | {
        "gates": {
            "hold": {"active": True, "age_s": 7510, "promoted_before": None},
            "master_ci": {"state": "red", "tone": "bad", "sha": "abc", "url": ""},
        }
    }
    need = {"changes": [{"needs_action": True}, {"needs_action": False}]}
    fresh, stale, unread = page_eval(
        f"[statusLine({json.dumps(body)}, {json.dumps(need)}, 4),"
        f" statusLine({json.dumps(body)}, null, 75), statusLine(null, null, null)]"
    )
    assert '<a href="#inflight"><b>2</b> landings in flight</a>' in fresh
    assert "<b>1</b> needs attention" in fresh and "deploy held 2h 05m" in fresh
    assert 'tone-bad">red</span>' in fresh and "updated 4s ago" in fresh
    assert "attention not read" in stale and "stale, read 75s ago" in stale
    assert "reading the queue" in unread


def test_the_hold_and_master_ci_show_as_gauges_and_a_failed_read_says_so_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    held = {
        "hold": {"active": True, "age_s": 7500},
        "hold_unavailable": "",
        "master_ci": {
            "state": "red",
            "tone": "bad",
            "sha": "8bc8c855",
            "url": "https://gh/run/1",
        },
        "master_ci_unavailable": "",
    }
    html = page_eval(f"gateGauges({json.dumps(held)})")
    assert '<span class="unavail">held 2h 05m</span>' in html
    assert '<span class="chip tone-bad">red</span> <a href="https://gh/run/1"' in html
    unread = {"hold": None, "hold_unavailable": "curl: (7)"} | {
        "master_ci": {"state": "green", "tone": "ok", "sha": "8bc8c855", "url": ""},
        "master_ci_unavailable": "",
    }
    html = page_eval(f"gateGauges({json.dumps(unread)})")
    assert 'title="curl: (7)">not read</span>' in html
    assert '<span class="chip tone-ok">green</span>' in html


def test_a_cancel_asks_first_and_posts_only_on_a_yes_is_flagged():
    # fact: hosts/components/deploy-ui/CLAUDE.md#The page cancels, runs game actions and dismisses a row; the hold is cleared with `gh`, never from the page
    posted = (
        "(() => {{ const sent = []; globalThis.post = (path, body) => sent.push([path, body]);"
        " globalThis.confirm = text => (sent.push(text), {answer});"
        " cancelRun(4321, '1543'); return sent; }})()"
    )
    asked = "cancel the landing of #1543?"
    assert page_eval(posted.format(answer="false")) == [asked]
    assert page_eval(posted.format(answer="true")) == [
        asked,
        ["/api/cancel", {"pid": 4321}],
    ]


def test_a_write_answer_reads_as_words_not_a_status_and_json_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#The page cancels, runs game actions and dismisses a row; the hold is cleared with `gh`, never from the page
    answers = "[said(200, 'sent SIGTERM to 7'), said(409, 'busy')]"
    assert page_eval(answers) == ["sent SIGTERM to 7", "refused (409): busy"]


def _run(kind: str, pr: str, pid: int) -> dict:
    return {
        "kind": kind,
        "pr": pr,
        "tag": "checkout-sync",
        "pid": pid,
        "elapsed_s": 5,
        "locks": [],
        "waiting_on": [],
        "args": "land.py",
        "log": f"/logs/land{pr}.log" if pr else "",
        "title": "",
    }


def test_a_queue_row_carries_its_landings_log_and_cancel_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#In flight
    inflight = _inflight([_row("1", "turn"), _row("2", "waiting", 1)])
    inflight["runs"] = [_run("land", "1", 4321)]
    table = page_eval(f"queue({json.dumps(inflight)})").split("<table>")[1]
    first, second = table.split("</tr>")[1:3]
    assert "openLog('land1.log')" in first and "cancelRun(4321,'1')" in first
    assert "cancelRun" not in second and "openLog" not in second
