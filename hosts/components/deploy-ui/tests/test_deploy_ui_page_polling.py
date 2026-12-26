"""How often the deploy page asks, and what it does once the person is signed out.

Runs the page's own script under node, through `test_deploy_ui_page_js.page_eval`.
"""

import json
import shutil

import pytest

from test_deploy_ui_page_js import _inflight, _row, _run, page_eval

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not installed"
)

# What `fetch` gives a signed-in request, a signed-out one, and one in an outage.
_ANSWERS = """
const http = (status, text) => async () => ({type: 'basic', status, ok: status === 200,
  text: async () => text, json: async () => JSON.parse(text)});
const ANSWER = {
  ok: http(200, '{"unavailable": "x"}'), 401: http(401, ''), 502: http(502, 'Bad Gateway'),
  redirect: async () => ({type: 'opaqueredirect', status: 0, ok: false, text: async () => ''}),
  down: async () => { throw new TypeError('Failed to fetch'); },
};
const settle = () => new Promise(done => setImmediate(done));
"""


def _run_page(body: str):
    """What the async function body `body` returns, with `ANSWER` and `settle` in scope."""
    return page_eval("(async () => {" + _ANSWERS + body + "})()")


def _asked(body: dict | None) -> dict[str, int]:
    """The queue and log requests one minute of timer ticks makes, with a log open."""
    return _run_page(
        "const asked = {inflight: 0, log: 0}; let clock = Date.now(); Date.now = () => clock;"
        f" const body = {json.dumps(body)}; if (body) inflight(body);"
        " view.name = 'land1.log'; refresh();"
        " globalThis.fetch = path => {"
        " if (path === '/api/inflight') asked.inflight++;"
        " if (path.startsWith('/api/log')) asked.log++;"
        " return new Promise(() => {}); };"
        " for (let s = 2; s <= 60; s += 2) { clock += 2000; timers[2000]();"
        " if (s % 10 === 0) timers[10000](); }"
        " return asked;"
    )


def _queue(landings: list[dict], **fields) -> dict:
    return _inflight(landings) | {"locks_watched": ["tree.lock"]} | fields


def test_an_idle_page_asks_once_a_minute_and_a_busy_one_every_tick_is_clean():
    # fact: hosts/components/deploy-ui/CLAUDE.md#Usage count
    idle = {"inflight": 1, "log": 0}
    busy = {"inflight": 6, "log": 30}
    assert _asked(_queue([])) == idle
    assert _asked(_queue([_row("1", "waiting", 1, alive=False)])) == idle
    assert _asked(_queue([], runs=[_run("lock", "", 9)])) == idle
    assert _asked(_queue([_row("1", "waiting", 1)])) == busy
    assert _asked(_queue([_row("1", "turn", alive=None)])) == busy
    assert _asked(_queue([], runs=[_run("land", "1", 9)])) == busy


def test_an_unread_queue_is_not_taken_for_an_idle_one_is_flagged():
    unread = [None] + [
        _queue([], **{field: "timed out"})
        for field in ("landings_unavailable", "landings_lagging")
    ]
    assert [_asked(body)["inflight"] for body in unread] == [6, 6, 6]


@pytest.mark.parametrize(
    ("answer", "asked"), [("down", 6), ("502", 6), ("ok", 6), ("redirect", 1)]
)
def test_an_idle_page_that_loses_its_queue_read_asks_every_tick_is_flagged(
    answer, asked
):
    """`ok` answers `unavailable`, the daemon's own word for a read that failed."""
    count = _run_page(
        "let asked = 0, clock = Date.now(); Date.now = () => clock;"
        f" inflight({json.dumps(_queue([]))});"
        " globalThis.fetch = path => { if (path === '/api/inflight') asked++;"
        f" return ANSWER[{json.dumps(answer)}](); }};"
        " refresh(); await settle(); asked = 0;"
        " for (let i = 0; i < 6; i++) { clock += 10000; timers[10000](); await settle(); }"
        " return asked;"
    )
    assert count == asked


def test_a_queue_read_that_returns_idle_again_slows_the_page_is_clean():
    slow = _run_page(
        f"const body = {json.dumps(_queue([]))}; inflight(body);"
        " globalThis.fetch = ANSWER.down; refresh(); await settle(); const lost = idle(body);"
        " globalThis.fetch = http(200, JSON.stringify(body)); refresh(); await settle();"
        " return [lost, idle(body)];"
    )
    assert slow == [False, True]


def test_an_idle_strip_reads_stale_only_after_three_missed_minutes_is_clean():
    strips = page_eval(
        f"[70, 179, 180].map(age => statusLine({json.dumps(_queue([]))}, null, age))"
    )
    assert ["stale, read" in strip for strip in strips] == [False, False, True]


def test_the_log_is_read_again_once_the_queue_read_returns_is_clean():
    """A landing's last lines and verdict can land after its final 2-second poll."""
    asked = _run_page(
        "const asked = []; view.name = 'land1.log';"
        " globalThis.fetch = path => { asked.push(path.split('?')[0]); return ANSWER.ok(); };"
        " refresh(); await settle(); return asked;"
    )
    assert asked.index("/api/inflight") < asked.index("/api/log")


def _reloads(*answers: str) -> list[int]:
    """The page's reload count after a refresh under each answer in turn."""
    return _run_page(
        f"const counts = []; for (const answer of {json.dumps(answers)}) {{"
        " globalThis.fetch = ANSWER[answer]; refresh(); await settle();"
        " counts.push(reloads); } return counts;"
    )


@pytest.mark.parametrize("signed_out", ["redirect", "401"])
def test_a_signed_out_page_goes_to_sign_in_once_is_clean(signed_out):
    # fact: hosts/components/deploy-ui/CLAUDE.md#Usage count
    assert _reloads("ok", signed_out, signed_out) == [0, 1, 1]
    assert _reloads(signed_out, "ok", signed_out) == [1, 1, 2]


def test_a_page_still_signed_out_after_its_reload_does_not_reload_again_is_flagged():
    count = _run_page(
        "sessionStorage.setItem(SIGN_IN_KEY, '1'); globalThis.fetch = ANSWER.redirect;"
        " refresh(); await settle(); return reloads;"
    )
    assert count == 0


@pytest.mark.parametrize("outage", ["down", "502"])
def test_an_outage_never_goes_to_sign_in_is_flagged(outage):
    assert _reloads("ok", outage, outage) == [0, 0, 0]


def test_a_signed_out_write_never_reads_as_done_is_flagged():
    shown = _run_page(
        "globalThis.fetch = ANSWER.redirect; await post('/api/cancel', {pid: 1});"
        " const m = document.getElementById('msg'); return [m.textContent, m.className];"
    )
    assert shown == ["no answer: Error: signed out", "unavail"]


def test_blocked_storage_never_reloads_because_nothing_could_stop_the_second_is_flagged():
    count = _run_page(
        "sessionStorage.setItem = () => { throw new Error('blocked'); };"
        " globalThis.fetch = ANSWER.redirect; refresh(); await settle(); return reloads;"
    )
    assert count == 0
