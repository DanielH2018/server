"""`secret.py set`, `check` and `move`, over the real `sops` and throwaway keys.

Every case runs against the fixture repository of `_secret_tree.py`. No case reads the real
`secrets/`, and no case prints a value.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret.py
"""

import io
import subprocess

import pytest
import yaml

from _secret_tree import VALUES, make_secret_tree
from lib import secret_store, yaml_fast
from lib.git_testing import git
from lib.json_types import as_list, as_object
from renderer.renderer_lib.environment import RenderError
from secrets_mgmt import secret
from secrets_mgmt.cluster_vars import decrypt
from secrets_mgmt.cluster_vars_check import file_recipients
from secrets_mgmt.git_dates import RENAMED_FROM
from secrets_mgmt.host_secrets import check as host_check


@pytest.fixture
def fixture(tmp_path):
    return make_secret_tree(tmp_path)


def _run(fixture, monkeypatch, *argv: str, stdin: str = "") -> int:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return secret.main(
        list(argv), fixture.tree, fixture.render, fixture.tools(), fixture.run
    )


def _file(fixture, name: str):
    return secret_store.value_file(name, fixture.tree.secrets_dir)


def _keys_of(fixture, name: str) -> set[str]:
    path = _file(fixture, name)
    text = secret_store.dotenv_form(path.read_text(), path.name)
    held = file_recipients(text, dotenv=True)
    return {owner for owner, public in fixture.public.items() if public in held}


def _plain(fixture, name: str) -> str:
    return fixture.decrypt(_file(fixture, name)).removeprefix(f"{name}=")


def _bytes(fixture, name: str) -> bytes:
    """What Flux gets from `name`'s file, with no newline translated."""
    argv = ["sops", "decrypt", str(_file(fixture, name))]
    return fixture.run(argv, capture_output=True, check=True).stdout


def _add_credential(fixture, host: str, name: str) -> None:
    """Make `host`'s package read `name`."""
    package = fixture.tree.root / "hosts" / host / "package.yml"
    spec = as_object(yaml_fast.safe_load(package.read_text()), "package.yml")
    spec["credentials"] = [*as_list(spec["credentials"], "credentials"), name]
    package.write_text(yaml.safe_dump(spec))


def _recorded_dates(fixture) -> dict[str, str]:
    """Each registry row's `last_rotated`."""
    text = (fixture.tree.secrets_dir / "secret_rotation.yml").read_text()
    registry = as_object(yaml_fast.safe_load(text), "secret_rotation.yml")
    entries = as_object(registry["entries"], "entries")
    return {n: str(as_object(r, n)["last_rotated"]) for n, r in entries.items()}


@pytest.mark.parametrize(
    ("name", "packages", "owners"),
    [
        ("new_token", [], {"recovery", "daniel-box", "cluster"}),
        (
            "new_host_token",
            ["daniel-server"],
            {"recovery", "daniel-box", "daniel-server"},
        ),
        ("new_ui_login", [], {"recovery", "daniel-box"}),
    ],
    ids=["cluster", "one-host", "no-reader"],
)
def test_set_encrypts_to_exactly_the_readers_the_tree_names(
    fixture, monkeypatch, capsys, name, packages, owners
):
    if "cluster" in owners:
        fixture.referenced.add(name)
    for host in packages:
        _add_credential(fixture, host, name)

    assert _run(fixture, monkeypatch, "set", name, stdin="s3cretzq\n") == 0

    assert _keys_of(fixture, name) == owners
    assert _plain(fixture, name) == "s3cretzq\n"
    out = capsys.readouterr()
    assert "s3cretzq" not in out.out + out.err
    assert "readers: " in out.out
    assert _run(fixture, monkeypatch, "check") == 0


@pytest.mark.parametrize(
    "value",
    [
        "a#b=c",
        " spaced out ",
        '"quoted"',
        "back\\slash",
        "uni é",
        "#leading",
        "a\n\n# b",
    ],
)
def test_a_value_set_for_a_host_reads_back_as_it_was_given(fixture, monkeypatch, value):
    assert _run(fixture, monkeypatch, "set", "new_ui_login", stdin=value) == 0
    path = _file(fixture, "new_ui_login")
    assert decrypt(fixture.tree, path, fixture.run) == {"new_ui_login": value}


