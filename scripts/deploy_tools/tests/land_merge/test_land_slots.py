"""The landing slots: when a landing holds one, how many there are, and how long it waits.

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_slots.py
"""

import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from _land_fakes import Fakes
from _land_turn_fakes import HEAD, MERGED, OPEN, START_VIEW, UPDATED, call_order
from deploy_tools.land_lib import batch, line, slots, turn
from deploy_tools.land_lib import landing as landing_mod
from deploy_tools.land_lib.core import queue_machine
from deploy_tools.land_lib.core.queue_state import Kind
from deploy_tools.land_lib.outcome import Outcome
from deploy_tools.promote_lib.wait import WaitResult, WaitVerdict
from lib.proc_testing import fake_bin, path_with

# A reset epoch decades away, so the quota always resets "far" from the real clock.
_RESETS_IN_2096 = 4_000_000_000
_SETTLED = WaitResult(WaitVerdict.SETTLED, detail="1 applied", tags=("sonarr",))


def _names(calls):
    return [c[0] for c in calls]


def test_a_landing_holds_a_slot_from_the_master_ci_wait_to_its_verdict(land_run):
    rc, out, _, calls, _ = land_run([], Fakes(land_wait=[_SETTLED]))
    names = _names(calls)
    assert rc == 0 and "VERDICT: settled" in out
    assert names.index("try_slot") < names.index("await_ci")
    assert names.index("gate") < names.index("release_slot")
    assert out.index("== 2/") < out.index("took a landing slot after 0s")


def test_a_low_core_quota_lowers_the_count_to_1(land_run):
    quota = (100, _RESETS_IN_2096)
    _, _, _, calls, _ = land_run([], Fakes(land_wait=[_SETTLED], core_quota=quota))
    assert [c[1] for c in calls if c[0] == "try_slot"] == [(1,)]


def test_a_landing_waits_for_a_slot_only_as_long_as_its_merge_budgets_leave(
    landing, capsys
):
    ln, calls = landing(Fakes(slot=[False]), merge_timeout=60, merge_poll=30)
    ln.ledger.t_start = ln.tools.clock() - 50
    with slots.held(ln):
        pass
    slept = sum(c[1][0] for c in calls if c[0] == "sleep")
    assert slept == 60
    assert "going on without one" in capsys.readouterr().out


def test_a_landing_that_cannot_open_the_slots_goes_on_without_one(landing, capsys):
    ln, calls = landing(Fakes(slot=[OSError("read-only file system")]))
    with slots.held(ln):
        pass
    assert "sleep" not in _names(calls)
    assert "(read-only file system); going on without one" in capsys.readouterr().out


@pytest.mark.parametrize("hostname", [turn.TURN_HOST, "daniel-server"])
def test_a_cap_counts_every_held_slot_whichever_files_are_free(
    hostname, tmp_path, ssh_here, monkeypatch
):
    monkeypatch.delenv(turn.TURN_DIR_ENV)
    paths = slots._paths(tmp_path)
    others = [slots.try_take([path], 1) for path in paths[1:3]]
    take = slots._locker(hostname, tmp_path)
    assert take(slots.SLOT_NAMES, 2) is None
    release = take(slots.SLOT_NAMES, 3)
    assert release
    assert slots.try_take(paths, 3) is None
    for held in (release, *others):
        if held:
            held()


def test_a_moved_turn_dir_keeps_the_slots_on_this_host(tmp_path, monkeypatch):
    stubs = fake_bin(tmp_path / "bin", ssh="#!/usr/bin/env bash\nexit 255\n")
    monkeypatch.setenv("PATH", path_with(stubs))
    monkeypatch.setenv(turn.TURN_DIR_ENV, str(tmp_path))
    release = slots._locker("daniel-server", tmp_path / "unmoved")(slots.SLOT_NAMES, 1)
    assert release
    assert slots.try_take(slots._paths(tmp_path), 1) is None
    release()


