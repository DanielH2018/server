"""Holds the landing-annotation chain together end to end.

    land.py  --/dev/log-->  syslog  --alloy-->  Loki  <--  Landings dashboard

land_lib/ledger.py writes one logfmt line per landing; the Landings dashboard unwraps named
fields out of it. The two are edited independently, and nothing else checks that the field
a panel unwraps is a field the script writes. Same shape as test_deploy_annotations.py.
"""

import json
import re

import pytest
from _helpers import REPO as _REPO
from deploy_tools.land_lib.ledger import Ledger, annotation_line
from deploy_tools.land_lib.outcome import NEXT, Cause, Verdict
from deploy_tools.land_lib.transitions import transition_line

_BOARD = _REPO / "k8s/roles/observability/files/dashboards/Infrastructure/landings.json"


def _sample_line() -> str:
    return annotation_line(
        Ledger(pr="1", t_start=0.0, merge_sha="0123456789abcdef", verdict="settled"),
        0,
        12.0,
    )


def _board_exprs() -> list[str]:
    exprs: list[str] = []

    def visit(node):
        if isinstance(node, dict):
            if isinstance(node.get("expr"), str):
                exprs.append(node["expr"])
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)

    visit(json.loads(_BOARD.read_text()))
    return exprs


def _fields_the_board_unwraps_but_the_ledger_omits(exprs: list[str]) -> set[str]:
    """The unwrapped names in `exprs` that no `key=` in a sample annotation supplies."""
    unwrapped = {m.group(1) for e in exprs for m in re.finditer(r"unwrap (\w+)", e)}
    assert unwrapped, "the board unwraps no field at all"
    return unwrapped - set(re.findall(r"(\w+)=", _sample_line()))


def test_every_field_the_board_unwraps_is_one_the_ledger_writes():
    missing = _fields_the_board_unwraps_but_the_ledger_omits(_board_exprs())
    assert not missing, missing


def _panel_unwraps(title: str) -> set[str]:
    (panel,) = [
        p for p in json.loads(_BOARD.read_text())["panels"] if p["title"] == title
    ]
    return {
        m.group(1)
        for target in panel["targets"]
        for m in re.finditer(r"unwrap (\w+)", target["expr"])
    }


@pytest.mark.parametrize("title", ["Landing phases", "Queueing over the range"])
def test_each_queueing_panel_unwraps_every_wait_the_ledger_writes(title):
    waits = set(re.findall(r"(\w+_wait)=", _sample_line()))
    assert {"turn_wait", "serial_wait", "yield_wait"} <= waits, waits
    assert waits - _panel_unwraps(title) == set()


def _unwraps_that_keep_per_landing_labels(exprs: list[str]) -> list[str]:
    """The `exprs` that unwrap a field without a `| keep <field>` stage just before it.

    Without it every field logfmt extracts (`pr`, `sha`, ...) stays a label, so each landing
    is its own series: the phases panel colours every landing apart, and a 7d range passes
    Loki's 500-series cap and the medians panel reads No Data.
    """
    return [
        e
        for e in exprs
        for field in re.findall(r"unwrap (\w+)", e)
        if f"| keep {field} | unwrap {field}" not in e
    ]


def test_every_unwrap_collapses_to_one_series_per_field():
    exprs = [e for e in _board_exprs() if "unwrap" in e]
    assert len(exprs) >= 8, exprs
    assert _unwraps_that_keep_per_landing_labels(exprs) == []


def test_an_unwrap_that_keeps_per_landing_labels_would_be_caught():
    planted = '{job="syslog"} | logfmt | unwrap total [$__range]'
    assert _unwraps_that_keep_per_landing_labels([*_board_exprs(), planted]) == [
        planted
    ]


def _labels_the_board_groups_by_but_the_ledger_omits(exprs: list[str]) -> set[str]:
    """The `sum by (x)` labels in `exprs` that no `key=` in a sample annotation supplies."""
    grouped = {
        name.strip()
        for e in exprs
        for m in re.finditer(r"by \(([^)]*)\)", e)
        for name in m.group(1).split(",")
        if name.strip()
    }
    assert grouped, "the board groups by no label at all"
    return grouped - set(re.findall(r"(\w+)=", _sample_line()))


def test_every_label_the_board_groups_by_is_one_the_ledger_writes():
    missing = _labels_the_board_groups_by_but_the_ledger_omits(_board_exprs())
    assert not missing, missing