# What no substitution can carry: line breaks, a literal `\n`, and digits alone.
BLOCK = "-----BEGIN FIXTURE-----\nab\\ncd\r\n\n-----END FIXTURE-----\n"


@pytest.mark.parametrize("value", [BLOCK, "0123", "9007199254740993", '{"a": "$b"}'])
def test_a_value_a_secret_takes_whole_reads_back_byte_for_byte(
    fixture, monkeypatch, value
):
    fixture.whole.add("new_key")
    assert _run(fixture, monkeypatch, "set", "new_key", stdin=value) == 0
    assert _file(fixture, "new_key").name == "new_key.sops.bin"
    assert _bytes(fixture, "new_key") == value.encode()
    assert _keys_of(fixture, "new_key") == {"recovery", "daniel-box", "cluster"}
    assert _run(fixture, monkeypatch, "check") == 0


def test_a_secret_whose_use_changed_is_flagged_until_set_rewrites_it(
    fixture, monkeypatch, capsys
):
    fixture.referenced.add("new_key")
    assert _run(fixture, monkeypatch, "set", "new_key", stdin="x") == 0
    fixture.referenced.remove("new_key")
    fixture.whole.add("new_key")
    assert _run(fixture, monkeypatch, "check") == 1
    assert "the tree reads it as new_key.sops.bin" in capsys.readouterr().err
    assert _run(fixture, monkeypatch, "set", "new_key", stdin="x") == 0
    assert _run(fixture, monkeypatch, "check") == 0
    names = {p.name for p in _file(fixture, "new_key").parent.iterdir()}
    assert names == {"new_key.sops.bin"}


@pytest.mark.parametrize("reader", ["placeholder", "daniel-server"])
def test_a_whole_secret_that_something_else_reads_too_is_refused(
    fixture, monkeypatch, capsys, reader
):
    fixture.whole.add("new_key")
    if reader == "placeholder":
        fixture.referenced.add("new_key")
    else:
        _add_credential(fixture, reader, "new_key")
    before = fixture.snapshot()
    assert _run(fixture, monkeypatch, "set", "new_key", stdin="x") == 1
    assert f"{reader}, which cannot read a .sops.bin file" in capsys.readouterr().err
    assert fixture.snapshot() == before


def _render_failing_until_named(fixture, name: str, message: str):
    def render():
        if name not in secret_store.names(fixture.tree.secrets_dir):
            raise RenderError(message)
        return fixture.render()

    return render


@pytest.mark.parametrize(
    "message",
    [
        "app/builder.py `manifests`: UndefinedError: 'new_user' is undefined",
        "app/builder.py `manifests`: KeyError: 'new_user'",
        "app: render_secrets[0] (`app-env`) maps fields to ['new_user'], which are not "
        "SOPS keys",
    ],
    ids=["jinja", "builder", "render-secrets"],
)
def test_set_works_while_another_new_secret_the_render_names_is_still_missing(
    fixture, message
):
    fixture.referenced.add("new_password")
    render = _render_failing_until_named(fixture, "new_user", message)
    secret.set_value(fixture.tree, "new_password", "pw", render, fixture.run)
    assert secret_store.value_names(fixture.tree.secrets_dir) == {"new_password"}


def test_set_refuses_on_a_render_failure_that_names_no_secret(fixture):
    render = _render_failing_until_named(fixture, "new_user", "app: bad template")
    before = fixture.snapshot()
    with pytest.raises(secret.Refused, match="bad template"):
        secret.set_value(fixture.tree, "new_password", "pw", render, fixture.run)
    assert fixture.snapshot() == before


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("host_token", "x", "secrets.yml holds it"),
        ("new_token", "one\ntwo", "holds a newline"),
        ("new_ui_login", "one\r\ntwo", "holds a carriage return"),
        ("new_ui_login", "a\\nb", "backslash followed by `n`"),
        ("new_ui_login", "", "empty"),
        ("new_token", 'say "hi"', "holds a double quote"),
        ("new_token", "a{{b", "holds the run `{{`"),
        ("new_user_argon2", "$argon2id$short", "not an argon2id digest"),
        ("bad-name", "x", "is not a secret's name"),
    ],
)
def test_set_refuses_what_cannot_be_written_and_leaves_no_file(
    fixture, monkeypatch, capsys, name, value, message
):
    # fact: k8s/roles/authelia/CLAUDE.md#The `claude-ui` user: rotate a password and its digest together, because a bad digest locks every user out
    fixture.referenced.update({"new_token", "new_user_argon2"})
    before = fixture.snapshot()
    assert _run(fixture, monkeypatch, "set", name, stdin=value) == 1
    assert message in capsys.readouterr().err
    assert fixture.snapshot() == before


