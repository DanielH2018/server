"""`render_tag` renders a role through its builder when the role has one.

Each test writes the fixture role `widget` with a `builder.py`, and renders it through the
real `render_tag`.

Run: uv run pytest scripts/renderer/tests/builder/test_builder_render_tag.py
"""

import sys
from pathlib import Path

import jinja2
import pytest
from _dialect_tree import write_tree

from lib import yaml_fast
from lib.estate import Inventory
from lib.json_types import as_object
from lib.repo_paths import JOB_FILES
from lib.tag_kinds import DEFERRED, PRECHECK, VERIFY
from renderer.builders.payload import (
    payload,
    public_payload,
    repo_file,
    role_scripts,
    role_file_base64,
)
from renderer.builders.isolation import PACKAGE
from renderer.builders.secret import wrap
from renderer.renderer_lib.cluster import (
    KUSTOMIZATION,
    RenderError,
    flux_job_image,
    render_tag,
    role_context,
)
from renderer.renderer_lib.context import secret_keys
from renderer.template_filters.role_label import ROLE_LABEL

SECRET = secret_keys()[0]

PLAIN = """\
def manifests(ctx):
    return {"configmap.yaml": [{"kind": "ConfigMap", "metadata": {"name": "w"}}]}
"""


def _secret(value: str) -> str:
    return f"""\
def manifests(ctx):
    secret = ctx["{SECRET}"]
    return {{
        "secret.yaml": [
            {{"kind": "Secret", "metadata": {{"name": "w"}}, "stringData": {{"url": {value}}}}}
        ]
    }}
"""


def _widget(tmp_path: Path, builder: str, defaults: str = "") -> tuple[Path, Inventory]:
    """The fixture role with `builder` as its `builder.py`."""
    roles, inventory = write_tree(tmp_path)
    role = roles / "widget"
    (role / "builder.py").write_text(builder)
    (role / "defaults" / "main.yml").write_text(defaults)
    return roles, inventory


def _docs(text: str) -> list[dict]:
    return [as_object(doc, "manifest") for doc in yaml_fast.safe_load_all(text) if doc]


def test_a_role_with_a_builder_renders_the_files_its_builder_writes(tmp_path):
    roles, inventory = _widget(tmp_path, PLAIN)
    rendered = render_tag("widget", {}, roles=roles, inventory=inventory)

    assert sorted(rendered.files) == ["configmap.yaml", KUSTOMIZATION]
    (doc,) = _docs(rendered.files["configmap.yaml"])
    assert doc["metadata"] == {"name": "w", "labels": {ROLE_LABEL: "widget"}}


def test_a_payload_renders_the_roles_own_template_with_a_secret_as_text(tmp_path):
    roles, inventory = _widget(tmp_path, PLAIN)
    template = roles / "widget" / "templates" / "config" / "app.conf.j2"
    template.write_text("# kept\ngroup={{ group_only }}\nkey={{ %s }}\n" % SECRET)
    ctx = role_context(
        "widget", {SECRET: "stub-value"}, roles=roles, inventory=inventory
    )

    text = payload(wrap(ctx, {SECRET}), "config/app.conf.j2")

    assert text == "# kept\ngroup=from-group\nkey=stub-value\n"


def _public_payload(tmp_path: Path, template_text: str) -> str:
    roles, inventory = _widget(tmp_path, PLAIN)
    template = roles / "widget" / "templates" / "config" / "env.yaml.j2"
    template.write_text(template_text)
    ctx = role_context(
        "widget", {SECRET: "stub-value"}, roles=roles, inventory=inventory
    )
    return public_payload(wrap(ctx, {SECRET}), "config/env.yaml.j2")


def test_a_public_payload_that_names_no_secret_is_clean(tmp_path):
    assert _public_payload(tmp_path, "GROUP: {{ group_only }}\n") == (
        "GROUP: from-group\n"
    )


def test_a_public_payload_that_names_a_secret_is_flagged(tmp_path):
    with pytest.raises(jinja2.UndefinedError, match=SECRET):
        _public_payload(tmp_path, "KEY: {{ %s }}\n" % SECRET)


def test_a_binary_role_file_reads_as_the_base64_of_its_bytes(tmp_path):
    roles, inventory = _widget(tmp_path, PLAIN)
    icon = roles / "widget" / "files" / "icon.png"
    icon.parent.mkdir()
    icon.write_bytes(b"\x89PNG\r\n\xff\x00 \n")
    ctx = role_context("widget", {}, roles=roles, inventory=inventory)

    assert role_file_base64(ctx, "files/icon.png") == "iVBORw0K/wAgCg=="


