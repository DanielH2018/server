import os
import shutil

from dev.review_eval_results import RESULTS, main
from lib.git_testing import init_repo

RUN = "2026-12-18T20-31-02Z"


def _write_run(results, run=RUN, text="scored"):
    path = results / run / "summary.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_a_saved_run_survives_the_worktree_and_restores_into_the_next(tmp_path):
    store = tmp_path / "store"
    first = init_repo(tmp_path / "wt-a")
    _write_run(first / RESULTS)

    assert main(["save"], cwd=first, store=store) == 0
    shutil.rmtree(first)

    second = init_repo(tmp_path / "wt-b")
    assert main(["restore"], cwd=second, store=store) == 0
    assert (second / RESULTS / RUN / "summary.json").read_text() == "scored"


def test_a_stale_worktree_copy_does_not_overwrite_a_newer_saved_run(tmp_path):
    store = tmp_path / "store"
    tree = init_repo(tmp_path / "wt")
    stale = _write_run(tree / RESULTS, text="before label")
    os.utime(stale, (1_000_000, 1_000_000))
    _write_run(store, text="after label")

    main(["save"], cwd=tree, store=store)

    assert (store / RUN / "summary.json").read_text() == "after label"


def test_a_run_changed_after_its_save_is_saved_again(tmp_path):
    store = tmp_path / "store"
    tree = init_repo(tmp_path / "wt")
    saved = _write_run(store, text="partial")
    os.utime(saved, (1_000_000, 1_000_000))
    _write_run(tree / RESULTS, text="continued")

    main(["save"], cwd=tree, store=store)

    assert (store / RUN / "summary.json").read_text() == "continued"


def test_list_names_the_saved_runs(tmp_path, capsys):
    store = tmp_path / "store"
    _write_run(store)
    _write_run(store, run="2026-12-18T22-09-12Z")

    assert main(["list"], store=store) == 0
    assert capsys.readouterr().out.split() == [RUN, "2026-12-18T22-09-12Z"]


def test_outside_a_git_checkout_nothing_is_copied(tmp_path):
    store = tmp_path / "store"
    _write_run(store)
    plain = tmp_path / "plain"
    plain.mkdir()

    assert main(["restore"], cwd=plain, store=store) == 64
    assert not (plain / RESULTS).exists()
