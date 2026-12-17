#!/usr/bin/env python3
"""The promote workflow's `images` job: push each rendered image context to GHCR once (D5.4a2).

`homelab-render cluster` writes each of the contexts `k8s/image-builder` builds to
`DIR/images/<name>/`, and each content tag to `DIR/images/tags.json` (D5.4a1,
`scripts/renderer/renderer_lib/images.py`). The `images` job downloads that render and runs:

- `plan OUT`, with no token. It recomputes each context's content tag from its files, by
  image-builder's own rule, and refuses a context whose tag differs from `tags.json`'s, a
  context `tags.json` does not name, and a name with no context.
- `push OUT`, after `docker login`. For each image it reads whether GHCR already serves
  `ghcr.io/danielh2018/<name>:<content tag>`. A served tag is success and is never built
  again: the push-once rule is what makes a content tag immutable, since two builds of one
  context are not byte-identical. An absent tag is built and pushed, then read back with a
  token fetched after the build, and must be served. A build that fails is tried once more,
  and only while GHCR still answers 404 for its tag. Any other registry answer fails that image, so a refusal never
  reads as "absent". A failed image does not stop the others.
- `build OUT`, in CI's `flux_roundtrip` job on a pull request, with no token. It builds each
  image whose content tag GHCR does not serve, without pushing, so a context that cannot build
  is red on the pull request that changes it rather than in `images` after the merge. Any
  answer but 200, a refused anonymous token included, counts as unserved and builds.

It imports the stdlib and `lib.cli_help`, which is stdlib only itself, so the job that holds
`packages: write` installs nothing and imports no renderer code. The plan is
docs/archive/deploy/d5-bulk-move.md, *Images built by CI (D5.4)*.

Run: python3 scripts/deploy_tools/ci_images.py plan out
     python3 scripts/deploy_tools/ci_images.py push out
     python3 scripts/deploy_tools/ci_images.py build out
"""

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from lib.cli_help import ArgumentParser

REGISTRY = "ghcr.io"
OWNER = "danielh2018"
# The repository each package links to, so later pushes from this repo's workflow token reach it.
SOURCE = "https://github.com/DanielH2018/server"
IMAGES_DIR = "images"
TAGS_FILE = "tags.json"
TAG_RE = re.compile(r"sha-[0-9a-f]{12}")
NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
# The cluster nodes are amd64, as the in-cluster build is.
PLATFORM = "linux/amd64"
# Every manifest type a build can push, so a served tag never answers 404 for its type.
ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)
ATTEMPTS = 3
# Seconds between a failed build and its one retry.
BUILD_RETRY_PAUSE_S = 30


class Refused(Exception):
    """The render's contexts and `tags.json` disagree, so nothing may be pushed."""


def content_tag(data: dict[str, str]) -> str:
    """`image_builder_content_tag` over a context's `data`, each file name mapped to its text.

    image-builder computes `sha-` + the first 12 hex of
    `data | dictsort | to_json | hash('sha256')`. `dictsort` orders keys case-insensitively,
    so `app.py` sorts before `Dockerfile`, and `to_json` is `json.dumps` with its defaults.
    """
    pairs = [[key, data[key]] for key in sorted(data, key=str.lower)]
    return "sha-" + hashlib.sha256(json.dumps(pairs).encode()).hexdigest()[:12]


def read_context(context: Path) -> dict[str, str]:
    """The `data` a context directory holds, each file name mapped to its text, byte for byte.

    Raises:
        Refused: The directory holds something other than files, or no Dockerfile.
    """
    data = {}
    for path in sorted(context.iterdir()):
        if not path.is_file() or path.is_symlink():
            raise Refused(f"{path} is not a regular file")
        data[path.name] = path.read_bytes().decode("utf-8")
    if "Dockerfile" not in data:
        raise Refused(f"{context} holds no Dockerfile")
    return data


def plan(out: Path) -> list[tuple[str, str]]:
    """Each image the render in `out` describes, as `(name, content tag)`, sorted by name.

    Raises:
        Refused: `out/images/` or `tags.json` is missing or malformed, the contexts and
            `tags.json` name different images, or a context's files hash to a tag other
            than `tags.json`'s.
    """
    images = out / IMAGES_DIR
    tags_file = images / TAGS_FILE
    if not tags_file.is_file():
        raise Refused(f"{tags_file} is missing, so the render wrote no image contexts")
    tags = json.loads(tags_file.read_text())
    if not isinstance(tags, dict) or not tags:
        raise Refused(f"{tags_file} is not a non-empty map of name to tag")
    contexts = {p.name for p in images.iterdir() if p.is_dir()}
    problems = [
        f"{images / name} has no entry in {TAGS_FILE}"
        for name in sorted(contexts - set(tags))
    ] + [
        f"{TAGS_FILE} names {name}, which has no context"
        for name in sorted(set(tags) - contexts)
    ]
    planned = []
    for name in sorted(contexts & set(tags)):
        tag = tags[name]
        if not NAME_RE.fullmatch(name):
            problems.append(f"{name!r} is not a lowercase image name")
        elif not isinstance(tag, str) or not TAG_RE.fullmatch(tag):
            problems.append(
                f"{TAGS_FILE} gives {name} the tag {tag!r}, not sha-<12 hex>"
            )
        elif (computed := content_tag(read_context(images / name))) != tag:
            problems.append(
                f"{name}'s context hashes to {computed}, and {TAGS_FILE} names {tag}"
            )
        else:
            planned.append((name, tag))
    if problems:
        raise Refused("\n".join(problems))
    return planned


