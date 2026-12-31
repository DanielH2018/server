"""Resolving the merge commit and classifying what the PR reaches, before any wait.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_classify.py
"""

import dataclasses

import pytest

from _land_fakes import MERGE_SHA, PRIMARY, Fakes
from deploy_tools.land_lib import land_tags
from deploy_tools.land_lib import classify
from deploy_tools.land_lib.landing import Classification
from deploy_tools.land_lib.outcome import Outcome


def test_resolve_records_the_merge_sha_and_fetches_master(landing):
    ln, calls = landing()
    classify.resolve(ln)
    assert ln.merge_sha == MERGE_SHA and ln.ledger.merge_sha == MERGE_SHA
    assert ln.ledger.t_merged is not None
    fetch = ("fetch", "-q", "--no-write-fetch-head", "origin", "master")
    assert ("git", fetch, {"cwd": PRIMARY}) in calls


def test_a_pr_with_no_merge_commit_dies(landing):
    ln, _ = landing(Fakes(gh_views={"mergeCommit": {"mergeCommit": None}}))
    with pytest.raises(Outcome) as exc:
        classify.resolve(ln)
    assert exc.value.rc == 1 and "no merge commit" in exc.value.error


def test_the_range_comes_from_the_pull_ref_and_its_merge_base(landing):
    """Not `--since` (other sessions' work) and not `MERGE_SHA^` (wrong for a rebase merge)."""
    ln, calls = landing()
    ln.merge_sha = MERGE_SHA
    assert classify.pr_range(ln, "prhead") == "prbase..prhead"
    git = [c[1] for c in calls if c[0] == "git"]
    assert (
        "fetch",
        "-q",
        "--no-write-fetch-head",
        "origin",
        "refs/pull/999/head",
    ) in git
    assert ("merge-base", "prhead", MERGE_SHA) in git


def test_an_unreadable_range_is_empty_and_says_so(landing, capsys):
    """Empty keeps every comment-only edit loud -- the direction a wrong answer must fall."""
    ln, _ = landing(Fakes(pull_ref_rc=1))
    assert classify.pr_range(ln, "prhead") == ""
    assert "no comment-only edit is read as quiet" in capsys.readouterr().out


def test_the_note_is_asked_about_the_prs_own_range_and_the_merge_commit(landing):
    asked = []

    def plane_note(paths, range_="", deployed=""):
        asked.append((range_, deployed))
        return ""

    ln, _ = landing(Fakes())
    ln.classifier = dataclasses.replace(ln.classifier, plane_note=plane_note)
    ln.merge_sha = MERGE_SHA
    classify.classify(ln)
    assert asked == [("prbase..prhead", MERGE_SHA)]
    assert ln.plane == ""


def test_a_file_list_github_cut_still_names_every_path_to_the_note(landing):
    asked = []

    def plane_note(paths, range_="", deployed=""):
        asked.append(paths)
        return ""

    listed = "docs/a.md"
    cut = "secrets/values/sonarr_api_key.yml"
    view = {"files": [{"path": listed}], "changedFiles": 2, "headRefOid": "prhead"}
    ln, _ = landing(
        Fakes(
            gh_views={"files,changedFiles,headRefOid": view},
            changed=f"{listed}\n{cut}\n",
        )
    )
    ln.classifier = dataclasses.replace(ln.classifier, plane_note=plane_note)
    ln.merge_sha = MERGE_SHA
    classify.classify(ln)
    assert asked == [[listed, cut]]


_NEW_ROLE_PR = {
    "files": [
        {"path": "k8s/roles/pihole-exporter/tasks/main.yml"},
        {"path": "hosts/daniel-box/vars.yml"},
    ],
    "changedFiles": 2,
}


def _real_derivation(ln):
    """Swap in the REAL plane_note and derive, keeping every other classifier faked."""
    ln.classifier = dataclasses.replace(
        ln.classifier, plane_note=land_tags.plane_note, derive=land_tags.derive
    )


def test_a_role_the_merge_commit_does_not_declare_owes_no_hand(landing):
    """It has no tag, and no hand can apply it, so the note names nothing.

    The `every-k8s-role-has-an-entry-or-is-a-named-helper` census row refuses such a role
    before merge.
    """
    ln, _ = landing(
        Fakes(
            gh_views={"files,changedFiles,headRefOid": _NEW_ROLE_PR}, declared_at=set()
        )
    )
    _real_derivation(ln)
    ln.merge_sha = MERGE_SHA
    classify.classify(ln)
    assert ln.resolved_tags == []
    assert ln.plane == ""


@pytest.mark.parametrize(
    "attr, value",
    [
        ("resolved_tags", ["x"]),
        ("plane", "x"),
        ("needs_diff", True),
    ],
)
def test_any_reach_disables_the_shortcut(landing, attr, value):
    ln, _ = landing()
    if attr in {f.name for f in dataclasses.fields(Classification)}:
        ln.classification = Classification(**{attr: value})
    else:
        setattr(ln, attr, value)
    classify.shortcut_if_nothing(ln)


def test_land_sh_exits_64_on_a_truncated_file_list_without_since(land_run):
    """64 is in the handoff's LAND_CODES, so the same refusal exits 64 direct and handed off."""
    from lib.exit_codes import LAND_BAD_ARGS

    rc, _, err, *_ = land_run([], Fakes(derived=([], "fallback")))
    assert "--since" in err
    assert rc == LAND_BAD_ARGS
