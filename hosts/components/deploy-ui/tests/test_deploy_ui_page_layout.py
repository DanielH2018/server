"""The deploy page's frame: its panels, its status strip and each queue row's stage track."""

import json
import re
from dataclasses import asdict

from deploy_tools.land_lib import land_status
from test_deploy_ui_page_js import (  # noqa: F401
    PAGE,
    STAGES,
    _change,
    _inflight,
    _row,
    page_eval,
    pytestmark,
)


def test_every_section_heading_sits_in_a_panel_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    body = PAGE.read_text().split("<body>")[1].split("<script>")[0]
    panels = re.findall(
        r'<section[^>]*class="panel[^"]*"[^>]*>(.*?)</section>', body, re.S
    )
    assert len(panels) >= 5
    assert body.count("<h2") == sum(panel.count("<h2") for panel in panels)


def test_the_status_strip_states_the_page_and_says_when_its_read_is_stale_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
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


def test_the_status_strip_says_a_lagging_queue_is_not_read_as_a_note_is_flagged():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    lagging = _inflight([]) | {"landings_lagging": "the checkout has not synced"}
    strip = page_eval(f"statusLine({json.dumps(lagging)}, null, 4)")
    assert '<a href="#inflight" class="warn-text">queue not read</a>' in strip
    assert "in flight" not in strip


def test_a_queue_row_shows_how_far_through_the_stages_its_landing_is_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    stages = [asdict(lane) for lane in land_status.stages()]
    last = stages[1]["states"][0]["state"]
    live, dead, unstaged = page_eval(
        f"[track({json.dumps(_row('1', 'turn', state=last))}, {json.dumps(stages)}),"
        f" track({json.dumps(_row('1', '', alive=False, state=last))}, {json.dumps(stages)}),"
        f" track({json.dumps(_row('1', '', state='no-such-state'))}, {json.dumps(stages)})]"
    )
    assert f"stage 2 of {len(stages)}" in live
    assert live.count('class="done"') == 1 and live.count('class="now"') == 1
    assert 'class="dead"' in dead and unstaged == ""


def test_a_landing_is_open_until_minimized_and_the_pipeline_until_hidden_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    rows = [_row("1", "turn"), _row("2", "waiting", 1)]
    body = json.dumps(
        _inflight(rows) | {"locks_watched": ["a.lock"], "ended_prs": ["8"]}
    )
    default, changed, reopened, pruned = page_eval(
        f"(lastInflight=null, [queue({body}),"
        f" (setFolds(['pr:2'],true), setFolds(['pipeline'],true), queue({body})),"
        f" (setFolds(['pr:1','pr:2'],false), queue({body})),"
        f" (setFolds(['pr:2','pr:8','pr:9'],true), inflight({body}), [...folded])])"
    )
    assert '<tr class="mini">' not in default and 'class="card turn"' in default
    assert "expand all" in default and "minimize all" in default
    assert changed.count('<tr class="mini">') == 1
    assert 'class="pipe"' not in changed and "show the pipeline" in changed
    assert '<tr class="mini">' not in reopened
    assert sorted(pruned) == ["pipeline", "pr:2", "pr:8", "sec-finished"]


def test_a_minimized_queue_row_keeps_its_place_and_time_in_state_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    body = json.dumps(_inflight([_row("2", "waiting", 1)]))
    row = page_eval(f"(setFolds(['pr:2'],true), queue({body}))").split(
        '<tr class="mini">'
    )[1]
    assert '<td class="t">waiting #1</td>' in row
    assert '<td class="t" data-l="in state">1m 05s</td>' in row


def test_a_stored_expanded_landing_from_the_minimized_default_is_dropped_is_flagged():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    stored = json.dumps(["open:pr:5", "pr:6", "sec-finished", "chg:pr:7"])
    kept = page_eval(f"[...readFolds({json.dumps(stored)})]")
    assert sorted(kept) == ["chg:pr:7", "pr:6", "sec-finished"]


