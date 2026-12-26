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
from lxml import html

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


def test_elapsed_reads_in_its_two_largest_units_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    assert page_eval("[dur(5), dur(3243), dur(7510), dur(424430)]") == [
        "0m 05s",
        "54m 03s",
        "2h 05m",
        "4d 21h",
    ]


def test_process_names_the_script_not_its_interpreter_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#In flight
    assert page_eval(
        "[procName('/w/.venv/bin/python scripts/deploy_tools/land.py --pr 1 --since a'),"
        " procName('uv run python scripts/deploy_tools/land.py --pr 1'),"
        " procName('/usr/bin/flock -w 5 /var/lock/server-git-tree.lock')]"
    ) == ["land.py", "land.py", "flock"]


def _row(
    pr: str,
    queue: str,
    position: int | None = None,
    alive: bool | None = True,
    state: str = "queued",
    reason: str = "",
    bulk: bool = False,
) -> dict:
    return {
        "pr": pr,
        "host": "daniel-server",
        "state": state,
        "label": land_status.label(state),
        "in_state_s": 65,
        "history": [{"state": "armed", "label": "Armed", "since": 0}],
        "progress": {"done": 2, "total": 3, "what": "checks finished"},
        "reason": reason,
        "alive": alive,
        "queue": queue,
        "position": position,
        "bulk": bulk,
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
            "next": {"held": False, "pr": ""},
            "batch": None,
            "jobs": None,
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


def test_a_stepped_out_landing_shows_what_it_waits_for_in_its_row_and_card_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    reason = "to wait up to 60s for GitHub's core quota to reset"
    row = _row("3", "stepped-out", state="yielded", reason=reason)
    html = page_eval(f"queue({json.dumps(_inflight([row]))})")
    shown = reason.replace("'", "&#39;")
    table = html[html.index("<table>") :]
    assert shown in table and shown in html[: html.index("<table>")]


def test_a_bulk_landing_is_marked_in_its_row_and_card_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    rows = [_row("2", "waiting", 1), _row("3", "waiting", 2, bulk=True)]
    html = page_eval(f"queue({json.dumps(_inflight(rows))})")
    table = html[html.index("<table>") :]
    assert "waiting #2 · bulk lane" in table
    assert "waiting #2 · bulk lane" in html[: html.index("<table>")]
    assert html.count("bulk lane") == 2


def test_a_failed_status_read_shows_its_reason_and_no_lock_gauges_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    failed = _inflight([]) | {
        "landings_unavailable": "land.sh --status: land.sh exited 1",
        "turn": None,
        "stages": [],
    }
    html = page_eval(f"queue({json.dumps(failed)})")
    assert "unavailable: land.sh --status: land.sh exited 1" in html
    assert "in use" not in html and "no landings in flight" in html


def test_a_lagging_checkout_is_a_note_not_a_failure_or_an_empty_queue_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    note = (
        "land.sh --status: the checkout has not yet synced the code this daemon calls"
    )
    lagging = _inflight([]) | {"landings_lagging": note, "turn": None, "stages": []}
    html = page_eval(f"queue({json.dumps(lagging)})")
    assert f'<p class="mute">{note}</p>' in html
    assert "unavailable" not in html and "no landings in flight" not in html
    table = {"changes": [], "stages": [], "batches_lagging": "daniel-server: lags"}
    html = page_eval(f"changes({json.dumps(table)})")
    assert '<p class="mute">batches: daniel-server: lags</p>' in html
    assert "unavailable" not in html


def _jobs_gauge(jobs: dict | None) -> str:
    html = page_eval(f"pipeline({json.dumps(_inflight([], jobs=jobs))})")
    return html[html.index('title="CI jobs') : html.index('<div class="pipe">')]


def test_the_pipeline_gauges_the_ci_jobs_in_flight_against_the_cap_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    jobs = {"running": 13, "of": 20, "read_at": 0, "stale": False}
    gauge = _jobs_gauge(jobs)
    assert gauge.startswith(
        'title="CI jobs queued or running, against the cap of 20"><span class="mute">CI</span>'
    )
    assert "13/20 jobs" in gauge and 'max="20" value="13"' in gauge
    assert "stale" not in gauge and "<b>13/20" in gauge


def test_a_gauge_at_its_cap_warns_and_one_past_it_reads_as_a_failure_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    at, past = (
        {"running": n, "of": 20, "read_at": 0, "stale": False} for n in (20, 39)
    )
    assert '<b class="warn-text">20/20 jobs</b>' in _jobs_gauge(at)
    assert '<b class="unavail">39/20 jobs</b>' in _jobs_gauge(past)


def test_a_stale_or_missing_ci_jobs_count_says_so_on_its_gauge_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    stale = {"running": 13, "of": 20, "read_at": 0, "stale": True}
    past_cap = _jobs_gauge(stale | {"running": 45})
    assert re.search(
        r'<b class="mute">45/20 jobs</b><span class="mute">read \d+h ago', past_cap
    )
    assert "<meter" not in past_cap and "unavail" not in past_cap
    assert "not counted" in _jobs_gauge(None)


def _lanes(html: str) -> dict[str, list[str]]:
    """Each lane's name and the PR numbers its cards link, in order."""
    found = re.findall(
        r'<div class="lane"><h3>([^<]*)</h3>(.*?)(?=<div class="lane">|$)', html
    )
    return {name: re.findall(r"/pull/(\d+)", body) for name, body in found}


def test_the_pipeline_shows_each_landing_in_its_stage_with_the_pair_overlapping_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    inflight = _inflight(
        [
            _row("1", "turn", state="testing"),
            _row("7", "waiting", 1),
            _row("2", "waiting", 2, state="ahead"),
            _row("3", "waiting", 3),
            _row("4", "", state="a-newer-state"),
        ],
        next={"held": True, "pr": "2"},
        batch={"pr": "1", "prs": ["1", "7"]},
    )
    html = page_eval(f"pipeline({json.dumps(inflight)})")
    lanes = _lanes(html)
    assert lanes == {
        "before the turn": ["2", "1", "3"],
        "in the turn": ["1", "7", "1", "7"],
        "after the merge": [],
        "other": ["4"],
    }
    assert 'class="card ahead"' in html and "run in flight behind" in html
    assert (
        '<span class="mute">next grant</span><b><a href="https://github.com/DanielH2018/server/pull/2"'
        in html
    )
    assert "a-newer-state" in html


STAGES = [str(s) for s in changes.Stage]


def _change(pr: str, stage: str, in_state_s: int | None, title: str = "", batch=None):
    return {
        "pr": pr,
        "title": title,
        "stage": stage,
        "in_state_s": in_state_s,
        "batch": batch,
    }


ROWS = [
    _change(
        "12", "landing", 40, "Pin the exporter", {"id": "10501", "host": "daniel-box"}
    ),
    _change("7", "review", None, "", {"id": "10773", "host": "daniel-server"}),
    _change("30", "ended", 900, "Fix the deploy page"),
    _change("", "implementation", 5, "", {"id": "10999", "host": "daniel-box"}),
]


def _view(selection: dict) -> list[str]:
    """The keys of the rows `viewChanges` shows for a saved selection, in order."""
    shown = page_eval(
        f"viewChanges({json.dumps(ROWS)}, {json.dumps(STAGES)},"
        f" readChg({json.dumps(json.dumps(selection))}))"
    )
    return [r["pr"] or r["batch"]["id"] for r in shown]


def test_a_stage_filter_keeps_only_that_stages_rows_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Filtering and sorting the Changes table
    assert _view({"stages": ["review"]}) == ["7"]
    assert _view({}) == ["12", "7", "30", "10999"]


def test_a_host_filter_keeps_that_hosts_batches_or_the_rows_with_none_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Filtering and sorting the Changes table
    assert _view({"hosts": ["daniel-box"]}) == ["12", "10999"]
    assert _view({"hosts": [""]}) == ["30"]


def test_a_text_filter_matches_pr_number_title_and_batch_id_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Filtering and sorting the Changes table
    assert _view({"text": "30"}) == ["30"]
    assert _view({"text": "EXPORTER"}) == ["12"]
    assert _view({"text": "10773"}) == ["7"]


def test_the_in_state_sort_puts_a_row_with_no_time_last_both_ways_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Filtering and sorting the Changes table
    assert _view({"sort": "in_state"}) == ["10999", "12", "30", "7"]
    assert _view({"sort": "in_state", "desc": True}) == ["30", "12", "10999", "7"]


def test_the_stage_sort_follows_the_pipeline_not_the_alphabet_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Filtering and sorting the Changes table
    assert _view({"sort": "stage"}) == ["10999", "7", "12", "30"]


def test_a_saved_stage_the_server_no_longer_sends_is_ignored_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#Filtering and sorting the Changes table
    assert _view({"stages": ["queued-for-review"]}) == ["12", "7", "30", "10999"]
    assert _view({"stages": ["queued-for-review", "ended"]}) == ["30"]
    assert _view({"sort": "toString", "stages": "ended"}) == ["12", "7", "30", "10999"]


def test_the_table_says_how_many_rows_it_shows_and_offers_one_clear_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Filtering and sorting the Changes table
    body = {"changes": ROWS, "stages": STAGES}
    plain = page_eval(f"changes({json.dumps(body)})")
    assert "4 of 4 shown" in plain and "clearChg()" not in plain
    narrowed = page_eval(
        f"(setChg({{stages: ['review']}}), changes({json.dumps(body)}))"
    )
    assert "1 of 4 shown" in narrowed and "clearChg()" in narrowed
    cleared = page_eval(
        f"(setChg({{stages: ['review']}}), clearChg(), changes({json.dumps(body)}))"
    )
    assert "4 of 4 shown" in cleared and "clearChg()" not in cleared


def test_a_narrow_screen_gets_the_title_on_its_own_line_and_each_cell_named_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    page = PAGE.read_text()
    assert '<meta name="viewport" content="width=device-width,initial-scale=1">' in page
    assert "@media (max-width:700px)," in page and "td.w,td.at{flex-basis:100%" in page
    html = page_eval(f"queue({json.dumps(_inflight([_row('1', 'turn')]))})")
    assert '<td class="w"><a href=' in html
    assert '<td class="t" data-l="in state">1m 05s</td>' in html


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
    failed = _change("7", "ended", 60) | {
        "key": "pr:7",
        "label": "deploy-failed",
        "tone": "bad",
        "needs_action": True,
        "waits_on": "the operator",
    }
    bodies = [
        {"changes": rows, "stages": STAGES, field: "timed out"}
        for rows in ([], [failed])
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


def test_a_batch_with_no_pr_that_needs_an_action_is_named_by_its_batch_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#Needs attention
    throttled = {
        "pr": "",
        "title": "",
        "label": "throttled",
        "tone": "",
        "in_state_s": 60,
        "needs_action": True,
        "waits_on": "throttled: 4.78 GiB over its MemoryHigh of 4.00 GiB",
        "batch": {"id": "12378", "host": "daniel-server", "state": "running"},
    }
    html = page_eval(f"attention({json.dumps({'changes': [throttled]})})")
    assert "batch 12378" in html and "/pull/" not in html


def test_a_finished_change_shows_only_when_asked_for_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#Filtering and sorting the Changes table
    rows = [_change("5", "ended", 60) | {"finished": True}, _change("6", "ended", 9)]

    def shown(selection: dict) -> list[str]:
        view = f"viewChanges({json.dumps(rows)}, {json.dumps(STAGES)},"
        saved = f" readChg({json.dumps(json.dumps(selection))}))"
        return [r["pr"] for r in page_eval(view + saved)]

    assert shown({}) == ["6"]
    assert shown({"finished": True}) == shown({"stages": ["ended"]}) == ["5", "6"]


def test_the_pipeline_draws_a_lane_for_each_live_stage_and_names_none_itself_is_clean():
    # fact: docs/deploy/landing/deploy-page.md#Landing queue
    inflight = _inflight([_row("1", "waiting", 1)])
    inflight["stages"] = [
        stage | {"live": stage["name"] != "after the merge"}
        for stage in inflight["stages"]
    ]
    html = page_eval(f"pipeline({json.dumps(inflight)})")
    assert list(_lanes(html)) == ["before the turn", "in the turn", "ended"]
    assert '<div class="st busy">Queued</div>' in html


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


def test_a_write_whose_request_fails_shows_the_error_in_red_and_is_not_retried_is_flagged():
    # fact: hosts/components/deploy-ui/CLAUDE.md#The page cancels, runs game actions and dismisses a row; the hold is cleared with `gh`, never from the page
    text, shown_as, sent = page_eval(
        "(async () => { const sent = [];"
        " globalThis.fetch = async (path, init) => { sent.push([init?.method, path]);"
        " throw new TypeError('Failed to fetch'); };"
        " await post('/api/cancel', {pid: 4321}); const m = document.getElementById('msg');"
        " return [m.textContent, m.className, sent]; })()"
    )
    assert text == "no answer: TypeError: Failed to fetch"
    assert shown_as == "unavail"
    # `#msg` sets its own colour, which outranks `.unavail` alone.
    assert "#msg.unavail{color:var(--red)}" in PAGE.read_text()
    assert [path for method, path in sent if method == "POST"] == ["/api/cancel"]
    assert [None, "/api/changes"] in sent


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


def test_the_process_table_opens_only_for_a_row_the_queue_lacks_is_flagged():
    # fact: docs/deploy/landing/deploy-page.md#In flight
    inflight = _inflight([_row("1", "turn")]) | {"locks_watched": ["tree.lock"]}
    inflight["runs"] = [_run("land", "1", 4321)]
    folded = page_eval(f"inflight({json.dumps(inflight)})")
    assert '<details class="runs"  ontoggle' in folded and "1 in flight" in folded
    for other in (_run("lock", "", 9), _run("land", "8", 10)):
        opened = page_eval(f"inflight({json.dumps(inflight | {'runs': [other]})})")
        assert '<details class="runs" open' in opened


def test_the_locks_line_is_where_the_live_smoke_test_reads_it_is_clean():
    """CI never runs `test_ui_smoke.py`, whose `INFLIGHT_LINES` is this path as a selector."""
    empty = _inflight([]) | {"locks_watched": ["tree.lock"]}
    for body in (empty, empty | {"landings": [_row("1", "turn")]}):
        rendered = page_eval(f"inflight({json.dumps(body)})")
        panel = html.fromstring(f'<div id="inflight">{rendered}</div>')
        lines = panel.findall("./details[@class='runs']/p")
        assert lines and (lines[0].text or "").startswith("Locks:")
