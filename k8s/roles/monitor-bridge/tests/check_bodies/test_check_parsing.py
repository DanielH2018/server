"""Turning raw text into the values every check reads: env, timestamps, durations, alert text.

None of these touch the network. They are split out because a parsing bug is silent — a
timestamp that fails to parse makes a fresh reading look stale, and a sanitize() that lets
adversary-controlled alert text through reaches Discord verbatim.
"""

import bridge.common
import bridge.parsing
from bridge.config import load_config


# The `_FILE` indirection is exercised through the field it produces rather than through
# load_config's private reader, because the field is what every check actually consumes.


def test_env_file_reads_from_file_and_strips(tmp_path):
    f = tmp_path / "secret"
    # trailing newline from a rendered file must be stripped
    f.write_text("s3cret-token\n")
    env = {
        "CF_ANALYTICS_TOKEN_FILE": str(f),
        "CF_ANALYTICS_TOKEN": "inline-should-be-ignored",
    }
    assert load_config(env).CF_ANALYTICS_TOKEN == "s3cret-token"


def test_env_file_missing_file_falls_back_to_env(tmp_path):
    # A *_FILE path that doesn't exist must degrade to the plain env var, not raise — an
    # unguarded open() would fail the whole config build and silence every monitor over one
    # missing file.
    env = {
        "CF_ANALYTICS_TOKEN_FILE": str(tmp_path / "does-not-exist"),
        "CF_ANALYTICS_TOKEN": "inline-fallback",
    }
    assert load_config(env).CF_ANALYTICS_TOKEN == "inline-fallback"


def test_parse_duration_units():
    assert bridge.parsing.parse_duration("900s") == 900
    assert bridge.parsing.parse_duration("15m") == 900
    assert bridge.parsing.parse_duration("1h") == 3600
    assert bridge.parsing.parse_duration("2d") == 172800
    assert bridge.parsing.parse_duration("300") == 300  # bare number = seconds


def test_sanitize_defuses_discord_mentions_and_markdown():
    # A poisoned release title / indexer name must not ping the channel or break formatting.
    out = bridge.common.sanitize("@everyone `rm -rf`\nsee @here")
    assert "@" not in out
    assert "`" not in out
    assert "\n" not in out
