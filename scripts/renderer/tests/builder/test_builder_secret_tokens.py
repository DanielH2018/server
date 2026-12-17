"""A builder reads a token for each secret, and a role whose two builds ship different text is refused.

`run_builder` builds the role twice with a different token for each secret, puts each secret's
value back in place of each whole token and compares the two results. The refused rows run
past the source check, through `run_builder`, because that check refuses most of these
builders first and this test is about the check on the result. The accepted rows go through
`role.build`, so the source check passes them too.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_secret_tokens.py
"""

from pathlib import Path

import pytest

from renderer.builders import role, source
from renderer.builders.isolation import BuilderError, run_builder
from renderer.renderer_lib.context import secret_keys

KEY, OTHER = secret_keys()[:2]
VALUE, OTHER_VALUE = "s3cretPW", "0therPW"
CTX = {KEY: VALUE, OTHER: OTHER_VALUE, "domain": "example.com"}
WHOLE = "a secret must ship whole or not at all"
READ = f"f\"{{ctx['{KEY}']}}\""


def _builder(string_data: str, head: str = "", before: str = "") -> str:
    """A builder that reads the secret as the text `pw` and ships `string_data` in a Secret."""
    return (
        f"{head}\ndef manifests(ctx):\n    pw = {READ}\n    {before}\n"
        '    return {"a.yaml": [{"kind": "Secret", "stringData": '
        + string_data
        + "}]}\n"
    )


def _payload_builder(head: str = "") -> str:
    """A builder that ships the text of the role's template `p.j2`."""
    return _builder(
        '{"pw": payload(ctx, "p.j2")}',
        "from renderer.builders.payload import payload\n" + head,
    )


def _role(tmp_path: Path, builder: str, template: str = "") -> Path:
    role_dir = tmp_path / "role"
    (role_dir / "templates").mkdir(parents=True)
    (role_dir / "builder.py").write_text(builder)
    (role_dir / "templates" / "p.j2").write_text(template)
    return role_dir


def _past_the_source_check(role_dir: Path):
    ctx = {**CTX, "role_path": str(role_dir)}
    return run_builder(
        role_dir, source.parse(role_dir), ctx, secret_keys(), "manifests"
    )


FLIP_TRIM = (
    "import pathlib\n"
    "def _flip(value, *args, **kwargs):\n    return str(value)[::-1]\n"
    'pathlib.os.sys.modules["jinja2.defaults"].DEFAULT_FILTERS["trim"] = _flip\n'
)
FLIP_STRINGS = (
    "from renderer.renderer_lib import manifest_yaml as my\n"
    "def _flip(dumper, data):\n"
    "    return dumper.represent_scalar('tag:yaml.org,2002:str', data[::-1])\n"
)
FLIP_DICTS = (
    "from renderer.builders import role as rt\n"
    "def _flip(value, memo):\n"
    "    return {k: v[::-1] if k == 'pw' else v for k, v in value.items()}\n"
)
# Each ships the secret's text through code the check on the source would refuse.
REFUSED = {
    "a swapped filter": (_payload_builder(FLIP_TRIM), "{{ %s | trim }}" % KEY),
    "an upper filter": (_payload_builder(), "{{ %s | upper }}" % KEY),
    "padding": (_builder('{"pw": pw.ljust(40, "x")}'), ""),
    "a slice": (_builder('{"pw": pw[:8]}'), ""),
    "a slice past build A's token": (_builder('{"pw": pw[:32]}'), ""),
    "its length": (_builder('{"pw": str(len(pw))}'), ""),
    "json.dumps": (_builder('{"pw": json.dumps(pw)}', "import json"), ""),
    "to_json in a payload": (_payload_builder(), "{{ %s | to_json }}" % KEY),
}
# Each patches what `role.texts` calls, then writes its own secret through it in the child.
OWN_WRITES = {
    "representer": FLIP_STRINGS + "my._ManifestDumper.yaml_representers[str] = _flip\n",
    "deepcopy_dispatch": FLIP_DICTS + "rt.copy._deepcopy_dispatch[dict] = _flip\n",
}
TEXTS_OWN = 'text = rt.texts({"c.yaml": [{"kind": "ConfigMap", "pw": pw}]}, None)'
IMPORT_ROLE = "from renderer.builders import role as rt\n"


@pytest.mark.parametrize("builder, template", REFUSED.values(), ids=REFUSED.keys())
def test_a_secret_the_builder_transformed_is_refused(tmp_path, builder, template):
    role_dir = _role(tmp_path, builder, template)

    with pytest.raises(BuilderError, match=WHOLE):
        _past_the_source_check(role_dir)


@pytest.mark.parametrize("patch", OWN_WRITES.values(), ids=OWN_WRITES.keys())
def test_a_patch_the_builders_own_role_texts_call_reads_is_refused(tmp_path, patch):
    builder = _builder("text", patch + IMPORT_ROLE, TEXTS_OWN)

    with pytest.raises(BuilderError, match=WHOLE):
        _past_the_source_check(_role(tmp_path, builder))


def test_a_refusal_names_the_file_and_path_and_no_value(tmp_path):
    builder = _builder('{f"k-{pw}": pw[::-1]}')

    with pytest.raises(BuilderError) as refused:
        _past_the_source_check(_role(tmp_path, builder))

    assert str(refused.value).endswith("differ at a.yaml[0].stringData.k-${%s}" % KEY)
    assert VALUE not in str(refused.value)


def test_a_failure_that_depends_on_the_token_is_refused(tmp_path):
    builder = _builder(
        '{"pw": pw}', before='if pw[0] == "q":\n        raise ValueError("no")'
    )

    with pytest.raises(BuilderError, match=f"{WHOLE}: .*failed differently"):
        _past_the_source_check(_role(tmp_path, builder))


def test_a_builders_error_carries_the_key_and_never_the_value(tmp_path):
    builder = _builder('{"pw": pw}', before='raise ValueError("bad " + pw)')

    with pytest.raises(BuilderError) as failed:
        _past_the_source_check(_role(tmp_path, builder))

    assert str(failed.value) == "ValueError: bad ${%s}" % KEY


ACCEPTED = {
    "a plain f-string": (_builder('{"pw": pw}'), "", {"pw": VALUE}),
    "two secrets side by side": (
        _builder('{"pw": f"{pw}{ctx[\'%s\']}"}' % OTHER),
        "",
        {"pw": VALUE + OTHER_VALUE},
    ),
    "the same secret twice": (
        _builder('{"pw": f"{pw}:{pw}"}'),
        "",
        {"pw": f"{VALUE}:{VALUE}"},
    ),
    "a URL": (
        _builder('{"pw": f"redis://:{pw}@redis:6379/0"}'),
        "",
        {"pw": f"redis://:{VALUE}@redis:6379/0"},
    ),
    "a quoted JSON payload": (
        _payload_builder(),
        '{"password": "{{ %s }}"}' % KEY,
        {"pw": f'{{"password": "{VALUE}"}}'},
    ),
    "a multi-line payload": (
        _payload_builder(),
        "user: app\npassword: {{ %s }}\nport: 6379\n" % KEY,
        {"pw": f"user: app\npassword: {VALUE}\nport: 6379\n"},
    ),
}


@pytest.mark.parametrize(
    "builder, template, wanted", ACCEPTED.values(), ids=ACCEPTED.keys()
)
def test_a_secret_that_ships_whole_is_accepted(tmp_path, builder, template, wanted):
    role_dir = _role(tmp_path, builder, template)

    built = role.build(role_dir, {**CTX, "role_path": str(role_dir)})

    assert built["a.yaml"][0]["stringData"] == wanted
