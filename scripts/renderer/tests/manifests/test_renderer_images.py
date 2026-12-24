"""D5.4a1: `homelab-render cluster` writes each image context and `DIR/images/tags.json`.

One placeholder render of every builder role, plus littlelink, backs most checks. ical-proxy
is the consumer the checks of D5.4b's GHCR refs read. Each check has a red half.
`scripts/deploy_tools/tests/release/test_ci_images.py` recomputes each tag in `tags.json`
over the files as written.

Run: uv run pytest scripts/renderer/tests/manifests/test_renderer_images.py
"""

import json
import re

import pytest

from dataclasses import replace

from lib import secret_store
from lib.exit_codes import RENDER_BAD_ARGS, RENDER_FAILED, RENDER_OK, RENDER_REFUSED
from deploy_tools import bundle_census, ci_images
from lib import image_digests, yaml_fast
from lib.json_types import as_object
from renderer import homelab_render
from renderer.renderer_lib import cluster, images, placeholders
from renderer.renderer_lib.environment import RenderError
from renderer.shadow_diff import stub_file_text

# The images k8s/image-builder builds; n8n and airflow build two each.
BUILT_IMAGES = frozenset(
    {
        "airflow",
        "bazarr",
        "code-server",
        "crowdsec",
        "home-assistant",
        "homelab-mcp",
        "ical-proxy",
        "jupyterlab",
        "karakeep",
        "lidarr",
        "n8n",
        "n8n-runners",
        "nut",
        "pi-peer-backup",
        "qbittorrent",
        "radarr",
        "sonarr",
        "sports",
        "valheim",
        "vault-mcp",
    }
)
# The builder role whose consumer the GHCR ref checks read.
OWNED = "ical-proxy"
NO_POLICY = re.compile(r"\n *imagePullPolicy: Always")


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    root = tmp_path_factory.mktemp("images")
    dotenv = root / "cluster-vars"
    dotenv.write_text("x=ENC[AES256_GCM,data:eA==,type:str]\n")
    code = homelab_render.cluster(
        root / "out",
        [*images.builder_roles(), "littlelink"],
        None,
        cluster_file=dotenv,
    )
    assert code == RENDER_OK
    return root / "out"


def _tags(out) -> dict[str, str]:
    return json.loads((out / images.TAGS_FILE).read_text())


def _contexts(out) -> set[str]:
    return {p.name for p in (out / images.IMAGES_DIR).iterdir() if p.is_dir()}


def _container(path, name: str) -> dict:
    """The container `name` of the Deployment in `path`."""
    docs: list[dict] = [
        as_object(d, path.name) for d in yaml_fast.safe_load_all(path.read_text()) if d
    ]
    (doc,) = docs
    (found,) = [
        c for c in doc["spec"]["template"]["spec"]["containers"] if c["name"] == name
    ]
    return found


def _directories(out) -> dict[str, dict[str, str]]:
    return {
        d.name: {f.name: f.read_text() for f in d.iterdir() if f.is_file()}
        for d in (out / "cluster").iterdir()
    }


def _nut_pulling_always(out) -> str:
    """nut's rendered Deployment, on GHCR, with its pull policy set back to `Always`."""
    text = (out / "cluster" / "nut" / "deployment.yaml").read_text()
    return text.replace("imagePullPolicy: IfNotPresent", "imagePullPolicy: Always")


def test_the_render_writes_every_context_and_tags_json(out):
    assert set(_tags(out)) == BUILT_IMAGES
    assert _contexts(out) == BUILT_IMAGES
    for name in BUILT_IMAGES:
        assert (out / images.IMAGES_DIR / name / "Dockerfile").is_file(), name


def test_a_render_of_every_target_builds_every_image():
    """A render without `--role` names `select_tags(None)`, which must hold every builder.

    A builder role that left the render targets would drop its context from the full render,
    and from `cluster_vars.py` and `standalone_map.py`, which render the same tag set.
    """
    keys = secret_store.names()
    built = images.render_images(
        placeholders.placeholder_vars(keys), tags=cluster.select_tags(None)
    )
    assert set(built) == BUILT_IMAGES


def test_a_role_render_writes_only_the_contexts_its_roles_build(tmp_path):
    """A consumer reads only its own role's images, so `--role` builds no other."""
    out = tmp_path / "out"
    argv = ["cluster", "--out", str(out), "--role", "pihole", "--role", "n8n"]
    assert homelab_render.main(argv) == RENDER_OK
    assert set(_tags(out)) == _contexts(out) == {"n8n", "n8n-runners"}