def test_a_label_the_ledger_does_not_write_would_be_caught():
    planted = ['sum by (not_a_real_label) (count_over_time({job="syslog"} [$__range]))']
    assert _labels_the_board_groups_by_but_the_ledger_omits(
        [*_board_exprs(), *planted]
    ) == {"not_a_real_label"}


def _cause_panel() -> dict:
    """The one panel that groups by `cause`, found by its expr rather than its title."""
    panels = [
        p
        for p in json.loads(_BOARD.read_text())["panels"]
        if any("by (cause)" in t.get("expr", "") for t in p.get("targets", []))
    ]
    assert len(panels) == 1, [p.get("title") for p in panels]
    return panels[0]


def _cause_expr() -> str:
    (expr,) = [
        t["expr"] for t in _cause_panel()["targets"] if "by (cause)" in t["expr"]
    ]
    return expr


# `landing-live` is left out: that stop writes no annotation.
_CAUSE_BESIDE_ANOTHER_VERDICT = sorted(
    (Verdict(verdict), cause)
    for verdict, cause in NEXT
    if isinstance(cause, Cause)
    and verdict != Verdict.DEPLOY_FAILED
    and cause != Cause.LANDING_LIVE
)

_LABEL_FILTER = re.compile(r'^(\w+)\s*(=~|!~|!=|=)\s*"((?:[^"\\]|\\.)*)"$')


def _selects(expr: str, line: str) -> bool:
    """Whether `expr`'s pipeline keeps `line`, evaluating its line and label filters.

    Only the stages the Landings board uses are understood. Any other stage fails the
    calling test by assertion, naming the stage, rather than being skipped.
    """
    selector_end = expr.index("}") + 1
    pipeline = re.sub(r"\s*\[\$__\w+\]\)+\s*$", "", expr[selector_end:])
    labels: dict[str, str] = {}
    # Split on the pipes outside quotes: the fixture filter's regex holds `|` of its own.
    stages = re.findall(r'(?:[^|"]|"(?:[^"\\]|\\.)*")+', pipeline)
    for stage in (s.strip() for s in stages):
        if not stage:
            continue
        if stage.startswith("= "):  # the `|=` line filter, split on its pipe
            if json.loads(stage[2:].strip()) not in line:
                return False
        elif stage == "logfmt":
            labels = dict(re.findall(r'(\w+)=("[^"]*"|\S*)', line))
        else:
            m = _LABEL_FILTER.match(stage)
            assert m, f"stage the test evaluator does not understand: {stage!r}"
            key, op, value = m.group(1), m.group(2), json.loads(f'"{m.group(3)}"')
            actual = labels.get(key, "")
            kept = {
                "=": actual == value,
                "!=": actual != value,
                "=~": re.fullmatch(value, actual) is not None,
                "!~": re.fullmatch(value, actual) is None,
            }[op]
            if not kept:
                return False
    return True


def test_no_panel_counts_a_transition_line_as_a_landing():
    """Every board query selects `|= "event=landing"`, so a transition event named
    `landing...` would add a landing to each panel at every state change."""
    # Only the selecting stages, which come before any `keep`.
    exprs = [e.split(" | keep ")[0] for e in _board_exprs()]
    assert all(_selects(e, _sample_line()) for e in exprs if "cause" not in e)
    assert [
        e
        for e in exprs
        if _selects(e, transition_line("1", "grading", "verdict", 1.0, "settled"))
    ] == []


def test_the_cause_panel_selects_on_a_non_empty_cause():
    """The panel selects `cause!=""`, not `verdict="deploy-failed"`.

    The reader half too: writing `cause` into the annotation splits nothing on its own,
    so this asserts a panel reads it, not merely that the field can be parsed.
    """
    expr = _cause_expr()
    assert re.search(r'\|\s*cause\s*!=\s*""', expr), expr
    assert 'verdict="deploy-failed"' not in expr, expr
    assert any("by (verdict)" in e for e in _board_exprs())


@pytest.mark.parametrize(
    ("verdict", "cause"),
    _CAUSE_BESIDE_ANOTHER_VERDICT,
    ids=[c.value for _, c in _CAUSE_BESIDE_ANOTHER_VERDICT],
)
def test_the_cause_panel_counts_a_cause_beside_any_verdict(verdict, cause):
    """A cause beside an exit-75 verdict is a bar on the panel, not only a raw line.

    The panel's own pipeline runs over the line the ledger writes for that landing.
    """
    expr = _cause_expr()
    line = annotation_line(
        Ledger(pr="1", t_start=0.0, verdict=verdict, cause=cause), 75, 3.0
    )
    assert _selects(expr, line), (expr, line)
    no_cause = annotation_line(
        Ledger(pr="1", t_start=0.0, verdict=Verdict.SETTLED), 0, 3.0
    )
    assert not _selects(expr, no_cause), (expr, no_cause)


