"""`render_sops_manifests`, the `sops-manifest-entries` check and what replaces each entry.

A placeholder render leaves out each file a role lists in `render_sops_manifests`. The check
holds every entry to one Secret, each field of which is one whole secret, and
`attach_secret_files` puts that secret's encrypted file and a generator in the entry's place.
The fixtures build a `PlaceholderRender` directly, with sentinel renders standing in for the
dropped files.

Run: uv run pytest scripts/renderer/tests/secrets/test_renderer_sops_manifests.py
"""

import pytest

from lib import secret_store
from lib import yaml_fast
from lib.json_types import as_object
from lib.tag_kinds import VERIFY
from renderer import homelab_render
from renderer.renderer_lib.bundle import KUSTOMIZATION
from renderer.renderer_lib.cluster import RenderedTag
from renderer.renderer_lib.placeholders import (
    PlaceholderRender,
    render_placeholders,
    sentinel,
)
from renderer.renderer_lib.sops_entries import (
    attach_secret_files,
    sops_manifest_entries,
)

ROLE = "qbittorrent"
ENTRY = "mullvad-account-secret.yaml"
ACCOUNT = "mullvad_account"

# Each role's one entry, and a secret its Secret holds.
ENTRIES = {
    ROLE: (ENTRY, ACCOUNT),
    "authelia": ("oidc-jwk-secret.yaml", "authelia_oidc_rsa_key_content"),
    "flux": ("github-status-secret.yaml", "flux_github_app_private_key"),
    "vault-mcp": ("passphrase-secret.yaml", "livesync_e2ee_passphrase"),
}


def _secret(**fields: str) -> str:
    data = "".join(f"  {name}: '{value}'\n" for name, value in fields.items())
    return (
        "---\napiVersion: v1\nkind: Secret\nmetadata:\n  name: x\n  namespace: ns\n"
        f"  labels:\n    app: fixture\nstringData:\n{data}"
    )


def _check(entries: dict[str, str | None]) -> list[str]:
    render = PlaceholderRender([], {}, {}, {"fixture": entries})
    return sops_manifest_entries(render, {ACCOUNT})


@pytest.mark.parametrize("role", sorted(ENTRIES))
def test_a_role_leaves_its_sops_manifest_secret_out_is_clean(role):
    entry, key = ENTRIES[role]
    render = render_placeholders([role], secret_store.names())
    (tag,) = render.tags
    assert entry not in tag.files
    assert entry not in tag.files["kustomization.yaml"]
    kept = [name for name in tag.files if name != "kustomization.yaml"]
    assert kept and all(name in tag.files["kustomization.yaml"] for name in kept)
    assert key not in render.key_sets[role]
    assert key not in render.standalone[role]
    assert sops_manifest_entries(render, secret_store.whole_names()) == []
    # The named member: the check must have read the role's entry, not an empty list.
    assert sentinel(key) in (render.sops_manifests[role][entry] or "")


def _is_flagged(text: str, message: str) -> None:
    assert _check({"a.yaml": text}) == [
        f"sops-manifest-entries: fixture/a.yaml {message}"
    ]


def test_an_entry_naming_a_secret_with_no_whole_file_is_flagged():
    _is_flagged(
        _secret(a=sentinel(ACCOUNT), b=sentinel("fixture_token")),
        "names fixture_token, which has no .sops.bin file; `secret.py set fixture_token` "
        "writes one",
    )


@pytest.mark.parametrize(
    "value",
    ["plain", f"user:{sentinel(ACCOUNT)}", sentinel(ACCOUNT) + sentinel(ACCOUNT)],
)
def test_a_field_that_is_not_one_whole_secret_is_flagged(value):
    _is_flagged(_secret(a=value), "field a is not the whole value of one secret")


@pytest.mark.parametrize("ending", ["json", "yaml", "yml", "env", "ini"])
def test_a_field_flux_would_decrypt_in_another_format_is_flagged(ending):
    [problem] = _check({"a.yaml": _secret(**{f"key.{ending}": sentinel(ACCOUNT)})})
    assert f"field key.{ending} ends like a file" in problem


ONE_SECRET = _secret(a=sentinel(ACCOUNT))


@pytest.mark.parametrize(
    ("text", "found"),
    [
        pytest.param(
            ONE_SECRET + ONE_SECRET,
            "2 documents of kinds ['Secret', 'Secret']",
            id="two-documents",
        ),
        pytest.param(
            ONE_SECRET.replace("kind: Secret", "kind: ConfigMap"),
            "1 documents of kinds ['ConfigMap']",
            id="another-kind",
        ),
    ],
)
def test_an_entry_rendering_anything_but_one_secret_is_flagged(text, found):
    _is_flagged(text, f"renders {found}; an entry renders exactly one Secret")


def test_an_entry_the_role_renders_no_file_for_is_flagged():
    assert _check({"gone-secret.yaml": None}) == [
        "sops-manifest-entries: fixture/gone-secret.yaml is listed, and the role renders "
        "no such file"
    ]


def test_a_placeholder_render_with_a_wrong_entry_exits_1(tmp_path, capsys):
    def render(tags, keys):
        return render_placeholders(
            tags, keys, entries=lambda tag: [ENTRY, "secret.yaml"]
        )

    out = tmp_path / "out"
    assert homelab_render.cluster(out, [ROLE], None, render) == 1
    assert "sops-manifest-entries: qbittorrent/secret.yaml" in capsys.readouterr().err
    assert not out.exists()


def _attach(tmp_path, text: str) -> RenderedTag:
    verify = {"job.yaml": "kind: Job\n", KUSTOMIZATION: "resources: [job.yaml]\n"}
    files = {"a.yaml": "kind: Service\n", KUSTOMIZATION: "resources: [a.yaml]\n"}
    tag = RenderedTag(ROLE, files, {VERIFY: verify})
    (attached,) = attach_secret_files([tag], {ROLE: {ENTRY: text}}, [ROLE], tmp_path)
    assert attached.kinds[VERIFY] == verify
    return attached


def test_the_generator_makes_the_secret_the_entry_described(tmp_path):
    (tmp_path / secret_store.VALUES_NAME).mkdir()
    secret_store.whole_file(ACCOUNT, tmp_path).write_text("ciphertext\n")
    attached = _attach(tmp_path, _secret(b=sentinel(ACCOUNT), a=sentinel(ACCOUNT)))
    assert attached.files[f"{ACCOUNT}.sops.bin"] == "ciphertext\n"
    index = as_object(yaml_fast.safe_load(attached.files[KUSTOMIZATION]), KUSTOMIZATION)
    assert index["resources"] == ["a.yaml"]
    assert index["secretGenerator"] == [
        {
            "name": "x",
            "namespace": "ns",
            "type": "Opaque",
            "files": [f"a={ACCOUNT}.sops.bin", f"b={ACCOUNT}.sops.bin"],
            "options": {"disableNameSuffixHash": True, "labels": {"app": "fixture"}},
        }
    ]