def test_a_role_render_that_names_no_builder_writes_no_images(tmp_path):
    out = tmp_path / "out"
    argv = ["cluster", "--out", str(out), "--role", "pihole"]
    assert homelab_render.main(argv) == RENDER_OK
    assert (out / "cluster" / "pihole").is_dir()
    assert not (out / images.IMAGES_DIR).exists()


def test_a_role_that_uses_another_roles_image_renders_that_context_and_names_its_tag(
    tmp_path,
):
    out = tmp_path / "out"
    argv = ["cluster", "--out", str(out), "--role", "authelia"]
    assert homelab_render.main(argv) == RENDER_OK
    assert set(_tags(out)) == _contexts(out) == {"crowdsec"}
    ref = f"{images.GHCR}/crowdsec:{_tags(out)['crowdsec']}"
    agent = _container(
        out / "cluster" / "authelia" / "deployment.yaml", "crowdsec-agent"
    )
    assert agent["image"].startswith(ref)
    stubbed = cluster.render_tag(
        "authelia", placeholders.placeholder_vars(secret_store.names())
    )
    assert ref in stubbed.files["deployment.yaml"]


def test_all_images_writes_every_image_whatever_the_role_names(tmp_path):
    """The publish job renders only the flux-owned tags, and its images job builds every one."""
    out = tmp_path / "out"
    argv = ["cluster", "--out", str(out), "--role", "pihole", "--all-images"]
    assert homelab_render.main(argv) == RENDER_OK
    assert set(_tags(out)) == _contexts(out) == BUILT_IMAGES


def test_all_images_beside_secret_stubs_is_a_usage_error(tmp_path, capsys):
    argv = [
        "cluster",
        "--out",
        str(tmp_path),
        "--all-images",
        "--secret-stubs",
        "s.yml",
    ]
    with pytest.raises(SystemExit) as exc:
        homelab_render.main(argv)
    assert exc.value.code == RENDER_BAD_ARGS
    assert "does not take --secret-stubs" in capsys.readouterr().err


def test_a_shared_only_render_with_all_images_passes_the_images_jobs_plan(tmp_path):
    """The publish job's no-tag render: the `images` job's plan refuses one without tags.json,
    and `publish` needs that job The census still passes the bundle beside it."""
    out = tmp_path / "out"
    argv = ["cluster", "--out", str(out), "--shared-only", "--all-images"]
    assert homelab_render.main(argv) == RENDER_OK
    assert {name for name, _ in ci_images.plan(out)} == BUILT_IMAGES
    assert bundle_census.census(out, []) == []


def test_every_consumer_ref_equals_tags_json(out):
    tags = _tags(out)
    directories = _directories(out)
    named = {
        name
        for files in directories.values()
        for text in files.values()
        for name, tag in tags.items()
        if f"/{name}:{tag}" in text
    }
    assert named == BUILT_IMAGES
    assert images.ref_mismatches(directories, tags) == []


def test_a_consumer_rendered_from_another_tag_map_is_flagged(out):
    """The red half: the consumer names an image no build produced."""
    stubs = {
        **placeholders.placeholder_vars(secret_store.names()),
        "k8s_built_image_tags": {"nut": "sha-000000000000"},
    }
    rendered = cluster.render_tag("nut", stubs)
    problems = images.ref_mismatches({"nut": rendered.files}, _tags(out))
    assert any("sha-000000000000" in p for p in problems), problems


def test_a_matching_ref_and_a_latest_ref_are_clean():
    files = {"d.yaml": "image: r/nut:sha-0123456789ab\nimage: r/n8n:latest\n"}
    tags = {"nut": "sha-0123456789ab", "n8n": "sha-ba9876543210"}
    assert images.ref_mismatches({"nut": files}, tags) == []


def test_no_kustomization_path_reaches_images(out):
    files = {
        p.relative_to(out).as_posix(): p.read_text()
        for p in out.rglob("*")
        if p.is_file() and p.suffix == ".yaml"
    }
    assert "flux/littlelink.yaml" in files
    assert images.paths_into_images(files) == []


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("flux/nut.yaml", "kind: Kustomization\nspec:\n  path: ./images/nut\n"),
        ("flux/nut.yaml", "kind: Kustomization\nspec:\n  path: ./cluster/../images\n"),
        ("cluster/nut/kustomization.yaml", "resources:\n  - ../../images/nut/x.yaml\n"),
        ("flux/nut.yaml", "kind: Kustomization\nspec:\n  path: /images/nut\n"),
        ("flux/kustomization.yaml", "resources:\n  - ../images/nut\n"),
        ("cluster/nut/kustomization.yaml", "components:\n  - ../../images/nut\n"),
        (
            "cluster/nut/kustomization.yaml",
            "patches:\n  - path: ../../images/nut/p.yaml\n",
        ),
    ],
)
def test_a_kustomization_path_into_images_is_flagged(path, text):
    assert images.paths_into_images({path: text}) != []


