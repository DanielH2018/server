"""`k8s_lookups.k8s_lookup_map`: the k8s roles that `lookup()` another role's file.

authelia and traefik embed crowdsec's allowlists. The secret census reads this map.

Run: uv run pytest scripts/lib/tests/k8s/test_k8s_lookups.py
"""

from lib.k8s_lookups import k8s_lookup_map
from lib.repo_paths import REPO

CHECK_TABLE = "k8s/roles/monitor-bridge/files/check_table.py"


def test_the_map_names_the_live_readers_and_no_unread_file():
    lookups = k8s_lookup_map(REPO)
    assert lookups["k8s/roles/crowdsec/files/crowdsec-whitelist.yaml"] == {
        "authelia",
        "traefik",
    }
    assert CHECK_TABLE not in lookups


def test_a_reader_is_found_in_a_fixture_tree(tmp_path):
    """The derivation reads the tree it is given, so a reader written tomorrow is found."""
    k8s = tmp_path / "k8s" / "roles"
    (k8s / "owner" / "files").mkdir(parents=True)
    (k8s / "reader" / "templates").mkdir(parents=True)
    (k8s / "reader" / "templates" / "x.yaml.j2").write_text(
        "data: {{ lookup('file', role_file('files/a.txt', role='owner')) }}\n"
        "# k8s/roles/owner/files/b.txt is named in prose only\n"
    )
    assert k8s_lookup_map(tmp_path) == {"k8s/roles/owner/files/a.txt": {"reader"}}


def test_a_lookup_with_keyword_arguments_is_a_reader(tmp_path):
    """A keyword argument after the path still names the file."""
    reader = tmp_path / "k8s" / "roles" / "reader" / "templates"
    reader.mkdir(parents=True)
    (reader / "x.yaml.j2").write_text(
        "data: {{ lookup('file', role_file('defaults/main.yml', role='flux'),"
        " rstrip=False) }}\n"
    )
    assert k8s_lookup_map(tmp_path) == {"k8s/roles/flux/defaults/main.yml": {"reader"}}


def test_a_builder_that_reads_another_roles_file_is_a_reader(tmp_path):
    reader = tmp_path / "k8s" / "roles" / "reader"
    reader.mkdir(parents=True)
    (reader / "builder.py").write_text(
        "def manifests(ctx):\n"
        '    one = role_file(ctx, "files/a.txt", role="owner")\n'
        "    two = role_file(\n"
        "        ctx,\n"
        '        "files/b.txt",\n'
        '        role="owner",\n'
        "    )\n"
        '    three = role_scripts(ctx, "files/c.py", role="owner")\n'
    )
    assert k8s_lookup_map(tmp_path) == {
        "k8s/roles/owner/files/a.txt": {"reader"},
        "k8s/roles/owner/files/b.txt": {"reader"},
        "k8s/roles/owner/files/c.py": {"reader"},
    }


def test_a_builder_part_that_reads_another_roles_file_is_a_reader(tmp_path):
    reader = tmp_path / "k8s" / "roles" / "reader"
    (reader / "builder_lib").mkdir(parents=True)
    (reader / "builder.py").write_text("def manifests(ctx):\n    return {}\n")
    (reader / "builder_lib" / "part.py").write_text(
        'def part(ctx):\n    return role_file(ctx, "files/a.txt", role="owner")\n'
    )
    assert k8s_lookup_map(tmp_path) == {"k8s/roles/owner/files/a.txt": {"reader"}}
