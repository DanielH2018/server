#!/usr/bin/env python3
"""The promote workflow's built images: reuse each one's digest, or push its context to GHCR (D5.4a2).

`homelab-render cluster` writes each of the contexts `k8s/image-builder` builds to
`DIR/images/<name>/`, and each content tag to `DIR/images/tags.json` (D5.4a1,
`scripts/renderer/renderer_lib/images.py`). These commands read that render:

- `reuse OUT`, in the `contexts` job, with a token that can only pull. When
  `OUT/known-digests.json` names every image of the render and GHCR serves each digest, it
  writes `OUT/image-digests.json`, and that job renders the bundle without the `images` job.
  Anything else writes no file and exits 0, so `images` settles the render.
- `plan OUT`, in the `images` job, with no token. It recomputes each context's content tag from its files, by
  image-builder's own rule, and refuses a context whose tag differs from `tags.json`'s, a
  context `tags.json` does not name, and a name with no context.
- `push OUT`, in the `images` job, after `docker login`. `OUT/known-digests.json` names the digest a signed bundle
  recorded for each image (`promote.py known-digests`). An image it names is reused at that
  digest once GHCR serves it. Every other image is built and pushed, whatever its content tag
  names in the registry, and settles at the digest its build names once GHCR serves that
  digest. A build that fails is tried once more. A failed image does not stop the others.
  `push` writes the digest of every image to `OUT/image-digests.json`, which the render pins
  each ref by.
- `build OUT --base BASE`, in CI's `flux_roundtrip` job on a pull request, with no token.
  BASE is the base commit's render. It builds, without pushing, each image whose name and
  content tag BASE does not also hold, so a context that cannot build is red on the pull
  request that moves its tag rather than in `images` after the merge.

It imports the stdlib, `lib.cli_help` and `lib.image_digests`, which are stdlib only
themselves, so the job that holds `packages: write` installs nothing and imports no renderer code.
k8s/roles/image-builder/CLAUDE.md, *Flux-owned roles*, has the rules.

Run: python3 scripts/deploy_tools/ci_images.py plan out
     python3 scripts/deploy_tools/ci_images.py push out
     uv run python scripts/deploy_tools/ci_images.py reuse out
     python3 scripts/deploy_tools/ci_images.py build out --base base-out
"""

import base64
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lib import image_digests
from lib.cli_help import ArgumentParser
from lib.image_digests import DIGEST_RE

