"""Tests for `tree_consumers` in scripts/secrets_mgmt/consumers.py, over fixture trees.

`tests/k8s/workloads/test_secret_consumer_census.py` covers it over the live tree.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_consumers.py
"""

from pathlib import Path

from secrets_mgmt.consumers import tree_consumers, tree_keys


# DECIDED: no test here asserts a cross-host token is not badly overdue. One did, and on
# 2026-10-25 the calendar turned master and two unrelated PRs red in the same minute with no
# code change. Overdue is runtime state: CheckFailed pages the daily audit for any
# overdue token, cross-host ones included, and `cmd_audit --check` deliberately ignores it.
# `test_no_test_file_reads_the_live_clock` refuses the bare `today()` call it was built on.


_FIXTURE_SECRET = "fixture_issue_4983_api_key"


def _repo_with_two_k8s_consumers(tmp_path: Path) -> str:
    """A repo whose secret is rendered by the k8s roles `bento-pdf` and `sonarr`."""
    for role in ("bento-pdf", "sonarr"):
        template = tmp_path / "k8s/roles" / role / "templates/secret.yaml.j2"
        template.parent.mkdir(parents=True)
        template.write_text(f"apiKey: {{{{ {_FIXTURE_SECRET} }}}}\n")
    return str(tmp_path)


def test_a_role_reading_only_a_longer_key_is_no_consumer(tmp_path):
    builder = tmp_path / "k8s/roles/mosquitto/builder.py"
    builder.parent.mkdir(parents=True)
    builder.write_text('digest = vars["mqtt_agent_password_hash"]\n')
    template = tmp_path / "k8s/roles/bridge/templates/secret.yaml.j2"
    template.parent.mkdir(parents=True)
    template.write_text("password: {{ mqtt_agent_password }}\n")

    assert tree_consumers("mqtt_agent_password", repo=str(tmp_path)) == {
        "bridge": "k8s"
    }


def test_a_bytecode_cache_left_by_a_deleted_role_is_no_consumer(tmp_path):
    """CI restores `__pycache__` from older runs, so a retired role's compiled tests can reappear."""
    repo = _repo_with_two_k8s_consumers(tmp_path)
    stale = (
        tmp_path / "k8s/roles/janitorr/tests/__pycache__/test_verify.cpython-315.pyc"
    )
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"\x00\x0d\r\n" + _FIXTURE_SECRET.encode())

    assert tree_consumers(_FIXTURE_SECRET, repo=repo) == {
        "bento-pdf": "k8s",
        "sonarr": "k8s",
    }


def test_a_host_reads_an_outputs_keys_unless_its_condition_is_false(tmp_path):
    component = tmp_path / "hosts/components/uplink"
    (component / "defaults").mkdir(parents=True)
    (component / "defaults/main.yml").write_text('wifi_link: ""\n')
    (component / "component.yml").write_text(
        "outputs:\n"
        '  - {keys: [wifi_password], when: "wifi_link | length > 0"}\n'
        '  - {keys: [unknown_token], when: "no_such_variable | length > 0"}\n'
    )
    for host, host_vars in (("wired", ""), ("wireless", "wifi_link: wlan0\n")):
        directory = tmp_path / "hosts" / host
        directory.mkdir()
        (directory / "package.yml").write_text("components: [uplink]\n")
        (directory / "vars.yml").write_text(host_vars)

    assert tree_keys(tmp_path, "wired") == {"unknown_token"}
    assert tree_keys(tmp_path, "wireless") == {"unknown_token", "wifi_password"}
