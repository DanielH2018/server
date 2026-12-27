"""`load_issues` passes the timeout `gh_calls.REGISTER_FETCH_TIMEOUT` explains.

`_findings_fakes` records argv only, so this stubs `gh_json` itself to see the keyword.
"""

from dev.findings_lib.boundaries import FindingsTools
from dev.findings_lib.gh_calls import (
    REGISTER_FETCH_TIMEOUT,
    load_issues,
)


def _recording_tools(answer):
    """FindingsTools whose `gh_json` records the kwargs it was handed."""
    seen: list[dict] = []

    def gh_json(*argv, **kwargs):
        seen.append(kwargs)
        return answer

    return FindingsTools(gh_json=gh_json), seen


def test_the_register_fetch_asks_for_more_than_the_gh_default():
    tools, seen = _recording_tools([])
    load_issues(tools)
    assert seen == [{"timeout": REGISTER_FETCH_TIMEOUT}]