def test_a_repo_file_reads_from_the_repository_root_and_is_not_rendered(tmp_path):
    roles, inventory = _widget(tmp_path, PLAIN)
    script = tmp_path / "scripts" / "job.py"
    script.parent.mkdir()
    script.write_text('print("{{ kept }}")\n\n')
    ctx = role_context("widget", {}, roles=roles, inventory=inventory)

    assert repo_file(ctx, "scripts/job.py") == 'print("{{ kept }}")'


def test_a_role_script_ships_with_the_shared_modules_it_imports(tmp_path):
    roles, inventory = _widget(tmp_path, PLAIN)
    script = roles / "widget" / "files" / "run.py"
    script.parent.mkdir()
    script.write_text('from flux_job_connect import open_url\n\nprint("{{ kept }}")\n')
    script.with_name("other.py").write_text("")
    ctx = role_context("widget", {}, roles=roles, inventory=inventory)

    assert role_scripts(ctx, "files/run.py") == {
        "run.py": script.read_text(),
        "flux_job_connect.py": (JOB_FILES / "flux_job_connect.py").read_text(),
    }


def test_a_role_that_turns_the_prune_label_off_renders_unlabelled(tmp_path):
    roles, inventory = _widget(tmp_path, "PRUNE_LABEL = False\n\n\n" + PLAIN)
    rendered = render_tag("widget", {}, roles=roles, inventory=inventory)
    (doc,) = _docs(rendered.files["configmap.yaml"])
    assert "labels" not in doc["metadata"]


def test_a_builder_that_interpolates_a_secret_is_clean(tmp_path):
    roles, inventory = _widget(tmp_path, _secret("f'redis://:{secret}@redis'"))
    rendered = render_tag(
        "widget", {SECRET: "stub-value"}, roles=roles, inventory=inventory
    )
    (doc,) = _docs(rendered.files["secret.yaml"])
    assert doc["stringData"]["url"] == "redis://:stub-value@redis"


def test_a_builder_that_converts_a_secret_to_text_is_flagged(tmp_path):
    roles, inventory = _widget(tmp_path, _secret("str(secret).upper()"))
    with pytest.raises(RenderError, match=r"widget/builder\.py: TypeError"):
        render_tag("widget", {SECRET: "stub-value"}, roles=roles, inventory=inventory)


SPLIT = """\
from .builder_lib.shapes import configmap


def manifests(ctx):
    return {"configmap.yaml": [configmap(ctx)]}
"""


def _split(tmp_path: Path, parts: dict[str, str]) -> tuple[Path, Inventory]:
    """The fixture role with `SPLIT` as its `builder.py` and `parts` under `builder_lib/`."""
    roles, inventory = _widget(tmp_path, SPLIT)
    (roles / "widget" / "builder_lib").mkdir()
    for name, source in parts.items():
        (roles / "widget" / "builder_lib" / name).write_text(source)
    return roles, inventory


def test_a_builder_renders_through_parts_that_import_each_other(tmp_path):
    roles, inventory = _split(
        tmp_path,
        {
            "names.py": 'NAME = "from-a-part"\n',
            "shapes.py": "from .names import NAME\n\n\n"
            "def configmap(ctx):\n"
            '    return {"kind": "ConfigMap", "metadata": {"name": NAME}}\n',
        },
    )
    rendered = render_tag("widget", {}, roles=roles, inventory=inventory)

    (doc,) = _docs(rendered.files["configmap.yaml"])
    assert doc["metadata"]["name"] == "from-a-part"
    assert not list((roles / "widget").rglob("__pycache__"))
    assert not [name for name in sys.modules if name.startswith(PACKAGE)]


def test_a_part_that_converts_a_secret_to_text_is_flagged(tmp_path):
    shapes = (
        "def configmap(ctx):\n"
        f'    return {{"kind": "ConfigMap", "data": {{"k": str(ctx["{SECRET}"]).upper()}}}}\n'
    )
    roles, inventory = _split(tmp_path, {"shapes.py": shapes})
    with pytest.raises(RenderError, match=r"widget/builder\.py: TypeError"):
        render_tag("widget", {SECRET: "stub-value"}, roles=roles, inventory=inventory)


