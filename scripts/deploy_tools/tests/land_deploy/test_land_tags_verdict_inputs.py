#!/usr/bin/env python3
"""What `land.sh` asks `land_tags` BEYOND the tag list, to reach a verdict.

Two questions:

* `service_tags_at` -- which tags exist AT A REF. Asked of a checkout, a role the
  PR itself registers reads as UNREGISTERED, which is what a role nobody registered reads as
  too, so the landing prints the expensive remedy for work one `--tags` run does.
* `plane_note` on a rotation -- which changed secrets have a copy no deploy reaches.

Its own module rather than test_land_tags.py: that file pins the DERIVATION against a fixture
and patches `declared_tags` away, while these read real git and the real remediation text.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_tags_verdict_inputs.py
"""

import subprocess
from pathlib import Path

import pytest


from deploy_tools.land_lib import land_tags
from lib import secret_store
from lib.git_testing import commit, git_out, init_repo
from lib.repo_paths import REPO
from lib.role_paths import VALUES_PATH
from deploy_tools.land_lib import tools

# A retired role is DELETED and the same PR names its tag here, as a RENAME does for its old tag; an
# entry lasts one PR.
# Keep it hand-written: deriving it as `at_head - in_tree` would make the census assert `lost <=
# lost`.
RETIRED_TAGS: frozenset[str] = frozenset({"bazarr"})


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


# plane_note: which rotated secrets a deploy cannot finish


@pytest.fixture
def rotation(tmp_path):
    """`rotation(*names)`: (repo, the PR's files, its range) after one commit rotated `names`.

    A k8s role reads `pod_token` and `sonarr_api_key`, daniel-box's package reads `box_token`,
    and nothing reads `ui_login`. The ciphertexts are stand-ins.
    """
    repo = init_repo(tmp_path / "repo")

    def sealed(value: str, *names: str) -> dict[str, str]:
        return {
            f"{VALUES_PATH}{name}{secret_store.SUFFIX}": f"{name}=ENC[{value}]\n"
            for name in names
        }

    readers = {
        "k8s/roles/sonarr/templates/secret.yaml.j2": "{{ pod_token }} {{ sonarr_api_key }}\n",
        "hosts/daniel-box/package.yml": "credentials:\n  - box_token\n",
    }
    held = sealed("old", "pod_token", "sonarr_api_key", "box_token", "ui_login")
    old = commit(repo, "before", **readers, **held)

    def rotate(*names: str) -> tuple[Path, list[str], str]:
        files = sealed("new", *names)
        return repo, list(files), f"{old}..{commit(repo, 'after', **files)}"

    return rotate


def test_a_rotation_every_reader_gets_from_the_deploy_owes_no_hand(rotation):
    repo, files, range_ = rotation("pod_token", "box_token")
    assert land_tags.plane_note(files, range_, repo=repo) == ""


def test_a_rotation_names_only_the_secrets_no_deploy_reaches(rotation):
    repo, files, range_ = rotation("pod_token", "sonarr_api_key", "ui_login")
    note = land_tags.plane_note(files, range_, repo=repo)
    assert (
        "`sonarr_api_key`: no deploy reaches its copy in Maintainerr's Sonarr" in note
    )
    assert "`ui_login`: no file in the tree reads it" in note
    assert "docs/deploy/secret-rotation.md" in note
    assert "pod_token" not in note


@pytest.mark.parametrize("range_", ["", "0000000..1111111"], ids=["none", "unreadable"])
def test_without_a_range_git_can_read_every_touched_secret_is_named(rotation, range_):
    repo, files, _ = rotation("pod_token")
    note = land_tags.plane_note(files, range_, repo=repo)
    assert "`pod_token`: not compared with the value before it" in note
