"""discord_post's 2xx, User-Agent and length contract, and its opt-in spool (#3905).

The spool sends a post the host could not deliver on a later call.
"""

import io
import json
import urllib.error
from email.message import Message
from unittest import mock

import host_lib


class _Resp:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Discord:
    """A webhook that answers each POST from a script of outcomes, recording what arrived."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.delivered: list[str] = []
        self.headers: list[dict[str, str]] = []

    def urlopen(self, req, timeout=None):
        outcome = self.outcomes.pop(0) if self.outcomes else 204
        if outcome == "down":
            raise urllib.error.URLError("[Errno -2] Name or service not known")
        if outcome >= 400:
            raise urllib.error.HTTPError(
                req.full_url, outcome, "err", Message(), io.BytesIO(b"")
            )
        self.headers.append(req.headers)
        self.delivered.append(json.loads(req.data)["content"])
        return _Resp(outcome)


def _post(discord, spool, content, **kwargs):
    with mock.patch("host_lib.urllib.request.urlopen", discord.urlopen):
        return host_lib.discord_post(
            "https://x", content, "ua", spool_dir=spool and str(spool), **kwargs
        )


def test_discord_post_sends_user_agent_and_true_on_2xx():
    discord = _Discord()
    assert _post(discord, None, "hello") is True
    assert "ua" in discord.headers[0].values()
    assert discord.delivered == ["hello"]


def test_discord_post_false_on_non_2xx():
    with mock.patch(
        "host_lib.urllib.request.urlopen", lambda req, timeout=None: _Resp(500)
    ):
        assert host_lib.discord_post("https://x", "hi", "ua") is False


def test_discord_post_clamps_the_marked_message_and_keeps_the_truncation_marker():
    # The cap applies after the marker prefix, and the cut message must END in the marker:
    # a reader cannot otherwise tell a cut message from a complete one.
    discord = _Discord()
    _post(discord, None, "x" * 5000, marker="renovate:")
    (content,) = discord.delivered
    assert len(content) == host_lib.DISCORD_MAX
    assert content.startswith("renovate: x")
    assert content.endswith(host_lib.DISCORD_TRUNCATED)


def test_a_post_lost_to_an_outage_is_delivered_on_the_next_call(tmp_path):
    spool = tmp_path / "spool"
    discord = _Discord("down")
    assert _post(discord, spool, "first", marker="renovate:") is False
    assert len(list(spool.glob("*.json"))) == 1

    assert _post(discord, spool, "second") is True
    first, second = discord.delivered
    assert first.startswith("renovate: first\n(delayed: first attempt ")
    assert first.endswith(" UTC)")
    assert second == "second"  # sent at once, so it carries no delay line
    assert not list(spool.glob("*.json"))


def test_while_the_queue_cannot_flush_a_new_post_joins_it_without_an_attempt(tmp_path):
    spool = tmp_path / "spool"
    discord = _Discord("down", "down")
    _post(discord, spool, "first")
    _post(discord, spool, "second")
    assert (
        discord.outcomes == []
    )  # one attempt per call: the flush, not the new post too
    assert len(list(spool.glob("*.json"))) == 2


def test_a_rejected_post_is_not_queued_and_a_rejected_queued_post_is_dropped(tmp_path):
    spool = tmp_path / "spool"
    discord = _Discord(400)
    _post(discord, spool, "bad payload")
    assert not list(spool.glob("*.json"))

    discord = _Discord(503, 400)
    _post(discord, spool, "queued")
    assert _post(discord, spool, "next") is True
    assert discord.delivered == ["next"]  # the 400 dropped "queued" instead of blocking
    assert not list(spool.glob("*.json"))


def test_a_429_is_queued(tmp_path):
    spool = tmp_path / "spool"
    _post(_Discord(429), spool, "rate limited")
    assert len(list(spool.glob("*.json"))) == 1


def test_the_spool_keeps_only_the_newest_entries(tmp_path):
    spool = tmp_path / "spool"
    queued = host_lib.DISCORD_SPOOL_MAX + 1
    discord = _Discord(*["down"] * queued)
    for n in range(queued):
        _post(discord, spool, f"m{n}")
    assert len(list(spool.glob("*.json"))) == host_lib.DISCORD_SPOOL_MAX
    _post(discord, spool, "now")
    assert discord.delivered[0].startswith("m1\n")  # m0 was the one dropped


def test_without_a_spool_dir_a_failed_post_is_only_logged(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    discord = _Discord("down")
    with mock.patch("host_lib.urllib.request.urlopen", discord.urlopen):
        assert host_lib.discord_post("https://x", "hi", "ua") is False
    assert list(tmp_path.iterdir()) == []


def test_an_empty_webhook_queues_nothing(tmp_path):
    spool = tmp_path / "spool"
    assert host_lib.discord_post("", "hi", "ua", spool_dir=str(spool)) is False
    assert not spool.exists()


def test_a_long_queued_post_keeps_its_delay_line_inside_the_cap(tmp_path):
    spool = tmp_path / "spool"
    discord = _Discord("down")
    _post(discord, spool, "x" * 5000)
    _post(discord, spool, "now")
    delayed = discord.delivered[0]
    assert len(delayed) <= host_lib.DISCORD_MAX
    assert host_lib.DISCORD_TRUNCATED in delayed
    assert delayed.endswith(" UTC)")


def test_a_flush_with_no_webhook_or_no_queue_sends_nothing(tmp_path):
    spool = tmp_path / "spool"
    _post(_Discord("down"), spool, "queued")
    discord = _Discord()
    with mock.patch("host_lib.urllib.request.urlopen", discord.urlopen):
        assert host_lib.flush_discord_spool(str(spool), "", "ua") is False
        assert host_lib.flush_discord_spool(str(tmp_path / "none"), "https://x", "ua")
    assert discord.delivered == []
    assert len(list(spool.glob("*.json"))) == 1
