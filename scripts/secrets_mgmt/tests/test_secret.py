"""`secret.py set` and `check`, over the real `sops` and throwaway keys.

Every case runs against the fixture repository of `_secret_tree.py`. No case reads the real
`secrets/`, and no case prints a value.

Run: uv run pytest scripts/secrets_mgmt/tests/test_secret.py
"""

import datetime as dt
import io
import json

import pytest
import yaml

from _secret_tree import OWNERS, VALUES, make_secret_tree
from lib import secret_store, yaml_fast
from lib.json_types import as_list, as_object
from renderer.renderer_lib.environment import RenderError
from secrets_mgmt import secret
from secrets_mgmt.rotation_tools import load_registry
from secrets_mgmt.sealed_file import file_recipients
from secrets_mgmt.secrets_lib.registry_model import Entry


# The day `set` reads as today, and the date every row of the fixture's registry starts with.
TODAY = dt.date(2026, 9, 1)
SEEDED = dt.date(2000, 1, 1)


@pytest.fixture
def fixture(tmp_path):
    return make_secret_tree(tmp_path)


def _run(fixture, monkeypatch, *argv: str, stdin: str = "") -> int:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return secret.main(
        list(argv), fixture.tree, fixture.render, fixture.run, lambda: TODAY
    )


def _keys_of(fixture, name: str) -> set[str]:
    path = fixture.file(name)
    held = file_recipients(secret_store.dotenv_form(path.read_text(), path.name))
    return {owner for owner, public in fixture.public.items() if public in held}


def _bytes(fixture, name: str) -> bytes:
    """What Flux gets from `name`'s file, with no newline translated."""
    argv = ["sops", "decrypt", str(fixture.file(name))]
    return fixture.run(argv, capture_output=True, check=True).stdout


def _on_a_host(fixture, name: str) -> object:
    """What `homelab-secrets` gets from `name`'s file, which it decrypts to JSON."""
    argv = ["sops", "decrypt", "--output-type", "json", str(fixture.file(name))]
    return json.loads(fixture.run(argv, capture_output=True, check=True).stdout)


def _add_credential(fixture, host: str, name: str) -> None:
    """Make `host`'s package read `name`."""
    package = fixture.tree.root / "hosts" / host / "package.yml"
    spec = as_object(yaml_fast.safe_load(package.read_text()), "package.yml")
    spec["credentials"] = [*as_list(spec["credentials"], "credentials"), name]
    package.write_text(yaml.safe_dump(spec))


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
    assert _bytes(fixture, name) == f"{name}=s3cretzq\n".encode()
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
    assert _on_a_host(fixture, "new_ui_login") == {"new_ui_login": value}


# What no substitution can carry: line breaks, a literal `\n`, and digits alone.
BLOCK = "-----BEGIN FIXTURE-----\nab\\ncd\r\n\n-----END FIXTURE-----\n"


@pytest.mark.parametrize("value", [BLOCK, "0123", "9007199254740993", '{"a": "$b"}'])
def test_a_value_a_secret_takes_whole_reads_back_byte_for_byte(
    fixture, monkeypatch, value
):
    fixture.whole.add("new_key")
    assert _run(fixture, monkeypatch, "set", "new_key", stdin=value) == 0
    assert fixture.file("new_key").name == "new_key.sops.bin"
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
    whole = fixture.file("new_key")
    assert whole.name == "new_key.sops.bin"
    assert not whole.with_name("new_key.sops.env").exists()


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
    names = set(secret_store.names(fixture.tree.secrets_dir))
    assert names == VALUES.keys() | {"new_password"}


def test_set_refuses_on_a_render_failure_that_names_no_secret(fixture):
    render = _render_failing_until_named(fixture, "new_user", "app: bad template")
    before = fixture.snapshot()
    with pytest.raises(secret.Refused, match="bad template"):
        secret.set_value(fixture.tree, "new_password", "pw", render, fixture.run)
    assert fixture.snapshot() == before


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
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


def _row(fixture, name: str) -> Entry:
    return load_registry(fixture.tree.registry).entries[name]


def test_set_registers_a_new_secret_dated_today(fixture, monkeypatch, capsys):
    assert _run(fixture, monkeypatch, "set", "new_token", stdin="x") == 0
    assert _row(fixture, "new_token") == Entry("assisted", TODAY)
    assert "registered for rotation on tier `assisted`" in capsys.readouterr().out


def test_set_dates_a_value_rewritten_for_the_same_readers_today(fixture, monkeypatch):
    assert _run(fixture, monkeypatch, "set", "cluster_token", stdin="x") == 0
    assert _row(fixture, "cluster_token") == Entry("external", TODAY)


def test_set_keeps_the_date_when_the_readers_changed(fixture, monkeypatch, capsys):
    _add_credential(fixture, "daniel-server", "cluster_token")
    assert _run(fixture, monkeypatch, "set", "cluster_token", stdin="x") == 0
    assert _row(fixture, "cluster_token") == Entry("external", SEEDED)
    assert "last_rotated stays 2000-01-01" in capsys.readouterr().out