def test_a_turn_host_that_does_not_answer_leaves_this_host_its_own_slots(
    tmp_path, monkeypatch, capsys
):
    stubs = fake_bin(
        tmp_path / "bin",
        ssh="#!/usr/bin/env bash\necho 'ssh: no route' >&2\nexit 255\n",
    )
    monkeypatch.setenv("PATH", path_with(stubs))
    monkeypatch.delenv(turn.TURN_DIR_ENV)
    take = slots._locker("daniel-server", tmp_path)
    held = [
        take(slots.SLOT_NAMES, queue_machine.SLOTS) for _ in range(slots.FALLBACK_COUNT)
    ]
    assert None not in held and take(slots.SLOT_NAMES, queue_machine.SLOTS) is None
    assert capsys.readouterr().out.count("daniel-box did not answer") == 1
    for release in held:
        if release:
            release()


def test_a_slot_file_that_cannot_be_opened_leaves_the_others_free(tmp_path):
    free = tmp_path / "free.lock"
    with pytest.raises(FileNotFoundError):
        slots.try_take([free, tmp_path / "missing" / "slot.lock"], 1)
    release = slots.try_take([free], 1)
    assert release
    release()


_K8S = ["k8s/roles/sonarr/defaults/main.yml"]
# A role whose commit `promote` deploys alone.
_FLUX_ROLE = ["k8s/roles/flux/defaults/main.yml"]
_SERVICES = ["k8s/services.yml"]
_DOCS = ["docs/deploy/landing/landing.md"]
# A path outside documents and tests that changes no k8s role.
_SCRIPT = ["scripts/lib/git.py"]
_RATE_LIMITED = subprocess.CalledProcessError(
    1, "gh", stderr="gh: You have exceeded a secondary rate limit. (HTTP 403)"
)
# The record of `Landing.changed_paths` reading the PR's file list.
_FILES = "gh:files,headRefOid"


def _merging(landing, paths, draft=False, views=None, **fakes):
    """A landing of a PR changing `paths`, whose head reads green and merges."""
    views = {
        "state,mergeable,headRefOid": [OPEN, MERGED],
        START_VIEW: {"isDraft": draft, **OPEN},
        "files,headRefOid": {"files": [{"path": p} for p in paths], "headRefOid": HEAD},
        **(views or {}),
    }
    ln, calls = landing(Fakes(gh_views=views, **fakes))
    ln.direct_merge_subject = "Take turns"
    return ln, calls


def _land(ln) -> None:
    """The merge wait and its batch, as the pipeline runs them."""
    with turn.held(ln) as take_turn:
        batch.land(ln, take_turn)


@pytest.mark.parametrize(
    ("paths", "fakes", "why"),
    [
        (_K8S, {"deploy_hold": "abc123"}, "holds 'abc123', and this PR changes what"),
        (_SERVICES, {"deploy_hold": "abc123"}, "holds 'abc123', and this PR changes"),
        (_K8S, {"in_window": True, "slot": [False]}, "no-promotion window"),
    ],
    ids=["hold", "services-yml-under-a-hold", "window"],
)
def test_a_rule_refuses_the_merge_with_exit_75(landing, paths, fakes, why):
    ln, calls = _merging(landing, paths, **fakes)
    with pytest.raises(Outcome) as stop:
        _land(ln)
    assert stop.value.rc == 75 and why in stop.value.error
    assert "merge" not in call_order(calls)


def _in_a_real_line(ln, tmp_path, at_each_poll):
    """Give `ln` a line kept in `tmp_path`, and call `at_each_poll(the_line)` at each sleep."""
    the_line = line.here(tmp_path)

    def sleep(seconds):
        at_each_poll(the_line)

    ln.tools = replace(ln.tools, line=the_line, sleep=sleep)


def _line_during_a_step_out(landing, tmp_path, lands_alone):
    """What the line's `waiting` read at each poll of a draft's landing that steps out."""
    ln, calls = _merging(
        landing,
        _SCRIPT,
        draft=True,
        compare=[_RATE_LIMITED, []],
        turn=[True, False, True],
    )
    ln.lands_alone = lands_alone
    seen = []
    _in_a_real_line(
        ln, tmp_path, lambda the_line: seen.append(the_line("waiting", "120"))
    )
    _land(ln)
    assert "merge" in call_order(calls)
    return seen


def test_a_draft_that_steps_out_of_the_turn_keeps_its_place_in_the_line(
    landing, tmp_path
):
    seen = _line_during_a_step_out(landing, tmp_path, False)
    assert any(f"999 {HEAD} " in read for read in seen)