REGISTRY = "ghcr.io"
OWNER = "danielh2018"
# The repository each package links to, so later pushes from this repo's workflow token reach it.
SOURCE = "https://github.com/DanielH2018/server"
IMAGES_DIR = "images"
TAGS_FILE = "tags.json"
TAG_RE = re.compile(r"sha-[0-9a-f]{12}")
NAME_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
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
# How many registry reads `reuse` holds open at once.
READERS = 8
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

    A file in a subfolder is named by its path from `context`, such as `dags/a.py`.

    Raises:
        Refused: The directory holds a symlink or another non-file, or no Dockerfile.
    """
    data = {}
    for path in sorted(context.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        if not path.is_file() or path.is_symlink():
            raise Refused(f"{path} is not a regular file")
        data[path.relative_to(context).as_posix()] = path.read_bytes().decode("utf-8")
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


class Registry:
    """Reads GHCR's manifests for this owner's packages with the workflow's own token.

    Args:
        scope: The registry actions each token asks for. A job whose workflow token cannot
            write packages asks for `pull` alone.
    """

    def __init__(self, actor: str, password: str, scope: str = "pull,push") -> None:
        self._basic = base64.b64encode(f"{actor}:{password}".encode()).decode()
        self._scope = scope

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
            except (OSError, http.client.HTTPException) as exc:
                if attempt == ATTEMPTS:
                    raise OSError(repr(exc)) from exc
            time.sleep(2**attempt)
        raise AssertionError("unreachable")

    def _token(self, name: str) -> str:
        """A bearer token for `name`. The push scope makes a package not yet created answer 404.

        Never cached: the read-back follows a build that can outlast a token issued before it.
        """
        scope = f"repository:{OWNER}/{name}:{self._scope}"
        status, _, body = self._open(
            urllib.request.Request(
                f"https://{REGISTRY}/token?scope={scope}&service={REGISTRY}",
                headers={"Authorization": f"Basic {self._basic}"},
            )
        )
        token = json.loads(body).get("token", "") if status == 200 else ""
        if not token:
            raise RuntimeError(
                f"{REGISTRY} issued no {self._scope} token for {name} (HTTP {status})"
            )
        return token

    def status(self, name: str, digest: str) -> int:
        """The HTTP status the registry answers for `name` at `digest`, 200 when it is served."""
        status, _, _ = self._open(
            urllib.request.Request(
                f"https://{REGISTRY}/v2/{OWNER}/{name}/manifests/{digest}",
                method="HEAD",
                headers={
                    "Authorization": f"Bearer {self._token(name)}",
                    "Accept": ACCEPT,
                },
            )
        )
        return status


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
    sleep: Callable[[float], None],
) -> str | None:
    """Build `name:tag`, building once more when the first build fails.

    A failure the registry causes, such as a 5xx on a base pull, can pass by the second build;
    a broken context fails both.

    Args:
        build: Builds one context, as `docker_build` does.

    Returns:
        The digest the build's metadata names, which is "" when it names none, or None when
        both builds failed.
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
        if digest is not None:
            return digest
    return None


def reuse(
    out: Path, known: Mapping[str, str], status: Callable[[str, str], int]
) -> dict[str, str] | None:
    """The digest of each image of `out`'s render, when none of them needs a build.

    Args:
        known: The digest a signed bundle recorded for each `<name>:<content tag>`.
        status: The HTTP status for a name and a digest, as `Registry.status` reads it. Several
            threads call it at once.

    Returns:
        None when `known` lacks an image, or the registry does not answer 200 for its digest.

    Raises:
        Refused: `plan` refuses the render.
    """
    images = [(name, f"{name}:{tag}") for name, tag in plan(out)]
    if new := [image for _, image in images if image not in known]:
        print(
            f"no signed bundle records {', '.join(new)}, so the images job settles them"
        )
        return None

    def answer(image: tuple[str, str]) -> int | Exception:
        try:
            return status(image[0], known[image[1]])
        except (OSError, RuntimeError, ValueError) as exc:
            return exc

    with ThreadPoolExecutor(max_workers=READERS) as pool:
        answers = list(pool.map(answer, images))
    unserved = [
        f"{known[image]} of {image} answered {got}"
        for (_, image), got in zip(images, answers, strict=True)
        if got != 200
    ]
    if unserved:
        print(f"the images job settles this render: {'; '.join(unserved)}")
        return None
    return {image: known[image] for _, image in images}