def test_set_keeps_the_date_of_a_row_whose_file_is_new(fixture, monkeypatch):
    # What `rename` leaves: the row carries the old date, and the new name has no file yet.
    fixture.file("cluster_token").unlink()
    fixture.referenced.remove("cluster_token")
    assert _run(fixture, monkeypatch, "set", "cluster_token", stdin="x") == 0
    assert _row(fixture, "cluster_token") == Entry("external", SEEDED)


def test_set_refuses_on_a_malformed_registry_and_changes_nothing(
    fixture, monkeypatch, capsys
):
    fixture.tree.registry.write_text("entries: [not, a, mapping]\n")
    before = fixture.snapshot()
    assert _run(fixture, monkeypatch, "set", "cluster_token", stdin="x") == 1
    assert "`entries` is a mapping" in capsys.readouterr().err
    assert fixture.snapshot() == before


def _list_keys(fixture, **changed: str) -> None:
    keys = {**fixture.public, **changed}
    fixture.tree.sops_config.write_text(yaml.safe_dump({"keys": keys}))


def test_a_machine_with_two_keys_listed_gets_both(fixture, monkeypatch):
    """A rebuilt host's old key stays beside the new one until the rebuild is accepted."""
    old, new = fixture.public["daniel-server"], fixture.public["cluster"]
    _list_keys(fixture, **{"daniel-server": f"{old}, {new}"})
    assert _run(fixture, monkeypatch, "set", "host_token", stdin="x") == 0
    assert _keys_of(fixture, "host_token") == {*OWNERS["host_token"], "cluster"}


def test_set_refuses_a_reader_with_no_key_listed(fixture, monkeypatch, capsys):
    _list_keys(fixture, **{"daniel-server": ""})
    before = fixture.snapshot()
    assert _run(fixture, monkeypatch, "set", "host_token", stdin="x") == 1
    assert "names no key for daniel-server" in capsys.readouterr().err
    assert fixture.snapshot() == before


def test_a_refused_set_of_an_existing_file_keeps_the_old_one(fixture, monkeypatch):
    before = fixture.snapshot()
    assert _run(fixture, monkeypatch, "set", "cluster_token", stdin='"') == 1
    assert fixture.snapshot() == before


@pytest.mark.parametrize(
    ("line", "owners", "message"),
    [
        ("x", ["recovery", "daniel-box"], "1 missing and 0 not"),
        ("x", [*OWNERS["cluster_token"], "daniel-server"], "0 missing and 1 not"),
        ("x\nother=y", OWNERS["cluster_token"], "not exactly `cluster_token`"),
    ],
    ids=["a-reader-missing", "a-key-too-many", "two-keys"],
)
def test_check_flags_a_file_its_readers_cannot_take(
    fixture, monkeypatch, capsys, line, owners, message
):
    public = ",".join(fixture.public[owner] for owner in owners)
    kinds = ["--input-type", "dotenv", "--output-type", "dotenv"]
    sealed = fixture.run(
        ["sops", "encrypt", "--age", public, *kinds, "/dev/stdin"],
        input=f"cluster_token={line}\n",
        capture_output=True,
        text=True,
        check=True,
    )
    fixture.file("cluster_token").write_text(sealed.stdout)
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
    secret_store.whole_file("new_key", fixture.tree.secrets_dir).write_text(text)
    assert _run(fixture, monkeypatch, "check") == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("named", [True, False], ids=["one-file", "the-tree"])
def test_check_flags_a_plaintext_value_and_prints_its_name_alone(
    fixture, monkeypatch, capsys, named
):
    path = fixture.file("host_token")
    argv = ["check", str(path)] if named else ["check"]
    assert _run(fixture, monkeypatch, *argv) == 0
    path.write_text("host_token=hunter2\n")
    assert _run(fixture, monkeypatch, *argv) == 1
    err = capsys.readouterr().err
    assert "host_token is not SOPS ciphertext" in err
    assert "hunter2" not in err


def test_check_flags_a_tree_that_holds_no_secret(fixture, monkeypatch, capsys):
    """With no file there is nothing to find wrong, so an emptied folder would read clean."""
    for path in (fixture.tree.secrets_dir / secret_store.VALUES_NAME).iterdir():
        path.unlink()
    assert _run(fixture, monkeypatch, "check") == 1
    assert "holds no secret" in capsys.readouterr().err


@pytest.mark.parametrize("path", ["shared.yml", "hosts/daniel-pi0.sops.yaml"])
def test_check_flags_a_second_store(fixture, monkeypatch, capsys, path):
    """A copy of a value beside its own file is one more place a rotation has to reach."""
    assert _run(fixture, monkeypatch, "check") == 0
    second = fixture.tree.secrets_dir / path
    second.parent.mkdir(exist_ok=True)
    second.write_text("host_token: ENC[AES256_GCM,data:AAAA]\n")
    assert _run(fixture, monkeypatch, "check") == 1
    assert "is a second store" in capsys.readouterr().err


def test_check_reports_an_undefined_name_and_writes_no_stand_in(
    fixture, monkeypatch, capsys
):
    """A stand-in would let the render pass, and `check` would report clean."""
    fixture.referenced.add("never_set")
    before = fixture.snapshot()
    assert _run(fixture, monkeypatch, "check") == 1
    assert "'never_set' is undefined, so no reader is known" in capsys.readouterr().err
    assert fixture.snapshot() == before
