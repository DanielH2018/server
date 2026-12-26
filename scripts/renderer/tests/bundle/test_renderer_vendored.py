"""H1.1a's renderer support: vendored files, kustomize patches, `prune: false` and a role's timeout.

Every fixture role lives in `tmp_path`, and `attach_vendored` and `bundle_files` take its tree
as `roles`, so no role in the repo needs to vendor anything. ADR-0020 records both rules.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_vendored.py
"""

import pytest

from lib import yaml_fast
from lib.exit_codes import RENDER_OK
from lib.json_types import as_object, as_object_list
from lib.k8s_roles import role_defaults
from lib.tag_kinds import DEFERRED
from renderer import homelab_render, shadow_diff
from renderer.renderer_lib.bundle import bundle_files
from renderer.renderer_lib.cluster import (
    KUSTOMIZATION,
    RenderedTag,
    attach_vendored,
    kustomization_text,
    write_cluster,
)
from renderer.renderer_lib.environment import RenderError
from renderer.renderer_lib.placeholders import apply_placeholders, sentinel

TAG = "metallb"
TIMEOUT = "600s"
# Upstream bytes as a release ships them: CRLF line ends and a `${` Flux must never read.
UPSTREAM = (
    "apiVersion: apps/v1\r\nkind: DaemonSet\r\nmetadata:\r\n  name: speaker\r\n"
    'spec:\r\n  args: ["${NODE}"]\r\n'
)
PATCH = "apiVersion: apps/v1\nkind: DaemonSet\nmetadata:\n  name: speaker\nspec: {}\n"
CONFIG = "kind: ConfigMap\nmetadata:\n  name: config\ndata:\n  value: {value}\n"


def _role(roles, defaults: str = "", vendors: bool = True, builder: str = ""):
    """A fixture role `TAG` under `roles`, vendoring one upstream file and one patch."""
    role = roles / TAG
    (role / "defaults").mkdir(parents=True)
    (role / "defaults" / "main.yml").write_text(defaults or "---\n")
    if builder:
        (role / "builder.py").write_text(builder)
    if vendors:
        (role / "files" / "upstream").mkdir(parents=True)
        (role / "files" / "upstream" / "metallb-native.yaml").write_bytes(
            UPSTREAM.encode()
        )
        (role / "files" / "patches").mkdir()
        (role / "files" / "patches" / "speaker.yaml").write_text(PATCH)
    return roles


def _rendered(value: str = "plain") -> RenderedTag:
    files = {"configmap.yaml": CONFIG.format(value=value)}
    return RenderedTag(TAG, {**files, KUSTOMIZATION: kustomization_text(files)})


def test_a_vendored_file_and_a_patch_render_into_the_kustomization(tmp_path):
    roles = _role(tmp_path / "roles")
    result = apply_placeholders([_rendered()], ("email",))
    [tag] = attach_vendored(result.tags, result.key_sets, roles)
    assert yaml_fast.safe_load(tag.files[KUSTOMIZATION]) == {
        "apiVersion": "kustomize.config.k8s.io/v1beta1",
        "kind": "Kustomization",
        "resources": ["configmap.yaml", "upstream/metallb-native.yaml"],
        "patches": [{"path": "patches/speaker.yaml"}],
    }
    written = write_cluster([tag], tmp_path / "out")
    upstream = tmp_path / "out" / "cluster" / TAG / "upstream" / "metallb-native.yaml"
    assert upstream in written
    assert upstream.read_bytes() == UPSTREAM.encode(), (
        "the vendored bytes reach the cluster unchanged, CRLF and the unescaped ${ included"
    )


def test_a_placeholder_in_a_directory_with_vendored_files_is_refused(tmp_path):
    roles = _role(tmp_path / "roles")
    result = apply_placeholders([_rendered(sentinel("email"))], ("email",))
    with pytest.raises(RenderError, match=r"vendors .* placeholders \['email'\]"):
        attach_vendored(result.tags, result.key_sets, roles)


