"""The deploy page's frame: its panels, its status strip and each queue row's stage track."""

import json
import re
from dataclasses import asdict

from deploy_tools.land_lib import land_status
from test_deploy_ui_page_js import PAGE, _inflight, _row, page_eval, pytestmark  # noqa: F401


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
            "hold": {"active": True, "age_s": 7510, "unpromoted_s": 0},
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


def test_a_minimized_queue_row_and_pipeline_stay_minimized_until_expanded_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Landing queue
    rows = [_row("1", "turn"), _row("2", "waiting", 1)]
    body = json.dumps(_inflight(rows) | {"locks_watched": ["a.lock"]})
    opened, shut, pruned = page_eval(
        f"(lastInflight=null, [queue({body}),"
        f" (setFolds(['pr:2','pipeline','sec-prs'],true), queue({body})),"
        f" (setFolds(['pr:9'],true), inflight({body}), [...folded])])"
    )
    assert 'class="mini"' not in opened and 'class="pipe"' in opened
    assert "toggleFold('pr:1')" in opened and "minimize all" in opened
    assert shut.count('<tr class="mini">') == 1 and 'class="pipe"' not in shut
    assert "show the pipeline" in shut
    assert sorted(pruned) == ["pipeline", "pr:2", "sec-prs"]
