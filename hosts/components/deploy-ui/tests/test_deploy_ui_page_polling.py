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

# What `fetch` gives a signed-in request and a signed-out one.
_ANSWERS = """
const http = (status, text) => async () => ({type: 'basic', status, ok: status === 200,
  text: async () => text, json: async () => JSON.parse(text)});
const ANSWER = {
  ok: http(200, '{"unavailable": "x"}'), 401: http(401, ''),
  redirect: async () => ({type: 'opaqueredirect', status: 0, ok: false, text: async () => ''}),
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
    # fact: docs/deploy/landing/deploy-page.md#Usage count
    idle = {"inflight": 1, "log": 0}
    busy = {"inflight": 6, "log": 30}
    assert _asked(_queue([])) == idle
    assert _asked(_queue([_row("1", "waiting", 1, alive=False)])) == idle
    assert _asked(_queue([], runs=[_run("lock", "", 9)])) == idle
    assert _asked(_queue([_row("1", "waiting", 1)])) == busy
    assert _asked(_queue([_row("1", "turn", alive=None)])) == busy
    assert _asked(_queue([], runs=[_run("land", "1", 9)])) == busy


def _reloads(*answers: str) -> list[int]:
    """The page's reload count after a refresh under each answer in turn."""
    return _run_page(
        f"const counts = []; for (const answer of {json.dumps(answers)}) {{"
        " globalThis.fetch = ANSWER[answer]; refresh(); await settle();"
        " counts.push(reloads); } return counts;"
    )


@pytest.mark.parametrize("signed_out", ["redirect", "401"])
def test_a_signed_out_page_goes_to_sign_in_once_is_clean(signed_out):
    # fact: docs/deploy/landing/deploy-page.md#Usage count
    assert _reloads("ok", signed_out, signed_out) == [0, 1, 1]
    assert _reloads(signed_out, "ok", signed_out) == [1, 1, 2]


def test_a_signed_out_write_never_reads_as_done_is_flagged():
    shown = _run_page(
        "globalThis.fetch = ANSWER.redirect; await post('/api/cancel', {pid: 1});"
        " const m = document.getElementById('msg'); return [m.textContent, m.className];"
    )
    assert shown == ["no answer: Error: signed out", "unavail"]


def test_a_lost_connection_leaves_no_error_on_an_ended_log_is_clean():
    errors = _run_page(
        """const log = {unchanged: true}; view.name = 'land1.log'; const seen = [];
        globalThis.fetch = async () => { throw new Error('offline'); };
        await pollLog(); seen.push(view.err);
        globalThis.fetch = http(200, JSON.stringify(log));
        await pollLog(); seen.push(view.err); return seen;"""
    )
    assert "offline" in errors[0] and errors[1] == ""
