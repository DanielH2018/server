"""Tests for scripts/secrets_mgmt/stale_copies.py over a fixture git repo.

The fixture's `pod_token` is read by a k8s role, `box_token` by daniel-box's package, and
`sonarr_api_key` by a k8s role and by Bazarr's PVC. The ciphertexts are stand-ins: nothing
here decrypts, so only whether a string changed matters.

Run: uv run pytest scripts/secrets_mgmt/tests/test_stale_copies.py
"""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from lib.git_testing import commit, git, init_repo
from lib import secret_store
from secrets_mgmt.stale_copies import unapplied_keys

_OLD, _NEW = "ENC[AES256_GCM,data:old,type:str]", "ENC[AES256_GCM,data:new,type:str]"


def _store(**values: str) -> str:
    return "".join(f"{k}: {v}\n" for k, v in values.items()) + "sops:\n  version: 3\n"


def _source(**values: str) -> str:
    return "".join(f"{k} {secret_store.digest(v)}\n" for k, v in values.items())


def _rotation(tmp_path: Path, before: dict, after: dict) -> tuple[str, str, str]:
    """A repo committed at `before`, then at `after`; (repo, old sha, new sha)."""
    repo = init_repo(tmp_path / "repo")
    template = "k8s/roles/sonarr/templates/secret.yaml.j2"
    files = {
        template: "a: {{ pod_token }}\nb: {{ sonarr_api_key }}\n",
        "hosts/daniel-box/package.yml": "credentials:\n  - box_token\n",
    }
    old = commit(repo, "before", **files, **before)
    return str(repo), old, commit(repo, "after", **after)


def _keys(**values: str) -> dict:
    """The store, the cluster file's digests and daniel-box's file, all at `values`."""
    return {
        "secrets/secrets.yml": _store(**values),
        "secrets/cluster-vars.source": _source(**values),
        "secrets/hosts/daniel-box.sops.yaml": _store(box_token=values["box_token"]),
    }


def test_a_rotation_whose_every_copy_was_refreshed_leaves_nothing_stale(tmp_path):
    repo, old, new = _rotation(
        tmp_path,
        _keys(pod_token=_OLD, box_token=_OLD, sonarr_api_key=_OLD),
        _keys(pod_token=_NEW, box_token=_NEW, sonarr_api_key=_OLD),
    )
    assert unapplied_keys(old, new, repo) == {}


def test_a_stale_cluster_file_names_the_key(tmp_path):
    before = _keys(pod_token=_OLD, box_token=_OLD, sonarr_api_key=_OLD)
    after = before | {
        "secrets/secrets.yml": _store(
            pod_token=_NEW, box_token=_OLD, sonarr_api_key=_OLD
        )
    }
    repo, old, new = _rotation(tmp_path, before, after)
    assert unapplied_keys(old, new, repo) == {
        "pod_token": "the cluster file's copy is stale (`cluster_vars.py write`)"
    }


def test_an_unsynced_host_file_names_the_host(tmp_path):
    before = _keys(pod_token=_OLD, box_token=_OLD, sonarr_api_key=_OLD)
    after = _keys(pod_token=_OLD, box_token=_NEW, sonarr_api_key=_OLD) | {
        "secrets/hosts/daniel-box.sops.yaml": _store(box_token=_OLD)
    }
    repo, old, new = _rotation(tmp_path, before, after)
    assert unapplied_keys(old, new, repo) == {
        "box_token": "daniel-box's host file is not synced "
        "(`host_secrets.py sync daniel-box`)"
    }


def test_a_host_listing_the_component_without_declaring_the_key_is_no_reader(tmp_path):
    shared = {
        "hosts/daniel-server/package.yml": "components:\n  - agent\n",
        "hosts/components/agent/component.yml": "description: names no key\n",
        "hosts/components/agent/templates/run.j2": "# box_token is daniel-box's\n",
    }
    keys = {"pod_token": _OLD, "sonarr_api_key": _OLD}
    repo, old, new = _rotation(
        tmp_path, _keys(**keys, box_token=_OLD) | shared, _keys(**keys, box_token=_NEW)
    )
    assert unapplied_keys(old, new, repo) == {}


def test_a_key_a_role_names_only_in_a_comment_leaves_nothing_stale(tmp_path):
    comment = {"k8s/roles/authelia/templates/users.yml.j2": "# not login_password\n"}
    keys = {"pod_token": _OLD, "box_token": _OLD, "sonarr_api_key": _OLD}

    def at(value: str) -> dict:
        return _keys(**keys) | {
            "secrets/secrets.yml": _store(**keys, login_password=value)
        }

    repo, old, new = _rotation(tmp_path, at(_OLD) | comment, at(_NEW))
    assert unapplied_keys(old, new, repo) == {}


def test_a_key_with_a_copy_outside_the_tree_is_stale_however_fresh_the_rest(tmp_path):
    repo, old, new = _rotation(
        tmp_path,
        _keys(pod_token=_OLD, box_token=_OLD, sonarr_api_key=_OLD),
        _keys(pod_token=_OLD, box_token=_OLD, sonarr_api_key=_NEW),
    )
    assert unapplied_keys(old, new, repo) == {
        "sonarr_api_key": "no deploy reaches its copy in Bazarr's config on the "
        "bazarr-config PVC and Prowlarr's Sonarr application"
    }


