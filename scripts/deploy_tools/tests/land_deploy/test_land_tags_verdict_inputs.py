#!/usr/bin/env python3
"""What `land.sh` asks `land_tags` BEYOND the tag list, to reach a verdict.

Two questions:

* `service_tags_at` -- which tags exist AT A REF. Asked of a checkout, a role the
  PR itself registers reads as UNREGISTERED, which is what a role nobody registered reads as
  too, so the landing prints the expensive remedy for work one `--tags` run does.
* `plane_note` on a rotation -- where every k8s reader of a changed key gets the new value.

Its own module rather than test_land_tags.py: that file pins the DERIVATION against a fixture
and patches `declared_tags` away, while these read real git and the real remediation text.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_tags_verdict_inputs.py
"""

import functools
import subprocess

import pytest


from deploy_tools.land_lib import land_tags
from lib import secret_store
from lib.git_testing import commit, git_out, init_repo
from lib.repo_paths import REPO
from deploy_tools.land_lib import tools
from secrets_mgmt.stale_copies import unapplied_keys

# A retired role is DELETED and the same PR names its tag here, as a RENAME does for its old tag; an
# entry lasts one PR.
# Keep it hand-written: deriving it as `at_head - in_tree` would make the census assert `lost <=
# lost`.
RETIRED_TAGS: frozenset[str] = frozenset()


# service_tags_at: which tags exist AT A REF, not in the working tree


@pytest.fixture
def two_commit_repo(tmp_path):
    """A repo whose SECOND commit registers `pihole-exporter`; yields (repo, first, second).

    The role and its inventory entry arrive together, so the entry exists at the merge
    commit and in no checkout until checkout-sync fast-forwards.
    """
    repo = tmp_path / "repo"
    pi = repo / "hosts" / "daniel-pi"
    pi.mkdir(parents=True)
    (repo / "k8s").mkdir()
    box = repo / "k8s" / "services.yml"
    (pi / "vars.yml").write_text("containers_list:\n  - name: not-a-host\n")
    init_repo(repo)
    box.write_text("containers_list:\n  - name: sonarr\n")
    git_out(repo, "add", "-A")
    git_out(repo, "commit", "-q", "-m", "before", "--no-gpg-sign")
    first = git_out(repo, "rev-parse", "HEAD")
    box.write_text("containers_list:\n  - name: sonarr\n  - name: pihole-exporter\n")
    git_out(repo, "add", "-A")
    git_out(repo, "commit", "-q", "-m", "register it", "--no-gpg-sign")
    return repo, first, git_out(repo, "rev-parse", "HEAD")


def test_a_tag_registered_at_the_ref_is_declared_there(two_commit_repo):
    repo, _first, second = two_commit_repo
    assert land_tags.service_tags_at(second, repo) == {"sonarr", "pihole-exporter"}


def test_the_same_tag_is_not_declared_at_the_earlier_ref(two_commit_repo):
    """The must-not-fire half: read a commit before the entry and it is genuinely absent."""
    repo, first, _second = two_commit_repo
    assert land_tags.service_tags_at(first, repo) == {"sonarr"}


def test_a_host_vars_file_is_not_a_source_of_tags_at_a_ref(two_commit_repo):
    """Only `k8s/services.yml` declares tags; a service list in a host file declares none."""
    repo, _first, second = two_commit_repo
    assert "not-a-host" not in land_tags.service_tags_at(second, repo)


def test_an_unreadable_ref_raises_rather_than_reading_as_no_services(two_commit_repo):
    """An empty answer here would make every changed role read as unregistered fleet-wide.

    `declared_tags_at` turns this into None, and pins the same thing at its own seam."""
    repo, _first, _second = two_commit_repo
    with pytest.raises(subprocess.CalledProcessError):
        land_tags.service_tags_at("deadbeefdeadbeef", repo)


def test_an_empty_read_reaches_the_landing_as_none_not_as_an_empty_set(tmp_path):
    """The seam `land_lib` actually reads. `set()` says no service exists anywhere."""
    empty = tmp_path / "empty"
    empty.mkdir()
    init_repo(empty)
    git_out(empty, "commit", "-q", "--allow-empty", "-m", "nothing", "--no-gpg-sign")
    assert tools.declared_tags_at("HEAD", empty) is None


def test_this_repo_at_head_agrees_with_its_own_working_tree():
    """Non-vacuity. A reader that found no inventory file at all returns an empty set, which
    satisfies every assertion above about a tag being absent.

    SUBSET, NOT EQUALITY, and the difference is what makes a new service committable. The suite
    often runs before the commit exists (docs-refresh runs it between `git add` and `git commit`,
    and an author runs `uv run pytest` on uncommitted work), so `HEAD` is the commit BEFORE the
    one being made: a commit that adds a role has that role in the working tree and never at
    HEAD. Equality would therefore fail every new-service commit.

    The direction still catches what the assertion is for: a working tree that has LOST a tag
    HEAD declares means the reader is dropping entries, and `traefik` plus the floor below
    keep an empty or near-empty read from passing.

    A RETIREMENT is the one honest way to lose a tag, and it too is committed against a HEAD
    that still declares it. It is told apart by `RETIRED_TAGS` above: a lost tag named there
    is a retirement, and any other lost tag is still the reader dropping an entry.
    """
    at_head = land_tags.service_tags_at("HEAD", REPO)
    in_tree = land_tags.declared_tags()
    assert "traefik" in at_head
    assert len(at_head) >= 50, sorted(at_head)
    lost = at_head - in_tree
    assert lost <= RETIRED_TAGS, sorted(lost - RETIRED_TAGS)


