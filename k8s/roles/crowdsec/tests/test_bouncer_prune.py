"""The bouncer prune's decision: which rows `cscli bouncers prune` removes, and when a run
refuses because the prune could delete the last row holding the edge's key (`files/bouncer_prune.py`).

Run: uv run pytest k8s/roles/crowdsec/tests/test_bouncer_prune.py
"""

import json
from datetime import UTC, datetime, timedelta

import bouncer_prune as bp

NOW = datetime(2026, 9, 27, 15, 0, tzinfo=UTC)


def _ts(age):
    """A timestamp `age` before NOW, in Go's RFC3339Nano shape as `cscli -o json` prints it."""
    return (NOW - age).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def _row(name, pulled=None, created=timedelta(days=60)):
    return {
        "name": name,
        "last_pull": _ts(pulled) if pulled is not None else None,
        "created_at": _ts(created),
    }


LIVE = _row("k8straefik@10.42.0.207", pulled=timedelta(seconds=40))
OBSERVED = [
    _row("k8straefik", pulled=timedelta(days=49)),
    _row("k8straefik@10.42.0.12", pulled=timedelta(days=3)),
    _row("k8straefik@10.42.0.150", pulled=timedelta(hours=2)),
    LIVE,
    _row("dockertraefik"),
]


def test_stale_rows_are_pruned_and_the_live_row_is_kept():
    decided = bp.plan(OBSERVED, NOW)
    assert not decided.refused
    assert decided.prune == [
        "dockertraefik",
        "k8straefik",
        "k8straefik@10.42.0.12",
        "k8straefik@10.42.0.150",
    ]


def test_an_edge_row_pulled_inside_the_margin_is_refused():
    # 55 minutes is inside the hour but not hour-minus-margin: the gap between list and prune must
    # not age the only survivor out.
    rows = [_row("k8straefik@10.42.0.207", pulled=timedelta(minutes=55))]
    assert bp.plan(rows, NOW).refused


def test_a_list_with_no_edge_row_is_refused():
    assert bp.plan([_row("dockertraefik")], NOW).refused


def test_another_bouncers_fresh_pull_does_not_count_as_the_edge_survivor():
    rows = [
        _row("k8straefik@10.42.0.207", pulled=timedelta(hours=3)),
        _row("k8straefikx", pulled=timedelta(seconds=10)),
    ]
    assert bp.plan(rows, NOW).refused


def test_main_reports_what_the_second_list_shows_not_what_it_planned(capsys):
    calls = []
    # The prune removed only two of the four rows the plan expected: the summary must say so.
    after = [LIVE, OBSERVED[2], OBSERVED[4]]
    lists = iter([OBSERVED, after])

    def runner(argv):
        # The sidecar runs its own cscli, never `kubectl exec` into the engine container.
        assert argv[0] == bp.CSCLI
        calls.append(argv[1:])
        return json.dumps(next(lists)) if argv[-1] == "json" else ""

    assert bp.main(runner, now=NOW) == 0
    assert calls == [
        ["bouncers", "list", "-o", "json"],
        ["bouncers", "prune", "-d", "60m", "--force"],
        ["bouncers", "list", "-o", "json"],
    ]
    assert capsys.readouterr().out.strip() == (
        "pruned 2 rows: k8straefik,k8straefik@10.42.0.12; "
        f"2 k8straefik rows left, oldest last pull {OBSERVED[2]['last_pull']}"
    )


def test_main_refuses_without_pruning(capsys):
    calls = []
    stale = [_row("k8straefik@10.42.0.207", pulled=timedelta(hours=3))]

    def runner(argv):
        assert argv[0] == bp.CSCLI
        calls.append(argv[1:])
        return json.dumps(stale)

    assert bp.main(runner, now=NOW) == 1
    assert calls == [["bouncers", "list", "-o", "json"]]
    assert capsys.readouterr().out.startswith("refusing to prune")