def test_finished_landings_start_minimized_until_the_viewer_opens_them_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    stores = [None, json.dumps(["pr:6"]), json.dumps(["shown:sec-finished"])]
    read = page_eval(
        f"{json.dumps(stores)}.map(raw => readFolds(raw).has('sec-finished'))"
    )
    assert read == [True, True, False]
    opened, refolded = page_eval(
        "(globalThis.saved = [], localStorage.setItem = (k, v) => saved.push(JSON.parse(v)),"
        " setFolds(['sec-finished'], false), setFolds(['sec-finished'], true), saved)"
    )
    assert opened == ["shown:sec-finished"] and refolded == ["sec-finished"]


def test_the_finished_heading_counts_the_landings_its_rows_hold_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    rows = [
        {"name": f"l{n}.log", "pr": str(n), "mtime": 0, "verdict": None}
        for n in range(3)
    ]
    count = page_eval(
        f"(running = new Set(['l0.log']), landings({json.dumps({'landings': rows})}),"
        " document.getElementById('finCount').innerHTML)"
    )
    assert count == "2 ended"


def test_a_changes_row_names_its_branch_and_folds_to_its_pr_and_state_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Changes
    row = {
        "key": "pr:7",
        "pr": "7",
        "title": "Pin the exporter",
        "branch": "worktree-fanout-7",
        "stage": "review",
        "state": "review",
        "label": "review",
        "in_state_s": 40,
        "waits_on": "its review session",
        "batch": None,
    }
    body = json.dumps({"changes": [row], "stages": ["review"]})
    opened, shut = page_eval(
        f"[changes({body}), (setFolds(['chg:pr:7'],true), changes({body}))]"
    )
    assert "<code>worktree-fanout-7</code>" in opened and "minimize all" in opened
    assert '<tr class="mini">' not in opened and '<tr class="mini">' in shut
    named, plain = page_eval(
        "[waitsOn(\"the turn, held by PR #11129's serial landing\"), waitsOn('its review session')]"
    )
    assert (
        named.startswith('<span title="the turn, held by PR #11129')
        and ">#11129</a>" in named
    )
    assert plain == "its review session"


def test_a_time_past_its_states_usual_length_is_coloured_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    usual, late, very_late, unwatched = page_eval(
        "(usual={testing:300}, [aged('testing',300), aged('testing',301),"
        " aged('testing',601), aged('merging',9000)])"
    )
    assert usual == "5m 00s" and unwatched == "2h 30m"
    assert 'class="warn-text" title="usually under 5m 00s">5m 01s' in late
    assert 'class="unavail"' in very_late


def test_the_count_line_names_no_hidden_finished_row_while_a_filter_shows_them_is_flagged():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Filtering and sorting the Changes table
    rows = [
        _change("5", "ended", 60) | {"key": "pr:5", "finished": True},
        _change("6", "ended", 9) | {"key": "pr:6"},
        _change("7", "review", 9) | {"key": "pr:7"},
    ]
    body = json.dumps({"changes": rows, "stages": STAGES})
    plain, ended, both = page_eval(
        f"[changes({body}), (setChg({{stages: ['ended']}}), changes({body})),"
        f" (setChg({{finished: true}}), changes({body}))]"
    )
    assert "2 of 3 shown · 1 finished hidden" in plain and ">show</button>" in plain
    for line in (ended, both):
        assert "2 of 3 shown" in line and "finished" not in line.split("</p>")[0]


def test_a_section_heading_folds_from_a_button_that_reports_its_state_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    body = PAGE.read_text().split("<body>")[1].split("<script>")[0]
    folding = re.findall(r"<section id=\"sec-[^>]*><h2>(.*?)</h2>", body)
    assert len(folding) == 4 and "<h2 onclick" not in PAGE.read_text()
    assert all(
        h.startswith('<button class="head" aria-expanded="true" onclick="toggleFold(')
        for h in folding
    )
    row = {"pr": "7", "label": "ci-red", "needs_action": True}
    need = json.dumps({"changes": [row]})
    opened, folded = page_eval(
        f"[attention({need}), (setFolds(['attention'], true), attention({need}))]"
    )
    assert '<button class="head" aria-expanded="true"' in opened
    assert '<button class="head" aria-expanded="false"' in folded
    flips = page_eval(
        "(document.getElementById = () => ({setAttribute() {}, removeAttribute() {},"
        " querySelector: () => ({setAttribute: (k, v) => seen.push([k, v])})}),"
        " globalThis.seen = [], setFolds(['sec-queue'], true),"
        " setFolds(['sec-queue'], false), seen)"
    )
    assert flips == [["aria-expanded", "false"], ["aria-expanded", "true"]]


