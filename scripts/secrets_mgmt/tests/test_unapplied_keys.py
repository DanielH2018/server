"""`consumers.unapplied_keys` over a fixture git repo: which rotations a deploy cannot finish.

The fixture's `pod_token` is read by a k8s role, `box_token` by daniel-box's package, and
`sonarr_api_key` by a k8s role and by Maintainerr's database. `login_password` has no reader. The
ciphertexts are stand-ins: nothing here decrypts, so only whether a string changed matters.

Run: uv run pytest scripts/secrets_mgmt/tests/test_unapplied_keys.py
"""

import json

import pytest

from lib import secret_store
from lib.git_testing import commit, init_repo
from lib.repo_paths import REPO
from secrets_mgmt.consumers import OUTSIDE_THE_TREE, unapplied_keys

NAMES = ("pod_token", "box_token", "sonarr_api_key", "login_password")
NO_READER = "no file in the tree reads it, so whatever holds it is outside it"
IN_MAINTAINERR = "no deploy reaches its copy in Maintainerr's Sonarr connection"


def _env(name: str, value: str) -> dict:
    return {f"secrets/values/{name}.sops.env": f"{name}=ENC[{value}]\n"}


def _bin(name: str, value: str) -> dict:
    text = json.dumps({"data": f"ENC[{value}]", "sops": {}})
    return {f"secrets/values/{name}.sops.bin": text}


@pytest.fixture(params=[_env, _bin], ids=["dotenv", "binary"])
def form(request):
    return request.param


@pytest.fixture
def base(tmp_path, form):
    """(repo, sha): the fixture's readers and every secret, committed once."""
    repo = init_repo(tmp_path / "repo")
    template = "k8s/roles/sonarr/templates/secret.yaml.j2"
    files = {
        template: "a: {{ pod_token }}\nb: {{ sonarr_api_key }}\n",
        "hosts/daniel-box/package.yml": "credentials:\n  - box_token\n",
    }
    for name in NAMES:
        files |= form(name, "old")
    return repo, commit(repo, "before", **files)


@pytest.mark.parametrize(
    ("rotated", "owed"),
    [
        (("pod_token", "box_token"), {}),
        (("sonarr_api_key",), {"sonarr_api_key": IN_MAINTAINERR}),
        (("login_password",), {"login_password": NO_READER}),
    ],
    ids=["readers-in-the-tree", "a-copy-in-an-app", "no-reader"],
)
def test_a_rotation_owes_a_step_only_where_no_deploy_reaches(base, form, rotated, owed):
    repo, old = base
    files = {}
    for name in rotated:
        files |= form(name, "new")
    new = commit(repo, "rotate", **files)
    assert unapplied_keys(old, new, new, repo) == owed


def test_a_file_written_again_with_its_value_unchanged_is_no_rotation(tmp_path):
    repo = init_repo(tmp_path / "repo")
    [(path, text)] = _env("login_password", "old").items()
    old = commit(repo, "before", **{path: text + "sops_version=3.13.3\n"})
    new = commit(repo, "after", **{path: text + "sops_version=3.14.0\n"})
    assert unapplied_keys(old, new, new, repo) == {}


def test_a_new_secret_is_owed_only_when_an_app_holds_it_too(base, form):
    repo, old = base
    new = commit(repo, "add", **form("new_login", "x"), **form("mqtt_password", "x"))
    assert unapplied_keys(old, new, new, repo) == {
        "mqtt_password": "no deploy reaches its copy in Home Assistant's MQTT integration"
    }


def test_a_password_owes_a_step_until_its_digest_changes_with_it(tmp_path, form):
    repo = init_repo(tmp_path / "repo")
    old = commit(repo, "before", **form("login", "a"), **form("login_argon2", "a"))
    half = commit(repo, "password only", **form("login", "b"))
    whole = commit(repo, "and its digest", **form("login_argon2", "b"))
    assert unapplied_keys(old, half, half, repo) == {
        "login": "login_argon2 did not change, so Authelia keeps the old password"
    }
    assert "login" not in unapplied_keys(old, whole, whole, repo)


def test_the_readers_are_read_from_the_commit_that_deploys(base, form):
    repo, old = base
    head = commit(repo, "rotate", **form("login_password", "new"))
    reader = {"k8s/roles/late/templates/secret.yaml.j2": "t: {{ login_password }}\n"}
    merged = commit(repo, "merge with a PR that added a reader", **reader)
    assert unapplied_keys(old, head, head, repo) == {"login_password": NO_READER}
    assert unapplied_keys(old, head, merged, repo) == {}


def test_every_key_held_outside_the_tree_is_a_secret_the_runbook_names():
    """The landing's note sends the operator to the runbook for each one's step."""
    assert OUTSIDE_THE_TREE.keys() <= set(secret_store.names())
    runbook = (REPO / "docs/deploy/secret-rotation.md").read_text()
    assert [name for name in OUTSIDE_THE_TREE if f"`{name}`" not in runbook] == []
