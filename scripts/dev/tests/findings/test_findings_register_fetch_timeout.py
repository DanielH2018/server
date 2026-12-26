"""The register fetch carries its own timeout, because it outgrew `lib.gh`'s default.

`load_issues` asks gh for `body` and `comments` on every `claude` issue in the state it is
given. `--state all` is 4.19 MB across about 900 issues and takes 67.5s wall, past
`lib.gh.gh`'s 60s default — so every findings.py subcommand would die with `gh failed: ...
timed out after 60.0 seconds`, `open` included. A session could neither file a finding nor read
the register, and the failure looked like a GitHub outage rather than a fetch that had grown.
`open` searches for its one fingerprint instead (`gh_calls.fingerprint_match`). The override is
a ceiling over fetches measured in seconds, kept because the register keeps growing.

The kwarg is the whole fix, so it is what these assert. `_findings_fakes` records argv only, so
these tests stub `gh_json` themselves to see the keyword.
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
