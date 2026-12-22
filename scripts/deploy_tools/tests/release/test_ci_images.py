"""The promote workflow's `images` job computes image-builder's content tag and pins each image.

The tag half compares `ci_images.content_tag` and `derived.content_tag`, the renderer's copy of
the rule, with the tag ansible-core 2.22 computed for one fixture, and then with every context
a real render writes. The push half drives `ci_images.push` with a fake registry and a fake build,
and the check-build half drives `ci_images.build`, which CI runs on a pull request, against
a base render.

Run: uv run pytest scripts/deploy_tools/tests/release/test_ci_images.py
"""

import json
import shutil
import subprocess

import pytest

from deploy_tools import ci_images
from deploy_tools.ci_images import Answer, Refused
from lib.exit_codes import RENDER_OK
from renderer import homelab_render
from renderer.builders import image_context
from renderer.renderer_lib import derived, images

DIGEST = "sha256:" + "ab" * 32
OTHER = "sha256:" + "cd" * 32
SERVED = Answer(200, DIGEST)
NAMED = {"homelab-mcp", "nut"}


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    """A placeholder render of every role that builds an image."""
    root = tmp_path_factory.mktemp("ci-images")
    dotenv = root / "cluster-vars"
    dotenv.write_text("x=ENC[AES256_GCM,data:eA==,type:str]\n")
    code = homelab_render.cluster(
        root / "out",
        images.builder_roles(),
        None,
        cluster_file=dotenv,
    )
    assert code == RENDER_OK
    return root / "out"


@pytest.fixture
def copy(out, tmp_path):
    """A writable copy of the render's `images/`, so a test can damage it."""
    shutil.copytree(out / ci_images.IMAGES_DIR, tmp_path / ci_images.IMAGES_DIR)
    return tmp_path


def test_the_tag_is_the_one_ansible_computed(tmp_path):
    """Mixed-case names, non-ASCII text and a file with no trailing newline.

    The hash orders `app.py` before `Dockerfile` and escapes `é`, and the context gives the
    file its trailing newline. Each is a way a restated hash drifts.
    """
    dockerfile = tmp_path / "Dockerfile.j2"
    dockerfile.write_text("FROM alpine:3.24\nCOPY app.py /\n")
    app = tmp_path / "app.py"
    app.write_text("print('café')")
    variables = {
        "role_path": str(tmp_path),
        "image_builder_dockerfile": str(dockerfile),
        "image_builder_context": {},
        "image_builder_context_files": {str(app): "app.py", str(dockerfile): "Zeta"},
    }
    data = image_context.context_data(variables)
    assert sorted(data) != sorted(data, key=str.lower), (
        "the fixture no longer exercises the hash's case folding"
    )
    # ansible-core 2.22's `Templar` computed this tag from the same files.
    tag = "sha-c41652a23fdc"
    assert ci_images.content_tag(data) == tag
    assert derived.content_tag(data) == tag


def test_every_rendered_context_is_planned_under_its_tags_json_tag(out):
    planned = dict(ci_images.plan(out))
    tags = json.loads((out / images.TAGS_FILE).read_text())
    assert planned == tags
    assert NAMED <= set(planned), f"the render no longer yields {NAMED - set(planned)}"


def test_a_changed_byte_in_a_context_is_refused(copy):
    dockerfile = copy / "images" / "nut" / "Dockerfile"
    dockerfile.write_text(dockerfile.read_text() + "RUN true\n")
    with pytest.raises(Refused, match="nut's context hashes to sha-"):
        ci_images.plan(copy)


def test_a_context_tags_json_does_not_name_is_refused(copy):
    shutil.copytree(copy / "images" / "nut", copy / "images" / "stray")
    with pytest.raises(Refused, match="stray has no entry"):
        ci_images.plan(copy)


def test_a_tags_json_entry_with_no_context_is_refused(copy):
    shutil.rmtree(copy / "images" / "nut")
    with pytest.raises(Refused, match="names nut, which has no context"):
        ci_images.plan(copy)


def test_a_symlink_in_a_context_is_refused(copy):
    (copy / "images" / "nut" / "link").symlink_to("Dockerfile")
    with pytest.raises(Refused, match="link is not a regular file"):
        ci_images.plan(copy)