def test_a_refused_set_of_an_existing_file_keeps_the_old_one(fixture, monkeypatch):
    fixture.referenced.add("new_token")
    assert _run(fixture, monkeypatch, "set", "new_token", stdin="first") == 0
    before = fixture.snapshot()
    assert _run(fixture, monkeypatch, "set", "new_token", stdin='"') == 1
    assert fixture.snapshot() == before


def _reencrypt(fixture, name: str, line: str, *owners: str) -> None:
    _file(fixture, name).write_text(
        fixture.run(
            [
                "sops",
                "encrypt",
                "--age",
                ",".join(fixture.public[o] for o in owners),
                "--input-type",
                "dotenv",
                "--output-type",
                "dotenv",
                "/dev/stdin",
            ],
            input=line,
            capture_output=True,
            text=True,
            check=True,
            cwd=fixture.tree.root.parent,
        ).stdout
    )


@pytest.mark.parametrize(
    ("line", "owners", "message"),
    [
        ("new_token=x\n", ["recovery", "daniel-box"], "1 missing and 0 not"),
        (
            "new_token=x\n",
            ["recovery", "daniel-box", "cluster", "daniel-server"],
            "0 missing and 1 not",
        ),
        (
            "new_token=x\nother=y\n",
            ["recovery", "daniel-box", "cluster"],
            "not exactly `new_token`",
        ),
    ],
    ids=["a-reader-missing", "a-key-too-many", "two-keys"],
)
def test_check_flags_a_file_its_readers_cannot_take(
    fixture, monkeypatch, capsys, line, owners, message
):
    fixture.referenced.add("new_token")
    _file(fixture, "new_token").parent.mkdir()
    _reencrypt(fixture, "new_token", line, *owners)
    assert _run(fixture, monkeypatch, "check") == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('{"data": "plaintext", "sops": {}}', "new_key is not SOPS ciphertext"),
        ("[]", "is not a JSON object"),
        ("new_key=x", "is not a JSON object"),
    ],
)
def test_check_flags_a_whole_file_that_holds_no_ciphertext(
    fixture, monkeypatch, capsys, text, message
):
    fixture.whole.add("new_key")
    _file(fixture, "new_key").parent.mkdir()
    secret_store.whole_file("new_key", fixture.tree.secrets_dir).write_text(text)
    assert _run(fixture, monkeypatch, "check") == 1
    assert message in capsys.readouterr().err


def test_check_flags_a_plaintext_value_and_a_name_in_both_places(
    fixture, monkeypatch, capsys
):
    _file(fixture, "host_token").parent.mkdir()
    _file(fixture, "host_token").write_text("host_token=plaintext\n")
    assert _run(fixture, monkeypatch, "check") == 1
    err = capsys.readouterr().err
    assert "host_token is not SOPS ciphertext" in err
    assert "in secrets.yml and in secrets/values/" in err


def test_check_reports_an_undefined_name_and_writes_no_stand_in(
    fixture, monkeypatch, capsys
):
    """A stand-in would let the render pass, and `check` would report clean."""
    assert _run(fixture, monkeypatch, "set", "new_ui_login", stdin="x") == 0
    fixture.referenced.add("never_set")
    before = fixture.snapshot()
    assert _run(fixture, monkeypatch, "check") == 1
    assert "'never_set' is undefined, so no reader is known" in capsys.readouterr().err
    assert fixture.snapshot() == before


def test_check_with_no_value_file_renders_nothing(fixture):
    def render():
        raise AssertionError("check rendered the cluster with no file to judge")

    assert secret.check(fixture.tree, render) == []


MOVED = ("cluster_token", "shared_token", "host_token", "number_pin")