def test_the_cause_panel_title_does_not_name_deploy_failed_alone():
    title = _cause_panel()["title"]
    if Verdict.DEPLOY_FAILED.value in title:
        assert all(v.value in title for v, _ in _CAUSE_BESIDE_ANOTHER_VERDICT), title


def test_the_board_description_names_every_verdict_that_carries_a_cause():
    """The description's `cause` sentence said it is empty beside every other verdict."""
    description = json.loads(_BOARD.read_text())["description"]
    missing = [
        v.value
        for v, _ in _CAUSE_BESIDE_ANOTHER_VERDICT
        if f"`{v.value}`" not in description
    ]
    assert not missing, missing


def test_the_board_filters_on_a_literal_the_ledger_writes():
    literals = {
        m.group(1) for e in _board_exprs() for m in re.finditer(r'\|=\s*"([^"]+)"', e)
    }
    assert literals
    for literal in literals:
        assert literal in _sample_line(), literal


def test_a_field_the_ledger_does_not_write_would_be_caught():
    """The rejecting half, driven through the same comparison the real test uses.

    Asserting only that the sample line lacks `not_a_real_phase` proves nothing about the
    comparison -- it would pass with the subtraction deleted. A planted expr must be
    reported as missing.
    """
    planted = ['{job="syslog"} | logfmt | unwrap not_a_real_phase [$__interval]']
    assert _fields_the_board_unwraps_but_the_ledger_omits(
        [*_board_exprs(), *planted]
    ) == {"not_a_real_phase"}


def test_an_unreached_stamp_leaves_its_field_empty():
    line = annotation_line(Ledger(pr="1", t_start=0.0), 75, 5.0)
    assert " wait_merge= " in line and "verdict=aborted" in line


def test_the_datasource_uid_matches_the_provisioned_one():
    uids = set(re.findall(r'"uid":\s*"([^"]+)"', _BOARD.read_text())) - {"landings"}
    assert uids == {"bf4q19tuivta8e"}, uids


def test_a_deploy_failed_line_names_its_cause():
    """`deploy-failed` alone
    live", so the cause rides on the same line. Every other verdict leaves it empty, like an
    unreached stamp."""
    line = annotation_line(
        Ledger(pr="1", t_start=0.0, verdict="deploy-failed", cause="tag-miss"), 1, 3.0
    )
    assert "verdict=deploy-failed cause=tag-miss " in line
    assert " cause= " in annotation_line(Ledger(pr="1", t_start=0.0), 75, 5.0)


_FIXTURE_FILTER = '| pr !~ "^(939|999|999999|unknown)$"'


def _exprs_without_the_fixture_filter(exprs: list[str]) -> list[str]:
    """The board exprs that do not drop the land.sh suite's syslog fixtures.

    DECIDED: the discriminator is the PR id, never an empty `sha`. Until `_no_syslog` landed
    on 2026-09-03 every test that ran the real `land.sh` wrote its annotation to the host's
    syslog, carrying `pr=939`, `pr=999`, `pr=999999`, or `pr=unknown`. The last was an
    argparse failure, which reached the EXIT trap before the ledger had a PR, so those rows
    carry no sha and no phase timing. The emitter no longer writes those, so the
    `unknown` rows are historic and the filter keeps dropping them for the rest of the 744h
    window.

    Dropping `sha=""` rows instead is wrong: a real landing that aborts before the merge
    leaves `sha` empty too, so the board would lose most of its genuine `aborted` rows.

    The regex is anchored because LogQL's `!~` is not. Unanchored, `999` also matches
    `pr=999999` — which is how the two extra fixture rows were found — and would match a
    real PR 1999 once the repo reaches it.
    """
    assert len(exprs) >= 11, exprs
    return [e for e in exprs if _FIXTURE_FILTER not in e]


def test_every_panel_drops_the_land_sh_test_fixtures():
    assert _exprs_without_the_fixture_filter(_board_exprs()) == []


def test_a_panel_without_the_fixture_filter_would_be_caught():
    """The rejecting half: the check must name an unfiltered expr, not pass vacuously."""
    planted = '{job="syslog"} |= "event=landing" | logfmt'
    assert _exprs_without_the_fixture_filter([*_board_exprs(), planted]) == [planted]