@dataclass(frozen=True)
class Answer:
    """The registry's answer for one tag: the HTTP status, and the digest when it is served."""

    status: int
    digest: str = ""


class Registry:
    """Reads GHCR's manifests for this owner's packages, with the workflow's token or anonymously.

    Args:
        actor: The token's account, or "" to read anonymously with a pull-only token.
        password: The workflow's token.
    """

    def __init__(self, actor: str = "", password: str = "") -> None:
        self._headers = {}
        self._actions = "pull"
        if actor:
            basic = base64.b64encode(f"{actor}:{password}".encode()).decode()
            self._headers = {"Authorization": f"Basic {basic}"}
            self._actions = "pull,push"

    def _open(
        self, request: urllib.request.Request
    ) -> tuple[int, dict[str, str], bytes]:
        """One request, retried on a network error, a 429 or a 5xx."""
        for attempt in range(1, ATTEMPTS + 1):
            try:
                with urllib.request.urlopen(request, timeout=30) as resp:
                    return resp.status, dict(resp.headers), resp.read()
            except urllib.error.HTTPError as exc:
                if exc.code != 429 and exc.code < 500 or attempt == ATTEMPTS:
                    return exc.code, dict(exc.headers), b""
            except urllib.error.URLError:
                if attempt == ATTEMPTS:
                    raise
            time.sleep(2**attempt)
        raise AssertionError("unreachable")

    def _token(self, name: str) -> str:
        """A bearer token for `name`, scoped to push so a package not yet created answers 404.

        An anonymous token is pull-only, and GHCR refuses one for a package not yet created.
        Never cached: the read-back follows a build that can outlast a token issued before it.
        """
        scope = f"repository:{OWNER}/{name}:{self._actions}"
        status, _, body = self._open(
            urllib.request.Request(
                f"https://{REGISTRY}/token?scope={scope}&service={REGISTRY}",
                headers=self._headers,
            )
        )
        token = json.loads(body).get("token", "") if status == 200 else ""
        if not token:
            raise RuntimeError(
                f"{REGISTRY} issued no {self._actions} token for {name} (HTTP {status})"
            )
        return token

    def lookup(self, name: str, tag: str) -> Answer:
        status, headers, _ = self._open(
            urllib.request.Request(
                f"https://{REGISTRY}/v2/{OWNER}/{name}/manifests/{tag}",
                method="HEAD",
                headers={
                    "Authorization": f"Bearer {self._token(name)}",
                    "Accept": ACCEPT,
                },
            )
        )
        lowered = {k.lower(): v for k, v in headers.items()}
        return Answer(
            status, lowered.get("docker-content-digest", "") if status == 200 else ""
        )


def ref(name: str, tag: str) -> str:
    return f"{REGISTRY}/{OWNER}/{name}:{tag}"


