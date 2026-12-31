"""A deploy's read is tried again while no answer comes or the server fails.

Run: uv run pytest scripts/deploy_tools/tests/release/test_forge_retries.py
"""

import io
import urllib.error
import urllib.request
from email.message import Message

import pytest

from deploy_tools import forge
from deploy_tools.forge_transport import (
    ForgeError,
    Response,
    retrying,
    urllib_transport,
)

OK = Response(200)
STALLED = ForgeError("GET https://ghcr: The read operation timed out")


def _answers(*outcomes: Response | ForgeError):
    """A transport that gives each outcome in turn, and the list of methods it was sent."""
    left, sent = list(outcomes), []

    def send(method, url, headers):
        sent.append(method)
        outcome = left.pop(0)
        if isinstance(outcome, ForgeError):
            raise outcome
        return outcome

    return send, sent


@pytest.mark.parametrize("first", [STALLED, Response(503)], ids=["no-answer", "503"])
def test_a_failed_first_read_is_sent_again(first):
    send, sent = _answers(first, OK)
    waits = []
    assert retrying(send, waits.append)("GET", "https://ghcr", {}) == OK
    assert (len(sent), len(waits)) == (2, 1)


def test_a_refusal_is_final():
    send, sent = _answers(Response(404))
    assert retrying(send, lambda _: None)("GET", "https://ghcr", {}).status == 404
    assert len(sent) == 1


def test_a_server_that_never_answers_fails_after_three_tries():
    send, sent = _answers(STALLED, STALLED, STALLED)
    with pytest.raises(ForgeError, match="timed out"):
        retrying(send, lambda _: None)("GET", "https://ghcr", {})
    assert len(sent) == 3


def test_a_delete_is_sent_once():
    send, sent = _answers(Response(502))
    retrying(send, lambda _: None)("DELETE", "https://api.github.com", {})
    assert sent == ["DELETE"]


class _Body(io.BytesIO):
    status = 200
    headers = Message()


def test_the_clients_ride_out_two_dropped_answers(monkeypatch):
    answers = [TimeoutError("read"), urllib.error.URLError("closed"), _Body(b"[]")]

    def urlopen(request, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    patient = retrying(urllib_transport, lambda _: None)
    github = forge.connect({"GITHUB_TOKEN": "job-token"}, patient).github
    assert github.commit_pulls("a" * 40) == []
    assert answers == []
