from lib.path_kinds import is_test_only_path, moves_the_bundle


def test_only_a_doc_no_role_ships_or_a_test_leaves_the_bundle_still():
    shipped = "k8s/roles/x/files/a.md"
    assert not moves_the_bundle(
        ["docs/a.md", "tests/test_a.py", "k8s/roles/x/CLAUDE.md"]
    )
    assert moves_the_bundle([shipped])
    assert moves_the_bundle(["docs/a.md", shipped])


def test_a_path_under_a_tests_directory_is_test_only():
    assert is_test_only_path("tests/_helpers.py")
    assert is_test_only_path("hosts/components/deploy-ui/tests/_fakes.py")


def test_a_test_module_or_conftest_beside_code_is_test_only():
    assert is_test_only_path("scripts/conftest.py")
    assert is_test_only_path("scripts/dev/test_new_thing.py")


def test_a_shipped_module_is_not_test_only():
    assert not is_test_only_path("k8s/roles/monitor-bridge/files/registry.py")
    assert not is_test_only_path("scripts/deploy_tools/testing_notes.py")
