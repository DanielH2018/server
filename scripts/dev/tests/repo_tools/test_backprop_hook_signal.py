import re
from datetime import UTC, datetime

import pytest

from dev.backprop_lib import hook_signal

NOW = datetime(2026, 12, 3, tzinfo=UTC).timestamp()


def test_a_matcher_erroring_on_five_runs_is_a_gap_reserved_in_the_dotfiles_register():
    gaps = hook_signal.find_gaps({"Stop": 900}, {"Stop": 5}, NOW)
    assert [(g.name, g.count, g.repo, g.reserve) for g in gaps] == [
        ("Stop", 5, hook_signal.DOTFILES, True)
    ]


def test_a_matcher_erroring_on_four_runs_is_not_a_gap():
    assert hook_signal.find_gaps({"Stop": 900}, {"Stop": 4}, NOW) == []


@pytest.mark.parametrize("service", ["claude-code", "claude-code-desktop"])
def test_every_hook_query_selects_the_cli_and_the_desktop_app(service):
    (gap,) = hook_signal.find_gaps({"Stop": 900}, {"Stop": 5}, NOW)
    for text in (
        hook_signal.runs_query(error_only=False),
        hook_signal.runs_query(error_only=True),
        gap.detail,
    ):
        selector = re.search(r'service_name=~?"([^"]+)"', text)
        assert selector and re.fullmatch(selector[1], service), text
