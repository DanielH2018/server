"""Which secrets a host reads, by `consumers.tree_keys` over a fixture tree.

`tests/k8s/workloads/test_secret_consumer_census.py` covers `consumers` over the live tree.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret_consumers.py
"""

from secrets_mgmt.consumers import OUTSIDE_THE_TREE, tree_keys


# DECIDED: no test here asserts a cross-host token is not badly overdue, because overdue is runtime
# state that turns a test red with no code change. The daily audit reports it.


def test_a_rotated_qbittorrent_password_is_owed_in_qui():
    assert "qui" in OUTSIDE_THE_TREE["qbittorrent_password"]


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
