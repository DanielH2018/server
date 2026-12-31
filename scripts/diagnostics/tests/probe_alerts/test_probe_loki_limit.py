"""`probe.py loki-query`: what stderr says about a cut answer and an empty one."""

import json
from urllib.parse import parse_qs, urlsplit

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
    assert len(out.out.splitlines()) == 5


@pytest.mark.parametrize(
    ("result_type", "entries"),
    [("streams", 4), ("matrix", 5)],
    ids=["below-the-limit", "a-metric-query-has-no-line-limit"],
)
def test_a_complete_answer_is_clean(capsys, result_type, entries):
    assert _run(result_type, entries) == 0
    assert capsys.readouterr().err == ""


def _search(logql, *flags, matching):
    """Run a log search that finds nothing, on a store where `matching` is the selector it has."""
    asked = []

    def fetch(url, **_):
        asked.append(parse_qs(urlsplit(url).query))
        if "/labels" not in url:
            data = {"resultType": "streams", "result": []}
            return json.dumps({"status": "success", "data": data})
        selector = asked[-1].get("query")
        known = selector is None or selector == [matching]
        return json.dumps({"data": ["container", "job"] if known else []})

    argv = ["loki-query", logql, "--loki", "homelab", *flags]
    ns = subcommands.build_parser().parse_args(argv)
    assert metrics.run_query(ns, observability.Client(fetch=fetch)) == 0
    return asked


def test_an_empty_search_names_a_selector_that_matches_nothing(capsys):
    _search('{app="traefik"} |= "x"', matching='{container="traefik"}')
    out = capsys.readouterr()
    assert out.out == "no logs\n"
    assert 'no stream matches {app="traefik"}' in out.err
    assert "are container, job" in out.err
    assert "the last hour only" in out.err


def test_an_empty_search_says_when_the_filter_matched_nothing(capsys):
    selector = '{container="n8n", pod=~"n8n-[0-9]{2}"}'
    window = ["--since", "2026-12-20", "--until", "2026-12-21"]
    search, labels = _search(f'{selector} |= "{{x}}"', *window, matching=selector)
    err = capsys.readouterr().err
    assert "none passed the filter" in err
    assert "the last hour only" not in err
    assert (labels["start"], labels["end"]) == (search["start"], search["end"])


def test_an_empty_search_stays_quiet_when_the_labels_cannot_be_read(capsys):
    def fetch(url, **_):
        if "/labels" in url:
            raise SystemExit(75)
        data = {"resultType": "streams", "result": []}
        return json.dumps({"status": "success", "data": data})

    argv = ["loki-query", '{app="x"}', "--loki", "homelab"]
    ns = subcommands.build_parser().parse_args(argv)
    assert metrics.run_query(ns, observability.Client(fetch=fetch)) == 0
    assert capsys.readouterr() == ("no logs\n", "")