def push(
    out: Path,
    known: Mapping[str, str],
    status: Callable[[str, str], int],
    build: Callable[[str, str, Path], str | None],
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[dict[str, str], list[str]]:
    """Settle the digest of each image of `out`'s render, pushing each one `known` does not name.

    Args:
        known: The digest a signed bundle recorded for each `<name>:<content tag>`.
        status: The HTTP status for a name and a digest, as `Registry.status` reads it.

    Returns:
        The digest of each image, and one problem per image that has none.

    Raises:
        Refused: `plan` refuses the render, so nothing is looked up or built.
    """
    digests, problems = {}, []
    for name, tag in plan(out):
        image = f"{name}:{tag}"
        if image in known:
            try:
                held = status(name, known[image])
            except (OSError, RuntimeError, ValueError) as exc:
                problems.append(f"{ref(name, tag)}: the registry read failed: {exc}")
                continue
            if held == 200:
                print(f"{ref(name, tag)} is reused at {known[image]}")
                digests[image] = known[image]
                continue
            if held != 404:
                problems.append(
                    f"{ref(name, tag)}: the registry answered HTTP {held} for "
                    f"{known[image]}, so whether it is served is unknown"
                )
                continue
        built = _build(name, tag, out / IMAGES_DIR / name, build, sleep)
        if built is None:
            problems.append(f"{ref(name, tag)}: the build or its push failed")
            continue
        # DECIDED: the pin is the digest the build names, not the one its tag serves, because a tag
        # can move after the push. A docker driver that names the config digest fails the read-back.
        if not DIGEST_RE.fullmatch(built):
            problems.append(f"{ref(name, tag)}: the build pushed, but names no digest")
            continue
        try:
            served = status(name, built)
        except (OSError, RuntimeError, ValueError) as exc:
            problems.append(f"{ref(name, tag)}: the read-back failed: {exc}")
            continue
        if served != 200:
            problems.append(
                f"{ref(name, tag)}: the build pushed, but the registry answers HTTP "
                f"{served} for {built}"
            )
            continue
        print(f"pushed {ref(name, tag)} at {built}")
        digests[image] = built
    return digests, problems


def build(
    out: Path,
    base: Path,
    build_unpushed: Callable[[str, str, Path], str | None],
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Build, without pushing, each image of `out`'s render whose tag `base`'s render lacks.

    Args:
        base: The render of the commit `out`'s change is diffed against.

    Returns:
        One problem per image whose build failed twice, empty when every build succeeded.

    Raises:
        Refused: `plan` refuses either render, so nothing is built.
    """
    # DECIDED: a tag the base also names is never built here, even when no bundle records it
    # yet. That tag is the base's to build, so a broken context on master cannot turn every
    # other pull request red.
    unchanged = set(plan(base))
    moved = [image for image in plan(out) if image not in unchanged]
    problems = [
        f"{ref(name, tag)}: the build failed twice"
        for name, tag in moved
        if _build(name, tag, out / IMAGES_DIR / name, build_unpushed, sleep) is None
    ]
    print(
        f"{len(moved)} image contexts moved: {len(moved) - len(problems)} built, "
        f"{len(problems)} failed"
    )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("command", choices=("reuse", "plan", "push", "build"))
    parser.add_argument("out", type=Path, help="the render's output directory")
    parser.add_argument(
        "--base",
        type=Path,
        help="build only: the base commit's render output directory",
    )
    args = parser.parse_args(argv)
    if (args.command == "build") != (args.base is not None):
        parser.error("--base goes with build, and only with build")
    try:
        if args.command == "plan":
            for name, tag in plan(args.out):
                print(f"{name} {tag}")
            return 0
        if args.command == "reuse":
            known = image_digests.load(str(args.out / image_digests.KNOWN_FILE))
            registry = Registry(
                os.environ["GH_ACTOR"], os.environ["GITHUB_TOKEN"], scope="pull"
            )
            if reused := reuse(args.out, known, registry.status):
                (args.out / image_digests.PUSHED_FILE).write_text(
                    image_digests.dump(reused)
                )
                print(f"every image is reused: {len(reused)} digests")
            return 0
        if args.command == "build":
            problems = build(
                args.out,
                args.base,
                lambda name, tag, context: docker_build(name, tag, context, push=False),
            )
        else:
            registry = Registry(os.environ["GH_ACTOR"], os.environ["GITHUB_TOKEN"])
            known = image_digests.parse(
                (args.out / image_digests.KNOWN_FILE).read_text()
            )
            digests, problems = push(args.out, known, registry.status, docker_build)
            if not problems:
                (args.out / image_digests.PUSHED_FILE).write_text(
                    image_digests.dump(digests)
                )
    except (Refused, OSError, ValueError) as exc:
        print(f"::error::{exc}".replace("\n", "%0A"), file=sys.stderr)
        return 1
    for problem in problems:
        print(f"::error::{problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
