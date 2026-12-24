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
from lib.json_types import as_object, as_object_list
from lib.tag_kinds import VERIFY
from renderer import homelab_render, shadow_diff
from renderer.renderer_lib.bundle import KUSTOMIZATION
from renderer.renderer_lib.cluster import RenderedTag, RenderRefused, select_tags
from renderer.renderer_lib.placeholders import (
    PlaceholderRender,
    render_placeholders,
    sentinel,
    sops_manifests,
)
from renderer.renderer_lib.sops_entries import (
    attach_secret_files,
    sops_manifest_entries,
)

HA = "home-assistant"
ENTRY = "google-sa-secret.yaml"
GA = "google_assistant_service_account"

# Each role's one entry, and a secret its Secret holds.
ENTRIES = {
    HA: (ENTRY, GA),
    "pi-peer-backup": ("ssh-key-secret.yaml", "pi_peer_backup_ssh_key"),
    "qbittorrent": ("mullvad-account-secret.yaml", "mullvad_account"),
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
    return sops_manifest_entries(render, {GA})


def test_the_real_tree_holds_one_entry_per_role_is_clean():
    entries = {tag: sops_manifests(tag) for tag in select_tags(None)}
    assert {tag: names for tag, names in entries.items() if names} == {
        role: [entry] for role, (entry, _key) in ENTRIES.items()
    }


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


def test_a_stub_render_keeps_the_entries(tmp_path):
    stubs = tmp_path / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(stubs)]) == 0
    out = tmp_path / "out"
    roles = [arg for role in sorted(ENTRIES) for arg in ("--role", role)]
    args = ["cluster", "--out", str(out), *roles, "--secret-stubs", str(stubs)]
    assert homelab_render.main(args) == 0
    for role, (entry, _key) in ENTRIES.items():
        assert (out / "cluster" / role / entry).is_file()


@pytest.mark.parametrize("role", ["qbittorrent", "authelia"])
def test_a_live_kustomization_decrypts_the_secret_it_generates(tmp_path, role):
    """The named members: the Mullvad account and the OIDC signing key ship this way."""
    out = tmp_path / "out"
    assert homelab_render.cluster(out, [role], None) == 0
    assert (out / "cluster" / role / f"{ENTRIES[role][1]}.sops.bin").is_file()
    flux_docs: list[dict] = as_object_list(
        list(yaml_fast.safe_load_all((out / "flux" / f"{role}.yaml").read_text())),
        role,
    )
    decrypts = {d["metadata"]["name"]: d["spec"].get("decryption") for d in flux_docs}
    # Only the tag whose directory holds the encrypted file decrypts.
    assert {name for name, held in decrypts.items() if held} == {role}
    assert decrypts[role] == {"provider": "sops", "secretRef": {"name": "sops-age"}}


def test_an_entry_of_one_secret_of_whole_secrets_is_clean():
    assert _check({"a-secret.yaml": _secret(a=sentinel(GA), b=sentinel(GA))}) == []


def _is_flagged(text: str, message: str) -> None:
    assert _check({"a.yaml": text}) == [
        f"sops-manifest-entries: fixture/a.yaml {message}"
    ]


def test_an_entry_naming_a_secret_with_no_whole_file_is_flagged():
    _is_flagged(
        _secret(a=sentinel(GA), b=sentinel("fixture_token")),
        "names fixture_token, which has no .sops.bin file; `secret.py set fixture_token` "
        "writes one",
    )


@pytest.mark.parametrize(
    "value", ["plain", f"user:{sentinel(GA)}", sentinel(GA) + sentinel(GA)]
)
def test_a_field_that_is_not_one_whole_secret_is_flagged(value):
    _is_flagged(_secret(a=value), "field a is not the whole value of one secret")


@pytest.mark.parametrize("ending", ["json", "yaml", "yml", "env", "ini"])
def test_a_field_flux_would_decrypt_in_another_format_is_flagged(ending):
    [problem] = _check({"a.yaml": _secret(**{f"key.{ending}": sentinel(GA)})})
    assert f"field key.{ending} ends like a file" in problem


def test_an_entry_rendering_two_documents_is_flagged():
    one = _secret(a=sentinel(GA))
    _is_flagged(
        one + one,
        "renders 2 documents of kinds ['Secret', 'Secret']; an entry renders exactly one "
        "Secret",
    )


def test_an_entry_rendering_a_configmap_is_flagged():
    text = _secret(a=sentinel(GA)).replace("kind: Secret", "kind: ConfigMap")
    assert "renders 1 documents of kinds ['ConfigMap']" in _check({"a.yaml": text})[0]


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
    assert homelab_render.cluster(out, [HA], None, render) == 1
    assert (
        "sops-manifest-entries: home-assistant/secret.yaml" in capsys.readouterr().err
    )
    assert not out.exists()


def _attach(tmp_path, text: str) -> RenderedTag:
    verify = {"job.yaml": "kind: Job\n", KUSTOMIZATION: "resources: [job.yaml]\n"}
    files = {"a.yaml": "kind: Service\n", KUSTOMIZATION: "resources: [a.yaml]\n"}
    tag = RenderedTag(HA, files, {VERIFY: verify})
    (attached,) = attach_secret_files([tag], {HA: {ENTRY: text}}, [HA], tmp_path)
    assert attached.kinds[VERIFY] == verify
    return attached


def test_the_generator_makes_the_secret_the_entry_described(tmp_path):
    (tmp_path / secret_store.VALUES_NAME).mkdir()
    secret_store.whole_file(GA, tmp_path).write_text("ciphertext\n")
    attached = _attach(tmp_path, _secret(b=sentinel(GA), a=sentinel(GA)))
    assert attached.files[f"{GA}.sops.bin"] == "ciphertext\n"
    index = as_object(yaml_fast.safe_load(attached.files[KUSTOMIZATION]), KUSTOMIZATION)
    assert index["resources"] == ["a.yaml"]
    assert index["secretGenerator"] == [
        {
            "name": "x",
            "namespace": "ns",
            "type": "Opaque",
            "files": [f"a={GA}.sops.bin", f"b={GA}.sops.bin"],
            "options": {"disableNameSuffixHash": True, "labels": {"app": "fixture"}},
        }
    ]


def test_a_missing_encrypted_file_is_refused(tmp_path):
    with pytest.raises(RenderRefused, match=f"secret.py set {GA}"):
        _attach(tmp_path, _secret(a=sentinel(GA)))