def test_move_leaves_one_copy_that_reads_back_the_same(fixture, monkeypatch, capsys):
    tree = fixture.tree
    kept = secret_store.parse(tree.secrets.read_text())["box_token"]
    assert _run(fixture, monkeypatch, "move", *MOVED) == 0
    fixture.commit("moved")

    for name in MOVED:
        assert _plain(fixture, name) == f"{VALUES[name]}\n"
    assert secret_store.parse(tree.secrets.read_text()) == {"box_token": kept}
    assert fixture.decrypt(tree.cluster_file) == ""
    assert not secret_store.parse(tree.source.read_text().replace(" ", ": "))
    # daniel-server's every key moved, so its file is gone; daniel-box's is untouched.
    assert sorted(p.name for p in (tree.secrets_dir / "hosts").iterdir()) == [
        "daniel-box.sops.yaml"
    ]
    assert _keys_of(fixture, "shared_token") == {
        "recovery",
        "daniel-box",
        "cluster",
        "daniel-server",
    }
    dates = _recorded_dates(fixture)
    assert dates["box_token"] == "2000-01-01"
    assert all(dates[name] != "2000-01-01" for name in MOVED)
    assert host_check(tree.root, fixture.tools()) == []
    out = capsys.readouterr().out
    assert (
        "shared_token   moved, reads back the same   readers: cluster, daniel-server"
        in out
    )
    assert not [v for v in VALUES.values() if str(v) in out]


def test_a_whole_secret_moves_byte_for_byte(tmp_path, monkeypatch, capsys):
    fixture = make_secret_tree(tmp_path, VALUES | {"block": BLOCK, "pin": 123456789012})
    fixture.whole |= {"block", "pin"}
    assert _run(fixture, monkeypatch, "move", "block", "pin") == 0
    assert _bytes(fixture, "block") == BLOCK.encode()
    assert _bytes(fixture, "pin") == b"123456789012"
    assert secret_store.whole_names(fixture.tree.secrets_dir) == {"block", "pin"}
    assert secret_store.parse(fixture.tree.secrets.read_text()).keys() == VALUES.keys()
    assert "BEGIN" not in capsys.readouterr().out
    assert _run(fixture, monkeypatch, "check") == 0


def test_a_renamed_secret_moves_and_keeps_its_recorded_date(fixture, monkeypatch):
    """Git dates no key past its rename, so the registry's date is the one on record."""
    monkeypatch.setitem(RENAMED_FROM, "host_token", "old_token")
    store = fixture.tree.secrets
    renamed = store.read_text()
    store.write_text(renamed.replace("host_token:", "old_token:"))
    git(fixture.tree.root, "commit", "-a", "--amend", "--no-edit")
    store.write_text(renamed)
    fixture.commit("renamed")
    assert _run(fixture, monkeypatch, "move", "host_token") == 0
    assert _plain(fixture, "host_token") == f"{VALUES['host_token']}\n"
    assert _recorded_dates(fixture)["host_token"] == "2000-01-01"


def test_a_move_that_fails_part_way_leaves_every_file_as_it_was(
    fixture, monkeypatch, capsys
):
    real = fixture.run
    unsets = []

    def fail_on_the_second_unset(argv, **kwargs):
        if argv[1] == "unset":
            unsets.append(argv)
            if len(unsets) == 2:
                raise subprocess.CalledProcessError(1, argv)
        return real(argv, **kwargs)

    fixture.run = fail_on_the_second_unset
    before = fixture.snapshot()
    assert _run(fixture, monkeypatch, "move", *MOVED) == 1
    assert "Nothing was changed" in capsys.readouterr().err
    assert fixture.snapshot() == before


def test_a_move_whose_new_file_reads_back_differently_changes_nothing(
    fixture, monkeypatch, capsys
):
    real = fixture.run

    def drop_the_value(argv, **kwargs):
        if argv[1] == "encrypt":
            kwargs["input"] = "host_token=other\n"
        return real(argv, **kwargs)

    fixture.run = drop_the_value
    before = fixture.snapshot()
    assert _run(fixture, monkeypatch, "move", "host_token") == 1
    assert "does not read back the same" in capsys.readouterr().err
    assert fixture.snapshot() == before