def test_a_draft_that_lands_alone_steps_out_without_rejoining_the_line(
    landing, tmp_path
):
    seen = _line_during_a_step_out(landing, tmp_path, True)
    assert not any(f"999 {HEAD} " in read for read in seen)


@pytest.mark.parametrize(
    ("paths", "draft", "fakes"),
    [
        (_DOCS, False, {"deploy_hold": "abc123"}),
        (_K8S, False, {"in_window": True}),
        (_FLUX_ROLE, False, {"slot": [False]}),
        (_FLUX_ROLE, True, {"slot": [False]}),
    ],
    ids=[
        "docs-under-a-hold",
        "window-with-no-slot-held",
        "a-serial-pr-beside-a-landing-past-its-merge",
        "a-serial-draft-beside-a-landing-past-its-merge",
    ],
)
def test_a_pr_no_rule_bars_merges(landing, paths, draft, fakes):
    ln, calls = _merging(landing, paths, draft, **fakes)
    _land(ln)
    assert "merge" in call_order(calls)


def test_a_k8s_pr_merges_when_every_read_of_the_queue_fails(landing):
    refused = OSError("ssh daniel-box: no route")

    def no_window():
        raise refused

    ln, calls = _merging(
        landing, _K8S, draft=True, deploy_hold=refused, line=[refused], slot=[refused]
    )
    ln.tools = replace(ln.tools, in_reboot_window=no_window)
    _land(ln)
    assert "hold" in _names(calls)
    assert "merge" in call_order(calls)


@pytest.mark.parametrize("draft", [True, False], ids=["a-draft", "a-ready-head"])
def test_the_prs_files_are_read_before_the_turn_and_not_inside_it(landing, draft):
    ln, calls = _merging(landing, _K8S, draft)
    _land(ln)
    names = _names(calls)
    assert names.count(_FILES) == 1
    assert names.index(_FILES) < names.index("try_turn")
    assert "merge" in call_order(calls)


def test_the_files_are_read_again_for_a_head_they_were_not_read_at(landing):
    ln, calls = _merging(landing, _K8S)
    ln.changed_paths(HEAD)
    ln.changed_paths(HEAD)
    ln.changed_paths(UPDATED)
    assert _names(calls).count(_FILES) == 2


def test_a_pr_of_over_100_files_is_k8s_by_a_path_the_view_leaves_out(landing):
    docs = [f"docs/{i}.md" for i in range(landing_mod.VIEW_FILES_MAX)]
    ln, _ = _merging(landing, docs)
    pages = [
        [{"filename": path, "status": "modified"} for path in docs],
        [{"filename": "k8s/roles/flux/defaults/main.yml", "status": "modified"}],
    ]
    gh_json = ln.tools.gh_json
    ln.tools = replace(
        ln.tools,
        gh_json=lambda *a, **k: pages if a[-1].endswith("/files") else gh_json(*a, **k),
    )
    assert slots.kind_of(ln, HEAD)[0] is Kind.K8S


def test_a_large_prs_renamed_from_path_counts_as_changed(landing):
    docs = [f"docs/{i}.md" for i in range(landing_mod.VIEW_FILES_MAX)]
    moved = {
        "filename": "docs/longhorn.yml",
        "previous_filename": _K8S[0],
        "status": "renamed",
    }
    ln, _ = _merging(landing, docs, pr_files=[moved])
    assert ln.changed_paths(HEAD) == ["docs/longhorn.yml", _K8S[0]]


def test_a_draft_a_rule_bars_spends_no_run(landing):
    ln, calls = _merging(landing, _K8S, draft=True, deploy_hold="abc123")
    with pytest.raises(Outcome) as stop:
        _land(ln)
    assert stop.value.rc == 75
    assert "pr ready" not in call_order(calls)


def test_the_window_check_leaves_the_slots_free(landing):
    ln, _ = _merging(landing, _K8S, in_window=True)
    ln.tools = replace(ln.tools, try_slot=None)
    slots.refuse_before_merge(ln, HEAD)
    moved = Path(os.environ[turn.TURN_DIR_ENV])
    release = slots.try_take([moved / n for n in slots.SLOT_NAMES], 1)
    assert release
    release()