def test_an_empty_tags_json_is_refused(copy):
    (copy / images.TAGS_FILE).write_text("{}")
    with pytest.raises(Refused, match="not a non-empty map"):
        ci_images.plan(copy)


def test_a_tag_that_is_not_a_string_is_refused(copy):
    tags_file = copy / images.TAGS_FILE
    tags = json.loads(tags_file.read_text())
    tags_file.write_text(json.dumps({**tags, "nut": 5}))
    with pytest.raises(Refused, match="gives nut the tag 5, not sha-"):
        ci_images.plan(copy)


def test_a_render_with_no_images_is_refused(tmp_path):
    with pytest.raises(Refused, match="wrote no image contexts"):
        ci_images.plan(tmp_path)


class Fakes:
    """A registry that answers `held` for a digest and `after` for a tag, and the build.

    The nth build of an image returns `builds[n]`, the last entry once they run out.
    """

    def __init__(
        self,
        held: Answer = SERVED,
        after: Answer = SERVED,
        builds: tuple[str | None, ...] = (DIGEST,),
    ):
        self.held, self.after, self.builds = held, after, builds
        self.built: list[str] = []

    def lookup(self, name: str, reference: str) -> Answer:
        return self.held if reference.startswith("sha256:") else self.after

    def build(self, name: str, tag: str, context) -> str | None:
        assert (context / "Dockerfile").is_file()
        self.built.append(name)
        return self.builds[min(self.built.count(name), len(self.builds)) - 1]


def _images(out) -> list[str]:
    return [f"{name}:{tag}" for name, tag in ci_images.plan(out)]


def _push(out, fakes: Fakes, known=()) -> tuple[dict[str, str], list[str]]:
    return ci_images.push(
        out, dict(known), fakes.lookup, fakes.build, sleep=lambda _: None
    )


def test_a_known_digest_is_reused_and_its_image_is_not_built(out):
    fakes = Fakes(after=Answer(200, OTHER))
    known = dict.fromkeys(_images(out), DIGEST)
    assert _push(out, fakes, known) == (known, [])
    assert fakes.built == []


def test_an_image_with_no_known_digest_is_built_though_its_tag_is_served(out):
    # The default `docker` driver's metadata digest can be the config digest, not the manifest
    # digest GHCR serves, so the served one is recorded.
    fakes = Fakes(after=Answer(200, OTHER))
    nut = next(image for image in _images(out) if image.startswith("nut:"))
    known = {image: DIGEST for image in _images(out) if image != nut}
    assert _push(out, fakes, known) == ({**known, nut: OTHER}, [])
    assert fakes.built == ["nut"]


def test_a_known_digest_the_registry_no_longer_serves_is_built_again(out):
    fakes = Fakes(held=Answer(404), after=Answer(200, OTHER))
    digests, problems = _push(out, fakes, dict.fromkeys(_images(out), DIGEST))
    assert (digests, problems) == (dict.fromkeys(_images(out), OTHER), [])


def test_a_registry_refusal_for_a_known_digest_builds_nothing_and_fails(out):
    fakes = Fakes(held=Answer(403))
    digests, problems = _push(out, fakes, dict.fromkeys(_images(out), DIGEST))
    assert (digests, fakes.built) == ({}, [])
    assert problems and all("HTTP 403" in p for p in problems)


def test_a_build_that_fails_twice_fails_its_image_and_the_others_still_build(out):
    fakes = Fakes(builds=(None,))
    digests, problems = _push(out, fakes)
    assert digests == {}
    assert problems == [
        f"ghcr.io/danielh2018/{image}: the build or its push failed"
        for image in _images(out)
    ]
    assert len(fakes.built) == 2 * len(problems)


def test_a_push_the_registry_does_not_serve_fails(out):
    digests, problems = _push(out, Fakes(after=Answer(404)))
    assert digests == {}
    assert problems and all("but the registry answers HTTP 404" in p for p in problems)


def test_a_push_served_with_no_digest_fails(out):
    digests, problems = _push(out, Fakes(after=Answer(200)))
    assert digests == {}
    assert problems and all("answers HTTP 200 at no digest" in p for p in problems)