def test_a_file_that_is_not_yaml_is_not_read():
    # The bundle's README.md is Markdown that a YAML parser rejects.
    assert images.paths_into_images({"README.md": "# Title\n\n- a: b: c\n"}) == []


def test_a_kustomization_path_into_cluster_is_clean():
    files = {
        "flux/nut.yaml": "kind: Kustomization\nspec:\n  path: ./cluster/nut\n",
        "cluster/nut/kustomization.yaml": "resources:\n  - deployment.yaml\n",
    }
    assert images.paths_into_images(files) == []


def test_a_context_that_reads_a_secret_is_flagged():
    keys = secret_store.names()
    leak = images.BuiltImage(
        "nut", {"Dockerfile": f"ENV P={placeholders.sentinel(keys[0])}\n"}, "sha-0"
    )
    with pytest.raises(RenderError, match="reads the secrets"):
        placeholders.render_placeholders([], keys, contexts=lambda *_: {"nut": leak})


def test_an_images_directory_left_by_an_earlier_render_is_flagged(tmp_path):
    out = tmp_path / "out"
    (out / images.IMAGES_DIR).mkdir(parents=True)
    (out / images.TAGS_FILE).write_text("{}\n")
    assert homelab_render.cluster(out, ["speedtest"], None) == RENDER_REFUSED
    assert not (out / "cluster").exists()


def _edited_render(edit):
    """A `render` for `homelab_render.cluster`: the real placeholder render, then `edit`."""

    def render(tags, keys):
        return edit(placeholders.render_placeholders(tags, keys))

    return render


def _refused_writing_nothing(tmp_path, edit) -> None:
    out = tmp_path / "out"
    code = homelab_render.cluster(out, ["nut"], None, render=_edited_render(edit))
    assert code == RENDER_FAILED
    assert not out.exists() or not any(out.iterdir())


def test_a_render_whose_ref_differs_from_tags_json_writes_nothing(tmp_path):
    """The red half end to end: `check_images` must refuse before any write."""

    def retag(result):
        nut = replace(result.images["nut"], tag="sha-000000000000")
        return replace(result, images={**result.images, "nut": nut})

    _refused_writing_nothing(tmp_path, retag)


def test_a_render_whose_kustomization_reaches_images_writes_nothing(tmp_path):
    def reach(result):
        (tag,) = result.tags
        files = {
            **tag.files,
            "kustomization.yaml": "resources:\n  - ../../images/nut\n",
        }
        return replace(result, tags=[replace(tag, files=files)])

    _refused_writing_nothing(tmp_path, reach)


def test_a_flux_owned_consumer_pulls_its_ghcr_tag_if_not_present(out):
    container = _container(out / "cluster" / OWNED / "deployment.yaml", OWNED)
    assert container["image"] == f"ghcr.io/danielh2018/{OWNED}:{_tags(out)[OWNED]}"
    assert container["imagePullPolicy"] == "IfNotPresent"


def test_a_stub_render_points_a_flux_owned_consumer_at_ghcr_as_placeholder_mode_does(
    out, tmp_path
):
    stubs = tmp_path / "stubs.yml"
    stubs.write_text(stub_file_text())
    code = homelab_render.cluster(tmp_path / "out", [OWNED], stubs)
    assert code == RENDER_OK
    path = f"cluster/{OWNED}/deployment.yaml"
    container = _container(tmp_path / "out" / path, OWNED)
    assert container["image"] == f"ghcr.io/danielh2018/{OWNED}:{_tags(out)[OWNED]}"
    assert container["imagePullPolicy"] == "IfNotPresent"
    assert (tmp_path / "out" / path).read_text() == (out / path).read_text()


DIGEST = "sha256:" + "ab" * 32


def _pinned_render(tmp_path, digests) -> int:
    file = tmp_path / "digests.json"
    file.write_text(image_digests.dump(digests))
    argv = ["cluster", "--out", str(tmp_path / "out"), "--role", OWNED, "nut"]
    return homelab_render.main([*argv, "--image-digests", str(file)])