@pytest.mark.parametrize(
    ("name", "definition"),
    [
        ("verify", "def verify(ctx):\n    return {}\n"),
        ("PRUNE_LABEL", "PRUNE_LABEL = False\n"),
    ],
)
def test_a_part_that_defines_a_name_read_from_the_builder_is_flagged(
    tmp_path, name, definition
):
    """A `verify` in a part would ship no verify Job: its readers look in `builder.py` alone."""
    shapes = f"def configmap(ctx):\n    return {{}}\n\n\n{definition}"
    roles, inventory = _split(tmp_path, {"shapes.py": shapes})
    with pytest.raises(
        RenderError, match=rf"defines `{name}`, which belongs in builder\.py"
    ):
        render_tag("widget", {}, roles=roles, inventory=inventory)


def test_a_builder_that_leaves_out_a_shared_default_is_flagged(tmp_path):
    roles, inventory = _widget(tmp_path, PLAIN)
    inventory.services.write_text("containers_list:\n  - name: widget\n    port: 80\n")
    with pytest.raises(RenderError, match=r"earns \['service.yaml'\]"):
        render_tag("widget", {}, roles=roles, inventory=inventory)


def test_a_file_with_no_document_is_flagged(tmp_path):
    roles, inventory = _widget(
        tmp_path, "def manifests(ctx):\n    return {'empty.yaml': []}\n"
    )
    with pytest.raises(RenderError, match=r"empty\.yaml.* with no document"):
        render_tag("widget", {}, roles=roles, inventory=inventory)


def test_a_builders_verify_reads_its_documents_without_the_role_label(tmp_path):
    roles, inventory = _widget(
        tmp_path,
        PLAIN
        + """
def verify(ctx):
    documents = ctx["manifests_documents"]["configmap.yaml"]
    return {"job.yaml": [{"kind": "ConfigMap", "metadata": {"name": "digested"},
                          "data": {"documents": str(documents)}}]}
""",
    )

    rendered = render_tag("widget", {}, roles=roles, inventory=inventory)

    (doc,) = _docs(rendered.kinds[VERIFY]["job.yaml"])
    assert doc["data"]["documents"] == str(
        [{"kind": "ConfigMap", "metadata": {"name": "w"}}]
    )
    (labelled,) = _docs(rendered.files["configmap.yaml"])
    assert labelled["metadata"]["labels"] == {ROLE_LABEL: "widget"}


def test_a_builders_verify_reads_each_secret_as_its_placeholder_in_every_mode(tmp_path):
    roles, inventory = _widget(
        tmp_path,
        _secret("f'redis://:{secret}@redis'")
        + """
def verify(ctx):
    url = ctx["manifests_documents"]["secret.yaml"][0]["stringData"]["url"]
    return {"job.yaml": [{"kind": "ConfigMap", "metadata": {"name": "digested"},
                          "data": {"url": url}}]}
""",
    )

    for value in ("stub-value", "0123"):
        rendered = render_tag(
            "widget", {SECRET: value}, roles=roles, inventory=inventory
        )
        (job,) = _docs(rendered.kinds[VERIFY]["job.yaml"])
        assert job["data"]["url"] == "redis://:${" + SECRET + "}@redis"
        (secret,) = _docs(rendered.files["secret.yaml"])
        assert secret["stringData"]["url"] == f"redis://:{value}@redis"


DEFERRING = (
    PLAIN
    + """

def deferred(ctx):
    return {"later.yaml": [{"kind": "Role", "metadata": {"name": "w", "namespace": "other"}}]}
"""
)


def test_a_builders_deferred_files_render_unlabelled_in_the_deferred_kind(tmp_path):
    roles, inventory = _widget(tmp_path, DEFERRING)
    rendered = render_tag("widget", {}, roles=roles, inventory=inventory)

    assert sorted(rendered.files) == ["configmap.yaml", KUSTOMIZATION]
    assert sorted(rendered.kinds[DEFERRED]) == [KUSTOMIZATION, "later.yaml"]
    (doc,) = _docs(rendered.kinds[DEFERRED]["later.yaml"])
    assert doc["metadata"] == {"name": "w", "namespace": "other"}


def test_a_builders_verify_reads_its_deferred_documents(tmp_path):
    roles, inventory = _widget(
        tmp_path,
        DEFERRING
        + """

def verify(ctx):
    names = sorted(ctx["manifests_documents"])
    return {"job.yaml": [{"kind": "Job", "metadata": {"name": "w"}, "spec": names}]}
""",
    )
    rendered = render_tag("widget", {}, roles=roles, inventory=inventory)
    (doc,) = _docs(rendered.kinds[VERIFY]["job.yaml"])
    assert doc["spec"] == ["configmap.yaml", "later.yaml"]


