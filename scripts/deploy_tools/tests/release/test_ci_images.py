"""The promote workflow's `images` job computes image-builder's content tag and pushes each once.

The tag half compares `ci_images.content_tag` and `derived.content_tag`, the renderer's copy of
the rule, with the tag ansible-core 2.22 computed for one fixture, and then with every context
a real render writes. The push half drives `ci_images.push` with a fake registry and a fake build,
and the check-build half drives `ci_images.build`, which CI runs on a pull request, the same way.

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
    """A registry that answers `before` until a build pushes, then `after`; and the build.

    The nth build of an image returns `digests[n]`, the last entry once they run out. A build
    that returns a digest pushes, and so does a failed one when `failed_build_pushes` is set.
    """

    def __init__(
        self,
        before: Answer,
        after: Answer = SERVED,
        digests: tuple[str, ...] = (DIGEST,),
        failed_build_pushes: bool = False,
    ):
        self.before, self.after, self.digests = before, after, digests
        self.failed_build_pushes = failed_build_pushes
        self.built: list[str] = []
        self.pushed: set[str] = set()

    def lookup(self, name: str, tag: str) -> Answer:
        return self.after if name in self.pushed else self.before

    def build(self, name: str, tag: str, context) -> str:
        assert (context / "Dockerfile").is_file()
        digest = self.digests[min(self.built.count(name), len(self.digests) - 1)]
        self.built.append(name)
        if digest or self.failed_build_pushes:
            self.pushed.add(name)
        return digest


def _push(out, fakes: Fakes) -> list[str]:
    return ci_images.push(out, fakes.lookup, fakes.build, sleep=lambda _: None)


def test_a_served_tag_is_success_and_is_never_rebuilt(out):
    fakes = Fakes(SERVED)
    assert _push(out, fakes) == []
    assert fakes.built == []


def test_an_absent_tag_is_built_pushed_and_read_back(out):
    fakes = Fakes(Answer(404))
    assert _push(out, fakes) == []
    assert set(fakes.built) == set(dict(ci_images.plan(out)))


def test_a_registry_refusal_builds_nothing_and_fails(out):
    fakes = Fakes(Answer(403))
    problems = _push(out, fakes)
    assert fakes.built == []
    assert problems and all("HTTP 403" in p for p in problems)


def test_a_build_that_fails_twice_fails_its_image_and_the_others_still_build(out):
    fakes = Fakes(Answer(404), digests=("",))
    problems = _push(out, fakes)
    assert problems == [
        f"ghcr.io/danielh2018/{name}:{tag}: the build or its push failed"
        for name, tag in ci_images.plan(out)
    ]
    assert len(fakes.built) == 2 * len(problems)


def test_a_build_that_fails_once_is_built_again_and_pushed(out):
    fakes = Fakes(Answer(404), digests=("", DIGEST))
    assert _push(out, fakes) == []
    assert sorted(fakes.built) == sorted(2 * list(dict(ci_images.plan(out))))


def test_a_failed_build_whose_tag_is_served_is_never_built_again(out):
    fakes = Fakes(Answer(404), digests=("",), failed_build_pushes=True)
    assert _push(out, fakes) == []
    assert sorted(fakes.built) == sorted(dict(ci_images.plan(out)))


def test_a_failed_build_whose_tag_answers_neither_200_nor_404_is_not_built_again(out):
    fakes = Fakes(
        Answer(404), after=Answer(503), digests=("",), failed_build_pushes=True
    )
    problems = _push(out, fakes)
    assert problems == [
        f"ghcr.io/danielh2018/{name}:{tag}: the build or its push failed"
        for name, tag in ci_images.plan(out)
    ]
    assert sorted(fakes.built) == sorted(dict(ci_images.plan(out)))


def test_a_push_served_at_another_digest_than_the_build_metadata_names_is_success(out):
    # The default `docker` driver's metadata digest can be the config digest, not the manifest
    # digest GHCR serves.
    fakes = Fakes(Answer(404), after=Answer(200, "sha256:" + "cd" * 32))
    assert _push(out, fakes) == []


def test_a_push_the_registry_does_not_serve_fails(out):
    fakes = Fakes(Answer(404), after=Answer(404))
    problems = _push(out, fakes)
    assert problems and all("but the registry answers HTTP 404" in p for p in problems)


def test_a_push_served_with_no_digest_fails(out):
    fakes = Fakes(Answer(404), after=Answer(200))
    problems = _push(out, fakes)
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
    assert ci_images.push(out, registry.lookup, registry.build) == []
    assert registry.issued == 2 * len(ci_images.plan(out))


def _build(out, lookup, results: dict[str, list[str | None]]) -> tuple[list[str], list]:
    """Run `ci_images.build`, where the nth build of an image returns `results[name][n]`.

    An image `results` does not name builds successfully every time.
    """
    built = []

    def build(name, tag, context):
        assert (context / "Dockerfile").is_file()
        built.append(name)
        answers = results.get(name, [""])
        return answers[min(built.count(name) - 1, len(answers) - 1)]

    problems = ci_images.build(out, lookup, build, sleep=lambda _: None)
    return problems, built


def test_a_check_build_skips_every_served_tag(out):
    problems, built = _build(out, lambda name, tag: SERVED, {})
    assert (problems, built) == ([], [])


def test_a_check_build_builds_every_tag_that_is_not_served(out):
    def lookup(name, tag):
        if name == "nut":
            raise RuntimeError("ghcr.io issued no pull token for nut (HTTP 403)")
        return Answer(404) if name == "homelab-mcp" else SERVED

    problems, built = _build(out, lookup, {})
    assert (problems, sorted(built)) == ([], sorted(NAMED))


def test_a_check_build_that_fails_once_is_built_again(out):
    problems, built = _build(out, lambda name, tag: Answer(404), {"nut": [None, ""]})
    assert problems == []
    assert built.count("nut") == 2


def test_a_check_build_that_fails_twice_fails_its_image_and_the_others_still_build(out):
    problems, built = _build(out, lambda name, tag: Answer(404), {"nut": [None]})
    tag = dict(ci_images.plan(out))["nut"]
    assert problems == [f"ghcr.io/danielh2018/nut:{tag}: the build failed twice"]
    assert set(built) == set(dict(ci_images.plan(out)))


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


class AnonymousRegistry(ci_images.Registry):
    """GHCR's token endpoint and manifests, recording each token request's scope and headers."""

    def __init__(self):
        super().__init__()
        self.token_requests: list[tuple[str, dict]] = []

    def _open(self, request):
        if "/token?" in request.full_url:
            self.token_requests.append((request.full_url, dict(request.headers)))
            return 200, {}, json.dumps({"token": "t"}).encode()
        return 404, {}, b""


def test_a_registry_with_no_actor_asks_for_a_pull_only_token_with_no_credentials():
    registry = AnonymousRegistry()
    assert registry.lookup("nut", "sha-0") == Answer(404)
    [(url, headers)] = registry.token_requests
    assert "scope=repository:danielh2018/nut:pull&" in url
    assert headers == {}