def test_a_render_given_digests_pins_each_ref_and_records_them(out, tmp_path):
    tags = _tags(out)
    digests = {f"{name}:{tags[name]}": DIGEST for name in (OWNED, "nut")}
    unused = {"airflow:sha-000000000000": DIGEST}
    assert _pinned_render(tmp_path, {**digests, **unused}) == RENDER_OK
    root = tmp_path / "out"
    container = _container(root / "cluster" / OWNED / "deployment.yaml", OWNED)
    assert container["image"] == f"ghcr.io/danielh2018/{OWNED}:{tags[OWNED]}@{DIGEST}"
    recorded = image_digests.parse((root / image_digests.BUNDLE_FILE).read_text())
    assert recorded == digests
    probe = root / "cluster" / "nut" / "ghcr-mirror-probe-configmap.yaml"
    doc = as_object(yaml_fast.safe_load(probe.read_text()), probe.name)
    assert as_object(doc["data"], "data")["tag"] == tags["nut"]


@pytest.mark.parametrize(
    "scope", [["--role", "nut"], ["--shared-only", "--all-images"]]
)
def test_a_render_given_no_digest_for_an_image_it_builds_is_refused(tmp_path, scope):
    file = tmp_path / "digests.json"
    file.write_text("{}")
    argv = ["cluster", "--out", str(tmp_path / "out"), "--image-digests", str(file)]
    assert homelab_render.main([*argv, *scope]) == RENDER_FAILED
    assert not (tmp_path / "out").exists()


def test_a_pinned_render_whose_ref_carries_no_digest_writes_nothing(tmp_path):
    def pin(result):
        nut = replace(result.images["nut"], digest=DIGEST)
        return replace(result, images={**result.images, "nut": nut})

    _refused_writing_nothing(tmp_path, pin)


def test_a_pinned_ref_that_pulls_always_is_flagged(out):
    text = images.GHCR_REF.sub(rf"\g<0>@{DIGEST}", _nut_pulling_always(out))
    (problem,) = images.pull_policy_offences({"nut": {"deployment.yaml": text}})
    assert "imagePullPolicy Always," in problem


def test_no_ghcr_ref_in_the_render_pulls_always(out):
    directories = _directories(out)
    refs = {
        ref
        for files in directories.values()
        for text in files.values()
        for ref in images.GHCR_REF.findall(text)
    }
    assert f"ghcr.io/danielh2018/{OWNED}:{_tags(out)[OWNED]}" in refs
    assert images.pull_policy_offences(directories) == []


@pytest.mark.parametrize(
    ("edit", "policy"),
    [(lambda text: text, "Always"), (lambda text: NO_POLICY.sub("", text), "unset")],
)
def test_a_ghcr_ref_that_pulls_always_or_sets_no_policy_is_flagged(out, edit, policy):
    """The red half: nut's Deployment on GHCR with `Always`, or with no policy at all."""
    files = {"nut": {"deployment.yaml": edit(_nut_pulling_always(out))}}
    (problem,) = images.pull_policy_offences(files)
    assert "ghcr.io/danielh2018/nut:sha-" in problem
    assert f"imagePullPolicy {policy}," in problem


def _built(dockerfile: str) -> dict[str, images.BuiltImage]:
    return {"app": images.BuiltImage("app", {"Dockerfile": dockerfile}, "")}


BUILT_REF = f"{images.GHCR}/app:sha-0123456789ab"


@pytest.mark.parametrize(
    "dockerfile",
    [
        "FROM --platform=linux/amd64 base:1\n",
        "FROM alpine:3 AS fetch\nFROM base:1\nCOPY --from=fetch /a /a\n",
        "FROM base:1 AS app\nFROM app\n",
    ],
)
def test_a_built_images_app_image_is_the_base_of_its_last_stage(dockerfile):
    assert images.app_image(f"{BUILT_REF}@{DIGEST}", _built(dockerfile)) == "base:1"


@pytest.mark.parametrize("built", [{}, _built("ARG B\nFROM $B\n"), _built("RUN x\n")])
def test_a_built_image_with_no_known_base_is_refused(built):
    with pytest.raises(RenderError):
        images.app_image(BUILT_REF, built)


def test_the_ghcr_prefix_is_where_ci_images_pushes():
    assert f"{images.GHCR}/nut:sha-0" == ci_images.ref("nut", "sha-0")


def test_a_render_whose_ghcr_ref_pulls_always_writes_nothing(tmp_path):
    """The red half end to end: `check_images` refuses before any write."""

    def to_ghcr_pulling_always(result):
        (tag,) = result.tags
        files = {
            name: text.replace(
                "localhost:5000/nut:", "ghcr.io/danielh2018/nut:"
            ).replace("imagePullPolicy: IfNotPresent", "imagePullPolicy: Always")
            for name, text in tag.files.items()
        }
        return replace(result, tags=[replace(tag, files=files)])

    _refused_writing_nothing(tmp_path, to_ghcr_pulling_always)