@pytest.mark.parametrize(
    ("name", "reason"),
    [("", "`deferred` returns no file"), ("configmap.yaml", "both write")],
    ids=["no-file", "a-file-manifests-writes"],
)
def test_a_deferred_that_writes_no_file_of_its_own_is_flagged(tmp_path, name, reason):
    files = {name: [{"kind": "Role"}]} if name else {}
    roles, inventory = _widget(
        tmp_path, f"{PLAIN}\n\ndef deferred(ctx):\n    return {files!r}\n"
    )
    with pytest.raises(RenderError, match=reason):
        render_tag("widget", {}, roles=roles, inventory=inventory)


@pytest.mark.parametrize("kind", [DEFERRED, VERIFY, PRECHECK], ids=lambda k: k.suffix)
def test_a_kind_whose_file_holds_no_document_keeps_its_directory(tmp_path, kind):
    entry = kind.suffix.removeprefix("-")
    roles, inventory = _widget(
        tmp_path, f"{PLAIN}\n\ndef {entry}(ctx):\n    return {{'emptied.yaml': []}}\n"
    )
    files = render_tag("widget", {}, roles=roles, inventory=inventory).kinds[kind]

    assert sorted(files) == ["emptied.yaml", KUSTOMIZATION]
    assert _docs(files["emptied.yaml"]) == []


VERIFYING = (
    PLAIN
    + """

def verify(ctx):
    spec = {"image": ctx["flux_job_image"]}
    return {"job.yaml": [{"kind": "Job", "metadata": {"name": "w"}, "spec": spec}]}
"""
)


def test_a_builders_verify_writes_the_verify_files_unlabelled(tmp_path):
    roles, inventory = _widget(tmp_path, VERIFYING)
    rendered = render_tag("widget", {}, roles=roles, inventory=inventory)

    assert sorted(rendered.kinds[VERIFY]) == ["job.yaml", KUSTOMIZATION]
    assert PRECHECK not in rendered.kinds
    (doc,) = _docs(rendered.kinds[VERIFY]["job.yaml"])
    assert doc["metadata"] == {"name": "w"}
    assert doc["spec"]["image"] == flux_job_image()


def test_a_builder_without_verify_writes_no_verify_directory(tmp_path):
    roles, inventory = _widget(tmp_path, PLAIN)
    rendered = render_tag("widget", {}, roles=roles, inventory=inventory)
    assert VERIFY not in rendered.kinds


DECLARING = f"""\
k8s_claims:
  - {{name: w-data, storage_class: longhorn, size: 1Gi}}
render_secrets:
  - name: w-key
    string_data: {{token: {SECRET}}}
"""
STUBS = {SECRET: "stub-value", "k8s_namespace": "apps"}


def test_a_builder_that_writes_a_declared_secrets_file_is_flagged(tmp_path):
    clashing = PLAIN.replace("configmap.yaml", "secret-w-key.yaml")
    roles, inventory = _widget(tmp_path, clashing, defaults=DECLARING)
    with pytest.raises(
        RenderError, match=r"secret-w-key\.yaml, which the role's builder\.py"
    ):
        render_tag("widget", STUBS, roles=roles, inventory=inventory)


def _builderless(
    tmp_path: Path, defaults: str, entry: str = ""
) -> tuple[Path, Inventory]:
    """The fixture role with no `builder.py`, `defaults` as its defaults and `entry` keys."""
    roles, inventory = _widget(tmp_path, PLAIN, defaults=defaults)
    (roles / "widget" / "builder.py").unlink()
    inventory.services.write_text(f"containers_list:\n  - name: widget\n{entry}")
    return roles, inventory


@pytest.mark.parametrize(
    ("defaults", "entry"),
    [
        ("k8s_claims:\n  - {name: w-data, storage_class: longhorn, size: 1Gi}\n", ""),
        (
            f"render_secrets:\n  - name: w-key\n    string_data: {{token: {SECRET}}}\n",
            "",
        ),
        ("", "    port: 80\n"),
    ],
    ids=["a-claim", "a-declared-secret", "an-entry-with-a-port"],
)
def test_a_role_without_a_builder_that_declares_manifests_is_flagged(
    tmp_path, defaults, entry
):
    roles, inventory = _builderless(tmp_path, defaults, entry)
    with pytest.raises(RenderError, match=r"declares manifests and has no builder\.py"):
        render_tag("widget", STUBS, roles=roles, inventory=inventory)


def test_a_role_without_a_builder_or_a_declaration_renders_no_file_is_clean(tmp_path):
    roles, inventory = _builderless(tmp_path, "")
    rendered = render_tag("widget", STUBS, roles=roles, inventory=inventory)
    assert sorted(rendered.files) == [KUSTOMIZATION]