def test_a_batch_phase_reads_ci_as_capitals_and_a_verdict_keeps_its_form_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    phase, verdict, ci_verdict, waits = page_eval(
        "[stateWord({label: 'ci-fix', tone: ''}),"
        " stateWord({label: 'deploy-failed', tone: 'bad'}),"
        " stateWord({label: 'ci-red', tone: 'bad'}), waitsOn('its ci-fix session')]"
    )
    assert phase == "<b>CI-Fix</b>"
    assert verdict.endswith(">deploy-failed</span>")
    assert ci_verdict.endswith(">CI-red</span>")
    assert waits == "its CI-fix session"
    pr_verdict, pr_batch, finished = page_eval(
        "[stateWord({label: 'pr-ci-red', tone: 'bad'}),"
        " stateWord({label: 'no-pr', tone: ''}),"
        " landings({landings: [{name: 'l.log', pr: '7', mtime: 0,"
        " verdict: {verdict: 'pr-ci-red', tone: 'bad'}}]})]"
    )
    assert pr_verdict.endswith(">PR-CI-red</span>")
    assert pr_batch == "<b>no-PR</b>"
    assert '<span class="chip tone-bad">PR-CI-red</span>' in finished


def test_a_verdict_pill_keeps_its_hyphenated_text_on_one_line_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    chip = re.search(r"^\.chip\{([^}]*)\}", PAGE.read_text(), re.M)
    assert chip and "white-space:nowrap" in chip.group(1)


def test_every_text_control_is_a_pill_button_and_changes_rows_fold_both_ways_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    page = PAGE.read_text()
    assert 'class="link"' not in page and "button.link" not in page
    assert '<button class="plain" onclick="closeConsole()">close</button>' in page
    done = [
        {"name": f"l{n}.log", "pr": str(n), "mtime": 0, "verdict": None}
        for n in range(6)
    ]
    finished = page_eval(f"landings({json.dumps({'landings': done})})")
    assert (
        '<button class="plain" onclick="setFin({all:true})">show all 6</button>'
        in finished
    )
    rows = [
        _change("5", "ended", 60) | {"key": "pr:5", "finished": True},
        _change("7", "review", 9) | {"key": "pr:7"},
    ]
    body = json.dumps({"changes": rows, "stages": STAGES})
    plain, filtered, shut, reopened = page_eval(
        f"[changes({body}), (setChg({{text: '7'}}), changes({body})),"
        f" (setFolds(chgShown, true), changes({body})),"
        f" (setFolds(chgShown, false), changes({body}))]"
    )
    assert (
        '<button class="plain" onclick="setChg({finished:true})">show</button>' in plain
    )
    assert '<button class="plain" onclick="clearChg()">' in filtered
    group = plain.split('<div class="tabs end"><span class="mute">rows</span>')[1]
    group = group.split("</div>")[0]
    assert group == (
        '<button class="plain" onclick="setFolds(chgShown,false)">expand all</button>'
        '<button class="plain" onclick="setFolds(chgShown,true)">minimize all</button>'
    )
    assert plain.index("minimize all") < plain.index("<table>")
    assert '<tr class="mini">' in shut and '<tr class="mini">' not in reopened


def test_the_view_and_row_controls_are_pill_buttons_in_two_groups_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    body = json.dumps(_inflight([_row("1", "turn"), _row("2", "waiting", 1)]))
    html = page_eval(f"(lastInflight=null, queue({body}))")
    view = html.split('<div class="tabs"><span class="mute">view</span>')[1]
    view = view.split("</div>")[0]
    rows = html.split('<div class="tabs end"><span class="mute">rows</span>')[1]
    rows = rows.split("</div>")[0]
    assert view.count('<button class="plain"') == 2
    assert "hide the gauges" in view and "hide the pipeline" in view
    assert rows.count('<button class="plain"') == 2
    assert "expand all" in rows and "minimize all" in rows
    assert html.index("minimize all") < html.index("<table>")
    assert 'class="link"' not in html