@pytest.mark.parametrize(
    "files",
    [
        ["secrets/secrets.yml"],
        [
            "secrets/secrets.yml",
            "k8s/roles/authelia/templates/config/configuration.yml.j2",
        ],
        ["secrets/secrets.yml", "hosts/components/checkout-sync/component.yml"],
    ],
    ids=["secrets-only", "beside-a-k8s-role", "beside-a-host-package"],
)
def test_a_secrets_rotation_sends_every_k8s_reader_through_cluster_vars(files):
    """Whatever else the range carries, every k8s reader gets the value through cluster-vars."""
    note = land_tags.plane_note(files)
    assert "cluster_vars.py write" in note
    assert "secret-readers:" not in note
    assert "this landing waits on that apply" not in note


# plane_note with the PR's range: only the keys the landing leaves stale


def test_a_rotation_that_refreshed_every_copy_owes_no_hand():
    note = land_tags.plane_note(
        ["secrets/secrets.yml"], "a1..b2", read_stale=lambda old, new, deployed: {}
    )
    assert note == ""


def test_a_rotation_names_only_the_keys_left_stale():
    stale = {"sonarr_api_key": "Bazarr's config holds a copy no deploy reaches"}
    note = land_tags.plane_note(
        ["secrets/secrets.yml"], "a1..b2", read_stale=lambda old, new, deployed: stale
    )
    assert "`sonarr_api_key`: Bazarr's config holds a copy" in note
    assert "regenerate it with `cluster_vars.py write`" not in note


def test_a_change_to_a_secrets_own_file_alone_reaches_the_note():
    stale = {"mqtt_password": "no deploy reaches its copy in Home Assistant"}
    note = land_tags.plane_note(
        ["secrets/values/mqtt_password.sops.env"],
        "a1..b2",
        read_stale=lambda old, new, deployed: stale,
    )
    assert "`mqtt_password`: no deploy reaches" in note


def test_a_range_git_cannot_read_keeps_the_blanket_note():
    note = land_tags.plane_note(["secrets/secrets.yml"], "0000000..1111111")
    assert note == land_tags.plane_note(["secrets/secrets.yml"])


# plane_note over a real range: an added key nobody reads owes nothing

# Stand-in ciphertexts: nothing here decrypts, so only whether a string changed matters.
_OLD, _NEW = "ENC[AES256_GCM,data:old,type:str]", "ENC[AES256_GCM,data:new,type:str]"


def _store(**values: str) -> str:
    return "".join(f"{k}: {v}\n" for k, v in values.items()) + "sops:\n  version: 3\n"


def _landed_note(tmp_path, before: dict, after: dict) -> str:
    """`plane_note` for a PR moving the store from `before` to `after`.

    A k8s role reads `pod_token`, whose copy in the cluster file stays at `_OLD`, and
    daniel-box's package reads `box_secret`.
    """
    repo = init_repo(tmp_path / "repo")
    readers = {
        "k8s/roles/sonarr/templates/secret.yaml.j2": "a: {{ pod_token }}\n",
        "secrets/cluster-vars.source": f"pod_token {secret_store.digest(_OLD)}\n",
        "hosts/daniel-box/package.yml": "credentials:\n  - box_secret\n",
    }
    old = commit(repo, "before", **readers, **{"secrets/secrets.yml": _store(**before)})
    new = commit(repo, "after", **{"secrets/secrets.yml": _store(**after)})
    return land_tags.plane_note(
        ["secrets/secrets.yml"],
        f"{old}..{new}",
        read_stale=functools.partial(unapplied_keys, repo=str(repo)),
        repo=str(repo),
    )


def test_a_pr_adding_only_unreferenced_keys_owes_nothing(tmp_path, capsys):
    note = _landed_note(
        tmp_path,
        {"pod_token": _OLD},
        {"pod_token": _OLD, "sports_db_reader_password": _NEW},
    )
    assert note == ""
    assert "`sports_db_reader_password`" in capsys.readouterr().out


def test_a_pr_adding_a_key_a_host_reads_still_owes_a_hand(tmp_path):
    before = {"pod_token": _OLD}
    note = _landed_note(tmp_path, before, before | {"box_secret": _NEW})
    assert "`box_secret`:" in note


@pytest.mark.parametrize(
    "changed", ["pod_token", "ui_login_password"], ids=["referenced", "unreferenced"]
)
def test_a_pr_changing_an_existing_key_still_owes_a_hand(tmp_path, changed):
    before = {"pod_token": _OLD, "ui_login_password": _OLD}
    note = _landed_note(tmp_path, before, before | {changed: _NEW})
    assert f"`{changed}`:" in note