def _deferred_pair(roles) -> list[tuple[str, bool, str]]:
    """`(name, prune, timeout)` of `TAG` and `TAG-deferred` as a placeholder render writes them."""
    tag = RenderedTag(TAG, _rendered().files, {DEFERRED: _rendered().files})
    result = apply_placeholders([tag], ("email",))
    directories = {n: f for t in result.tags for n, f in t.directories().items()}
    files = bundle_files(directories, result.key_sets, [TAG], TIMEOUT, {}, roles=roles)
    docs: list[dict] = as_object_list(
        list(yaml_fast.safe_load_all(files[f"flux/{TAG}.yaml"])), f"{TAG}.yaml"
    )
    return [
        (d["metadata"]["name"], d["spec"]["prune"], d["spec"]["timeout"]) for d in docs
    ]


def prune_split_problems(pair: list[tuple[str, bool, str]]) -> list[str]:
    """What breaks the prune split for a role setting `flux_prune: false`.

    `flux_prune` reaches `<tag>` alone and `<tag>-deferred` keeps `prune: true`, while the role's
    timeout reaches both (`bundle.flux_files`, its decision marker).
    """
    want = [(TAG, False, "1200s"), (f"{TAG}-deferred", True, "1200s")]
    return [] if pair == want else [f"rendered {pair}, want {want}"]


def test_prune_split_problems_is_clean_on_the_tag_and_its_deferred_directory(tmp_path):
    """`flux` renders `prune: false` and `flux-deferred` renders `prune: true` (ADR-0020)."""
    _role(tmp_path, "flux_prune: false\n", False, 'ROLLOUT_TIMEOUT = "1200s"\n')
    assert prune_split_problems(_deferred_pair(tmp_path)) == []


@pytest.mark.parametrize(
    "defaults, builder",
    [
        ("flux_prune: 'false'\n", ""),
        ("", "ROLLOUT_TIMEOUT = other()\n"),
        ("", "ROLLOUT_TIMEOUT = 600\n"),
        ("", 'ROLLOUT_TIMEOUT = "soon"\n'),
    ],
)
def test_a_field_that_is_not_a_literal_is_a_problem(tmp_path, defaults, builder):
    _role(tmp_path, defaults, vendors=False, builder=builder)
    found, problems = role_defaults([TAG], tmp_path)
    assert found == {}
    assert len(problems) == 1 and problems[0].startswith(f"{TAG}'s ")


# The CLI renders real tags from the repo's roles and reads the vendored files from the
# fixture tree it is handed: littlelink holds no placeholder, and speedtest holds one.
@pytest.fixture
def vendoring(tmp_path):
    """A role tree in which littlelink and speedtest each vendor `UPSTREAM` and `PATCH`."""
    roles = tmp_path / "vendored"
    for tag in ("littlelink", "speedtest"):
        (roles / tag / "files" / "upstream").mkdir(parents=True)
        (roles / tag / "files" / "upstream" / "fixture.yaml").write_bytes(
            UPSTREAM.encode()
        )
        (roles / tag / "files" / "patches").mkdir()
        (roles / tag / "files" / "patches" / "speaker.yaml").write_text(PATCH)
    return roles


def _vendored_into(directory) -> bool:
    kustomization: dict = as_object(
        yaml_fast.safe_load((directory / KUSTOMIZATION).read_text()), KUSTOMIZATION
    )
    upstream = directory / "upstream" / "fixture.yaml"
    return upstream.read_bytes() == UPSTREAM.encode() and {
        "path": "patches/speaker.yaml"
    } in kustomization.get("patches", [])


def test_a_stub_render_writes_the_vendored_files(tmp_path, vendoring):
    stubs = tmp_path / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(stubs)]) == 0
    out = tmp_path / "out"
    code = homelab_render.cluster(out, ["littlelink"], stubs, vendored=vendoring)
    assert code == RENDER_OK
    assert _vendored_into(out / "cluster" / "littlelink")