def docker_build(
    name: str,
    tag: str,
    context: Path,
    push: bool = True,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> str | None:
    """Build `context` as `name:tag`, pushing it when `push` is set.

    The local image and build cache are pruned afterwards, so every build fits on one runner.

    Args:
        run: Runs each docker command, as `subprocess.run` does; a test's seam.

    Returns:
        None when the build fails, otherwise the digest its metadata names, which is "" when it
        names none.
    """
    with tempfile.TemporaryDirectory() as tmp:
        metadata = Path(tmp) / "metadata.json"
        result = run(
            [
                "docker", "buildx", "build",
                "--platform", PLATFORM,
                "--provenance=false",
                "--label", f"org.opencontainers.image.source={SOURCE}",
                "--tag", ref(name, tag),
                "--metadata-file", str(metadata),
                *(["--push"] if push else []),
                str(context),
            ],
            check=False,
        )  # fmt: skip
        digest = None
        if result.returncode == 0:
            digest = ""
            if metadata.is_file():
                digest = json.loads(metadata.read_text()).get(
                    "containerimage.digest", ""
                )
    run(["docker", "system", "prune", "--all", "--force"], check=False)
    return digest


def _build(
    name: str,
    tag: str,
    context: Path,
    build: Callable[[str, str, Path], str | None],
    settle: Callable[[str | None], bool | None],
    sleep: Callable[[float], None],
) -> bool:
    """Build `name:tag`, building once more when `settle` leaves the first build undecided.

    A failure the registry causes, such as a 5xx on a base pull, can pass by the second build;
    a broken context fails both.

    Args:
        build: Builds one context, as `docker_build` does.
        settle: Maps a build's result to success, failure, or None to build once more.

    Returns:
        What `settle` decided, or False when it left both builds undecided.
    """
    for attempt in (1, 2):
        if attempt == 2:
            print(
                f"::warning::the build of {ref(name, tag)} failed; "
                f"building it once more in {BUILD_RETRY_PAUSE_S}s",
                flush=True,
            )
            sleep(BUILD_RETRY_PAUSE_S)
        print(f"::group::build {ref(name, tag)}", flush=True)
        digest = build(name, tag, context)
        print("::endgroup::", flush=True)
        decided = settle(digest)
        if decided is not None:
            return decided
    return False


def _pushed(
    name: str, tag: str, lookup: Callable[[str, str], Answer]
) -> Callable[[str | None], bool | None]:
    """Whether a build pushed `name:tag`, for `_build`.

    A failed build can still have pushed the tag, and a served tag is never built again, so a
    build without a pushed digest is retried only while GHCR answers 404.
    """

    def settle(digest: str | None) -> bool | None:
        if digest and DIGEST_RE.fullmatch(digest):
            return True
        try:
            answer = lookup(name, tag)
        except OSError, RuntimeError, ValueError:
            return False
        if answer.status != 404:
            return answer.status == 200
        return None

    return settle


def push(
    out: Path,
    lookup: Callable[[str, str], Answer],
    build: Callable[[str, str, Path], str | None],
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Push each image of `out`'s render whose content tag GHCR does not serve.

    Returns:
        One problem per image that failed, empty when every tag is served at the end.

    Raises:
        Refused: `plan` refuses the render, so nothing is looked up or built.
    """
    problems = []
    for name, tag in plan(out):
        try:
            before = lookup(name, tag)
        except (OSError, RuntimeError, ValueError) as exc:
            problems.append(f"{ref(name, tag)}: the registry read failed: {exc}")
            continue
        if before.status == 200:
            print(f"{ref(name, tag)} is already served at {before.digest}; not rebuilt")
            continue
        if before.status != 404:
            problems.append(
                f"{ref(name, tag)}: the registry answered HTTP {before.status}, "
                "so whether the tag exists is unknown and nothing is pushed"
            )
            continue
        context = out / IMAGES_DIR / name
        if not _build(name, tag, context, build, _pushed(name, tag, lookup), sleep):
            problems.append(f"{ref(name, tag)}: the build or its push failed")
            continue
        try:
            after = lookup(name, tag)
        except (OSError, RuntimeError, ValueError) as exc:
            problems.append(f"{ref(name, tag)}: the read-back failed: {exc}")
            continue
        # DECIDED: the read-back requires that GHCR serves the tag, not that it serves the
        # build metadata's digest. The job builds on the runner's default `docker` driver,
        # whose `containerimage.digest` can be the config digest rather than the manifest
        # digest GHCR serves. docker/setup-buildx-action would move the build cache out of
        # reach of the `docker system prune` that lets every build fit on one runner.
        if after.status != 200 or not DIGEST_RE.fullmatch(after.digest):
            problems.append(
                f"{ref(name, tag)}: the build pushed, but the registry answers HTTP "
                f"{after.status} at {after.digest or 'no digest'}"
            )
            continue
        print(f"pushed {ref(name, tag)}; GHCR serves it at {after.digest}")
    return problems


def _built(digest: str | None) -> bool | None:
    """True once a build succeeded, and None to build once more, for `_build`."""
    return True if digest is not None else None


def build(
    out: Path,
    lookup: Callable[[str, str], Answer],
    build_unpushed: Callable[[str, str, Path], str | None],
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Build, without pushing, each image of `out`'s render whose content tag GHCR does not serve.

    Returns:
        One problem per image whose build failed twice, empty when every build succeeded.

    Raises:
        Refused: `plan` refuses the render, so nothing is looked up or built.
    """
    planned = plan(out)
    problems = []
    built = 0
    for name, tag in planned:
        # DECIDED: any answer but 200 builds, where `push` refuses any answer but 404. A build
        # that pushes nothing is safe to repeat, and GHCR refuses an anonymous token for a
        # package not yet created.
        try:
            served = lookup(name, tag).status == 200
        except OSError, RuntimeError, ValueError:
            served = False
        if served:
            continue
        built += 1
        context = out / IMAGES_DIR / name
        if not _build(name, tag, context, build_unpushed, _built, sleep):
            problems.append(f"{ref(name, tag)}: the build failed twice")
    print(
        f"{len(planned)} image contexts: {len(planned) - built} served by GHCR, "
        f"{built - len(problems)} built, {len(problems)} failed"
    )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("command", choices=("plan", "push", "build"))
    parser.add_argument("out", type=Path, help="the render's output directory")
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            for name, tag in plan(args.out):
                print(f"{name} {tag}")
            return 0
        if args.command == "build":
            problems = build(
                args.out,
                Registry().lookup,
                lambda name, tag, context: docker_build(name, tag, context, push=False),
            )
        else:
            registry = Registry(os.environ["GH_ACTOR"], os.environ["GITHUB_TOKEN"])
            problems = push(args.out, registry.lookup, docker_build)
    except Refused as exc:
        print(f"::error::{exc}".replace("\n", "%0A"), file=sys.stderr)
        return 1
    for problem in problems:
        print(f"::error::{problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
