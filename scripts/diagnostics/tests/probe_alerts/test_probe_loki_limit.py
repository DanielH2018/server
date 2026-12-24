"""`probe.py loki-query`: saying when Loki stopped at the --limit."""

import json

import pytest

from diagnostics.probe_lib import metrics
from diagnostics.probe_lib import subcommands
from lib import observability


def _run(result_type, entries):
    values = [[str(n), "1"] for n in range(entries)]
    data = {"resultType": result_type, "result": [{"values": values}]}
    body = {"status": "success", "data": data}
    client = observability.Client(fetch=lambda url, **_: json.dumps(body))
    argv = ["loki-query", '{app="x"}', "--loki", "homelab", "--limit", "5"]
    return metrics.run_query(subcommands.build_parser().parse_args(argv), client)


def test_a_full_page_of_lines_is_flagged_on_stderr(capsys):
    assert _run("streams", 5) == 0
    out = capsys.readouterr()
    assert "returned 5 lines, the --limit" in out.err
    assert out.out.splitlines() == ["1"] * 5


@pytest.mark.parametrize(
    ("result_type", "entries"),
    [("streams", 4), ("matrix", 5)],
    ids=["below-the-limit", "a-metric-query-has-no-line-limit"],
)
def test_a_complete_answer_is_clean(capsys, result_type, entries):
    assert _run(result_type, entries) == 0
    assert capsys.readouterr().err == ""