@pytest.mark.parametrize(
    "name",
    [
        "crowdsec_k8s_agent_password",
        "crowdsec_k8s_bouncer_api_key",
        "lidarr_api_key",
        "livesync_db_password",
        "livesync_sync_token",
        "mqtt_password",
        "nut_ha_password",
        "prowlarr_api_key",
        "qbittorrent_password",
        "scrutiny_influxdb_admin_password",
        "scrutiny_influxdb_token",
    ],
)
def test_a_key_an_app_stores_itself_is_stale_with_its_cluster_file_fresh(
    tmp_path, name
):
    repo = init_repo(tmp_path / "repo")
    reader = {"k8s/roles/app/templates/secret.yaml.j2": "a: {{ " + name + " }}\n"}

    def at(value: str) -> dict:
        return {
            "secrets/secrets.yml": _store(**{name: value}),
            "secrets/cluster-vars.source": _source(**{name: value}),
        }

    old = commit(repo, "before", **reader, **at(_OLD))
    new = commit(repo, "after", **at(_NEW))
    assert unapplied_keys(old, new, str(repo))[name].startswith(
        "no deploy reaches its copy in "
    )


def test_a_key_no_file_reads_is_stale(tmp_path):
    keys = {"pod_token": _OLD, "box_token": _OLD, "sonarr_api_key": _OLD}
    repo, old, new = _rotation(
        tmp_path, _keys(**keys), _keys(**keys, ui_login_password=_NEW)
    )
    assert list(unapplied_keys(old, new, repo)) == ["ui_login_password"]


@pytest.mark.parametrize(
    "reader, why",
    [
        (
            {"k8s/roles/late/templates/secret.yaml.j2": "t: {{ late_token }}\n"},
            "the cluster file's copy is stale (`cluster_vars.py write`)",
        ),
        (
            {"hosts/daniel-server/package.yml": "credentials:\n  - late_token\n"},
            "daniel-server's host file is not synced "
            "(`host_secrets.py sync daniel-server`)",
        ),
    ],
    ids=["k8s", "host"],
)
def test_a_reader_the_rotation_added_counts_with_the_working_tree_at_old(
    tmp_path, reader, why
):
    keys = {"pod_token": _OLD, "box_token": _OLD, "sonarr_api_key": _OLD}
    before = _keys(**keys, late_token=_OLD)
    after = before | {"secrets/secrets.yml": _store(**keys, late_token=_NEW), **reader}
    repo, old, new = _rotation(tmp_path, before, after)
    git(repo, "checkout", "-q", old)
    assert unapplied_keys(old, new, repo) == {"late_token": why}


def _value_file(name: str, ciphertext: str) -> dict:
    return {f"secrets/values/{name}.sops.env": f"{name}={ciphertext}\n"}


def _whole_file(name: str, ciphertext: str) -> dict:
    text = json.dumps({"data": ciphertext, "sops": {}})
    return {f"secrets/values/{name}.sops.bin": text}


in_either_format = pytest.mark.parametrize("value_file", [_value_file, _whole_file])


def _moved(tmp_path: Path, value_file: Callable) -> tuple[str, str, str]:
    """A repo whose second commit moves every key into its own file, at new ciphertext."""
    keys = {
        "pod_token": _OLD,
        "box_token": _OLD,
        "sonarr_api_key": _OLD,
        "unread_token": _OLD,
    }
    after = {
        "secrets/secrets.yml": _store(),
        "secrets/cluster-vars.source": "",
        "secrets/hosts/daniel-box.sops.yaml": None,
    }
    for name in keys:
        after |= value_file(name, _NEW)
    return _rotation(tmp_path, _keys(**keys), after)


@in_either_format
def test_moving_keys_into_their_own_files_rotates_nothing(tmp_path, value_file):
    repo, old, new = _moved(tmp_path, value_file)
    assert unapplied_keys(old, new, repo) == {}


@in_either_format
def test_a_value_changed_after_its_move_owes_what_no_deploy_reaches(
    tmp_path, value_file
):
    repo, old, _moved_at = _moved(tmp_path, value_file)
    rotated = "ENC[AES256_GCM,data:newer,type:str]"
    files = {}
    for name in ("pod_token", "sonarr_api_key"):
        files |= value_file(name, rotated)
    head = commit(Path(repo), "rotate", **files)
    assert unapplied_keys(old, head, repo) == {
        "sonarr_api_key": "no deploy reaches its copy in Bazarr's config on the "
        "bazarr-config PVC and Prowlarr's Sonarr application"
    }


def test_a_reader_only_the_merge_commit_holds_counts(tmp_path):
    keys = {"pod_token": _OLD, "box_token": _OLD, "sonarr_api_key": _OLD}
    before = _keys(**keys, late_token=_OLD)
    after = before | {"secrets/secrets.yml": _store(**keys, late_token=_NEW)}
    repo, old, head = _rotation(tmp_path, before, after)
    merged = commit(
        Path(repo),
        "merge with a PR that added a reader",
        **{"k8s/roles/late/templates/secret.yaml.j2": "t: {{ late_token }}\n"},
    )
    assert unapplied_keys(old, head, repo, deployed=merged) == {
        "late_token": "the cluster file's copy is stale (`cluster_vars.py write`)"
    }


def test_another_prs_resync_of_the_host_file_does_not_count_as_this_prs(tmp_path):
    keys = {"pod_token": _OLD, "sonarr_api_key": _OLD}
    before = _keys(**keys, box_token=_OLD)
    after = before | {"secrets/secrets.yml": _store(**keys, box_token=_NEW)}
    repo, old, head = _rotation(tmp_path, before, after)
    resync = "ENC[AES256_GCM,data:old-resealed,type:str]"
    merged = commit(
        Path(repo),
        "merge with a PR that re-synced daniel-box from the old value",
        **{"secrets/hosts/daniel-box.sops.yaml": _store(box_token=resync)},
    )
    assert unapplied_keys(old, head, repo, deployed=merged) == {
        "box_token": "daniel-box's host file is not synced "
        "(`host_secrets.py sync daniel-box`)"
    }