class ExpiringRegistry(ci_images.Registry):
    """GHCR's token endpoint and manifests, where a build outlives every token issued before it."""

    def __init__(self):
        super().__init__("actor", "password")
        self.issued = 0
        self.valid: set[str] = set()
        self.served: set[str] = set()

    def _open(self, request):
        url = request.full_url
        if "/token?" in url:
            self.issued += 1
            self.valid.add(f"t{self.issued}")
            return 200, {}, json.dumps({"token": f"t{self.issued}"}).encode()
        bearer = str(request.get_header("Authorization", "")).removeprefix("Bearer ")
        if bearer not in self.valid:
            return 401, {}, b""
        name = url.split("/v2/", 1)[1].split("/")[1]
        if name in self.served:
            return 200, {"Docker-Content-Digest": DIGEST}, b""
        return 404, {}, b""

    def build(self, name: str, tag: str, context) -> str:
        self.valid.clear()
        self.served.add(name)
        return DIGEST


def test_the_read_back_after_a_build_asks_for_a_fresh_token(out):
    registry = ExpiringRegistry()
    known = dict.fromkeys(_images(out), DIGEST)
    digests, problems = ci_images.push(out, known, registry.lookup, registry.build)
    assert (digests, problems) == (known, [])
    assert registry.issued == 2 * len(known)


def _render(out, root, moved=(), dropped=()):
    """A copy of `out`'s render under `root`, each `moved` context changed and retagged."""
    shutil.copytree(out / ci_images.IMAGES_DIR, root / ci_images.IMAGES_DIR)
    images_dir = root / ci_images.IMAGES_DIR
    tags_file = root / images.TAGS_FILE
    tags = json.loads(tags_file.read_text())
    for name in moved:
        dockerfile = images_dir / name / "Dockerfile"
        dockerfile.write_text(dockerfile.read_text() + "RUN true\n")
        tags[name] = ci_images.content_tag(ci_images.read_context(images_dir / name))
    for name in dropped:
        shutil.rmtree(images_dir / name)
        del tags[name]
    tags_file.write_text(json.dumps(tags))
    return root


def _build(head, base, results: dict[str, list[str | None]]) -> tuple[list[str], list]:
    """Run `ci_images.build`, where the nth build of an image returns `results[name][n]`.

    An image `results` does not name builds successfully every time.
    """
    built = []

    def build(name, tag, context):
        assert (context / "Dockerfile").is_file()
        built.append(name)
        answers = results.get(name, [""])
        return answers[min(built.count(name) - 1, len(answers) - 1)]

    problems = ci_images.build(head, base, build, sleep=lambda _: None)
    return problems, built


def test_a_check_build_builds_nothing_the_base_also_renders(out):
    assert _build(out, out, {}) == ([], [])


def test_a_check_build_builds_each_moved_tag_and_each_new_image(out, tmp_path):
    head = _render(out, tmp_path / "head", moved=["nut"])
    base = _render(out, tmp_path / "base", dropped=["homelab-mcp"])
    problems, built = _build(head, base, {})
    assert (problems, sorted(built)) == ([], sorted(NAMED))


def test_a_check_build_that_fails_once_is_built_again(out, tmp_path):
    head = _render(out, tmp_path / "head", moved=["nut"])
    assert _build(head, out, {"nut": [None, ""]}) == ([], ["nut", "nut"])


def test_a_check_build_that_fails_twice_fails_its_image_and_the_others_still_build(
    out, tmp_path
):
    head = _render(out, tmp_path / "head", moved=sorted(NAMED))
    problems, built = _build(head, out, {"nut": [None]})
    tag = dict(ci_images.plan(head))["nut"]
    assert problems == [f"ghcr.io/danielh2018/nut:{tag}: the build failed twice"]
    assert sorted(built) == ["homelab-mcp", "nut", "nut"]


@pytest.mark.parametrize("push", [True, False])
def test_a_build_pushes_only_when_asked_and_succeeds_on_exit_0_without_metadata(
    out, push
):
    commands = []

    def run(argv, check):
        commands.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    context = out / ci_images.IMAGES_DIR / "nut"
    assert ci_images.docker_build("nut", "sha-0", context, push=push, run=run) == ""
    build, prune = commands
    assert build[:3] == ["docker", "buildx", "build"]
    assert ("--push" in build) is push
    assert prune[:3] == ["docker", "system", "prune"]


def test_a_failed_build_returns_none(tmp_path):
    def run(argv, check):
        return subprocess.CompletedProcess(argv, 1)

    assert ci_images.docker_build("nut", "sha-0", tmp_path, push=False, run=run) is None
