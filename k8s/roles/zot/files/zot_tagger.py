#!/usr/bin/env python3
"""Hold every image the cluster names in zot, by tagging it `keep-<digest hex>`.

zot's retention keeps a `keep-` tag with no count (`builder.py:zot_config`), and
removes any other untagged manifest once it is past `retention.delay` and outside the newest
`zot_k8s_keep_versions`. A digest-pinned image is cached untagged, so without a `keep-` tag zot deletes it
while a pod still runs it. A node cold-starting during a WAN outage could then not pull it.

Each run first waits for zot to answer `GET /v2/`, for up to `ZOT_WAIT_SECONDS`. A run the
CronJob catches up at boot can start before zot is Ready, and one refused GET would fail it. A
zot that never answers still fails the run before it reads the cluster. Then it does three
things:

1. Reads every `image` and `imageID` in pods, Deployments, StatefulSets, DaemonSets, CronJobs
   and Jobs across all namespaces. It keeps each ref on an upstream that `ZOT_UPSTREAMS` names,
   mapped to zot's path for it: `lscr.io/linuxserver/x` is `lscr/linuxserver/x`, and
   `docker.io` `alpine` is `dockerhub/library/alpine`.
2. Resolves each ref to a digest: the ref's own digest, else a pod's `imageID` for that tag,
   else zot's answer for the tag. zot asks upstream on every GET by tag, so the last is only for
   a workload with no pod. It then GETs that digest's manifest from zot, which syncs the image if
   zot lacks it, and tags the manifest and its `ZOT_PLATFORM` child. Other children are not
   tagged: zot syncs a child on its first GET, and no node runs another platform. Each
   upstream syncs at most `ZOT_NEW_PER_RUN` digests that carry no `keep-` tag yet, and the
   rest wait for a later run. Docker Hub allows 100 anonymous manifest GETs an hour, and a
   sync spends two, from the quota the nodes' own pulls share.
3. Deletes each `keep-` tag whose digest is not in step 2's set for its repository. zot keeps
   the manifest while it is among the newest untagged ones it counts, or younger than
   `retention.delay` counted from when the repository first stored it. The sweep touches only
   repositories under an upstream's prefix, so a local repository such as break-glass's is
   never read. It skips a repository in which any ref failed or waited, so a digest such a
   ref still protects is never untagged. It skips the whole sweep when step 1 found no ref, and
   until every Kustomization not suspended in git has applied the last-good release. A promotion
   that is still being verified, or that failed, runs other images than last-good names, and a
   reset goes back to last-good's. Their `keep-` tags date from when they ran, so leaving the
   tags alone holds them.

Every connection goes through `flux_job_connect`. The API server's CA reaches `urlopen`
through `SSL_CERT_FILE`, which the CronJob sets.

Usage:

    python3 /jobs/zot_tagger.py

`ZOT_URL` is zot's base URL, and `ZOT_USER` and `ZOT_PASSWORD` the credential zot requires
for a tag's PUT or DELETE. `ZOT_UPSTREAMS` is a JSON object from each upstream's registry
host to its zot prefix. `ZOT_PLATFORM` is the `os/architecture` of the nodes.
`ZOT_NEW_PER_RUN` is step 2's cap. Exit 0 means every ref is tagged or waits for a later run,
and every stale tag is gone. Exit 1 means a read, a tag or a delete failed; one
stdout line names each failure, and the last line counts the run. `-h` and `--help` print this
text and exit 0.
"""

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from flux_job_connect import Request, open_url

API = "https://kubernetes.default.svc"
TOKEN_FILE = "/var/run/secrets/kubernetes.io/serviceaccount/token"
# The seconds each API call may take. `open_url` retries a refused connect on top.
API_TIMEOUT = 30
# The seconds a zot call may take: a GET of a manifest zot lacks returns once the whole image has
# synced, which `syncTimeout` in builder.py:zot_config bounds at the same figure.
ZOT_TIMEOUT = 1800
# How long a run keeps starting tries of zot's `GET /v2/`, each try's socket timeout, and the
# pause after a failed try. One try is one `open_url` call, which retries a refused connect for
# its own 60s, so a run waits at most about 150s: inside the Job's deadline less ZOT_TIMEOUT.
ZOT_WAIT_SECONDS = 80
PROBE_TIMEOUT = 10
PROBE_PAUSE = 5
KEEP = "keep-"
KEEP_TAG = re.compile(r"keep-([0-9a-f]{64})")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# The list paths step 1 reads, every namespace at once.
WORKLOADS = (
    "/api/v1/pods",
    "/apis/apps/v1/deployments",
    "/apis/apps/v1/statefulsets",
    "/apis/apps/v1/daemonsets",
    "/apis/batch/v1/cronjobs",
    "/apis/batch/v1/jobs",
)
OCI_REPOSITORIES = "/apis/source.toolkit.fluxcd.io/v1/ocirepositories"
KUSTOMIZATIONS = "/apis/kustomize.toolkit.fluxcd.io/v1/kustomizations"
# The OCIRepository every Kustomization applies, and the one that follows the last-good release.
SOURCE, LAST_GOOD = "homelab", "last-good"
# docker.io's other names; containerd reports `docker.io`.
DOCKER_HUB_ALIASES = {
    "index.docker.io": "docker.io",
    "registry-1.docker.io": "docker.io",
}
ACCEPT = ",".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)


class Failed(Exception):
    """A call failed; the message says which and why."""


@dataclass(frozen=True)
class Ref:
    """One image reference, in zot's namespace.

    Attributes:
        repo: zot's repository path, under the upstream's prefix.
        tag: The tag, or None.
        digest: The `sha256:` digest, or None.
    """

    repo: str
    tag: str | None
    digest: str | None


def parse_ref(image: str, upstreams: Mapping[str, str]) -> Ref | None:
    """`image` as zot's Ref, or None when it names no upstream in `upstreams`.

    A first path component holding `.` or `:`, or `localhost`, is a registry host; anything
    else is on docker.io, where a one-component name is under `library/`.
    """
    if DIGEST.fullmatch(image):
        return None
    name, _, digest = image.partition("@")
    if DIGEST.fullmatch(digest) is None:
        digest = ""
    first, slash, rest = name.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost"):
        host, path = DOCKER_HUB_ALIASES.get(first, first), rest
    else:
        host, path = "docker.io", name
    if host not in upstreams or not path:
        return None
    repo, colon, tag = path.rpartition(":")
    if not colon:
        repo, tag = path, ""
    if not tag and not digest:
        tag = "latest"
    if host == "docker.io" and "/" not in repo:
        repo = f"library/{repo}"
    return Ref(f"{upstreams[host]}/{repo}", tag or None, digest or None)


def images(document: object) -> Iterator[str]:
    """Every string under an `image` or `imageID` key, at any depth of `document`."""
    if isinstance(document, Mapping):
        for key, value in document.items():
            if key in ("image", "imageID") and isinstance(value, str):
                yield value
            else:
                yield from images(value)
    elif isinstance(document, list):
        for item in document:
            yield from images(item)


def pod_digests(
    pods: Iterable[Mapping], upstreams: Mapping[str, str]
) -> dict[tuple[str, str], str]:
    """The digest each running `(repo, tag)` resolved to, from the pods' container statuses."""
    resolved = {}
    for pod in pods:
        status = pod.get("status") or {}
        for kind in ("initContainerStatuses", "containerStatuses"):
            for container in status.get(kind) or []:
                named = parse_ref(container.get("image") or "", upstreams)
                ran = parse_ref(container.get("imageID") or "", upstreams)
                if named and named.tag and ran and ran.digest:
                    resolved[(named.repo, named.tag)] = ran.digest
    return resolved


class Http:
    """One server, as JSON-or-bytes calls.

    Attributes:
        base: The server's URL.
        headers: Sent on every call.
        timeout: The seconds a call may take.
        opener: Opens a `Request`; `open_url` unless a test passes its own.
    """

    def __init__(
        self,
        base: str,
        headers: Mapping[str, str],
        timeout: int,
        opener: Callable = open_url,
    ) -> None:
        self.base = base.rstrip("/")
        self.headers = dict(headers)
        self.timeout = timeout
        self.opener = opener

    def call(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: int | None = None,
    ) -> tuple[int, Mapping[str, str], bytes]:
        """`method` on `path`; the status, the reply's headers and its body.

        `timeout` replaces `self.timeout` for this call.
        """
        request = Request(
            self.base + path,
            data=body,
            headers={**self.headers, **(headers or {})},
            method=method,
        )
        try:
            with self.opener(request, timeout=timeout or self.timeout) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, dict(err.headers or {}), err.read()
        except OSError as err:
            raise Failed(f"{method} {path} failed: {err}") from err


def listed(kube: Http, path: str) -> list[dict]:
    """The items of the list at `path`."""
    status, _, body = kube.call("GET", path)
    if status != 200:
        raise Failed(f"listing {path} answered HTTP {status}")
    return list(json.loads(body).get("items") or [])


def revision_digest(revision: str | None) -> str:
    """The digest of a Flux revision such as `prod@sha256:<hex>`, or "" when it has none."""
    return (revision or "").partition("@")[2]


def suspended_in_git(kustomization: Mapping) -> bool:
    """Whether a role's `flux_suspend` holds this Kustomization, and not a hand suspend."""
    return bool(kustomization["spec"].get("suspend")) and any(
        entry["manager"] == "kustomize-controller"
        and "f:suspend" in entry.get("fieldsV1", {}).get("f:spec", {})
        for entry in kustomization["metadata"]["managedFields"]
    )


def on_last_good(
    repositories: Iterable[Mapping], kustomizations: Iterable[Mapping]
) -> bool:
    """Whether every Kustomization that follows SOURCE has applied the last-good release.

    An absent repository, or one with no artifact, reads as False. A Kustomization suspended in
    git is left out: it applies nothing, and the promote gates refuse a change to its render, so it
    runs the images last-good names. A hand suspend is not left out, because it can hold a failed
    release's images while last-good names others.
    """
    fetched = {
        item["metadata"]["name"]: revision_digest(
            ((item.get("status") or {}).get("artifact") or {}).get("revision")
        )
        for item in repositories
    }
    applied = {
        revision_digest((item.get("status") or {}).get("lastAppliedRevision"))
        for item in kustomizations
        if item["spec"]["sourceRef"]["name"] == SOURCE and not suspended_in_git(item)
    }
    good = fetched.get(LAST_GOOD)
    return bool(good) and fetched.get(SOURCE) == good and applied == {good}


@dataclass
class Manifest:
    """A manifest as zot serves it: its media type, digest and exact bytes."""

    media_type: str
    digest: str
    body: bytes

    def child(self, platform: str) -> str | None:
        """The digest of this index's child for `os/architecture`, or None."""
        os_name, _, arch = platform.partition("/")
        for entry in json.loads(self.body).get("manifests") or []:
            spec = entry.get("platform") or {}
            if spec.get("os") == os_name and spec.get("architecture") == arch:
                return entry.get("digest")
        return None


class Zot:
    """zot's distribution API, as the six calls the tagger makes.

    Attributes:
        http: zot's server.
        sleep: Waits between two tries of `wait`; a test passes its own.
        clock: A monotonic clock for `wait`; a test passes its own.
    """

    def __init__(
        self,
        http: Http,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.http = http
        self.sleep = sleep
        self.clock = clock

    def wait(self) -> None:
        """Return once `GET /v2/` answers 200, trying for up to ZOT_WAIT_SECONDS.

        Raises:
            Failed: zot had not answered 200 by then; the message carries the last try's error.
        """
        deadline = self.clock() + ZOT_WAIT_SECONDS
        while True:
            try:
                status, _, _ = self.http.call("GET", "/v2/", timeout=PROBE_TIMEOUT)
                if status == 200:
                    return
                error = f"GET /v2/ answered HTTP {status}"
            except Failed as err:
                error = str(err)
            if self.clock() >= deadline:
                raise Failed(f"zot did not answer GET /v2/: {error}")
            self.sleep(PROBE_PAUSE)

    def manifest(self, repo: str, reference: str) -> Manifest:
        """`repo`'s manifest for a tag or digest; zot syncs it first if it lacks it."""
        status, headers, body = self.http.call(
            "GET", f"/v2/{repo}/manifests/{reference}", headers={"Accept": ACCEPT}
        )
        if status != 200:
            raise Failed(f"GET {repo}:{reference} answered HTTP {status}")
        lower = {key.lower(): value for key, value in headers.items()}
        digest = lower.get("docker-content-digest", "")
        if DIGEST.fullmatch(digest) is None:
            raise Failed(f"GET {repo}:{reference} named no digest")
        return Manifest(lower.get("content-type", "").split(";")[0], digest, body)

    def tags(self, repo: str) -> list[str]:
        """`repo`'s tags; none for a repository zot does not hold."""
        status, _, body = self.http.call("GET", f"/v2/{repo}/tags/list")
        if status == 404:
            return []
        if status != 200:
            raise Failed(f"listing {repo}'s tags answered HTTP {status}")
        return list(json.loads(body).get("tags") or [])

    def tag(self, repo: str, tag: str, manifest: Manifest) -> None:
        """Push `manifest`'s exact bytes under `tag`, so the tag names the same digest."""
        status, _, _ = self.http.call(
            "PUT",
            f"/v2/{repo}/manifests/{tag}",
            body=manifest.body,
            headers={"Content-Type": manifest.media_type},
        )
        if status != 201:
            raise Failed(f"tagging {repo}:{tag} answered HTTP {status}")

    def untag(self, repo: str, tag: str) -> None:
        """Remove `tag`; zot keeps the manifest it named."""
        status, _, _ = self.http.call("DELETE", f"/v2/{repo}/manifests/{tag}")
        if status not in (202, 404):
            raise Failed(f"deleting {repo}:{tag} answered HTTP {status}")

    def repositories(self) -> list[str]:
        """Every repository zot holds."""
        status, _, body = self.http.call("GET", "/v2/_catalog")
        if status != 200:
            raise Failed(f"listing zot's repositories answered HTTP {status}")
        return list(json.loads(body).get("repositories") or [])


@dataclass
class Run:
    """What one run held, tagged, untagged, deferred and failed at.

    Attributes:
        live: Each repository's digests that a live ref names, with their platform children.
        tags: Each repository's tags, read once per run and kept current as the run tags.
        budget: How many more refs zot lacks each upstream prefix may sync this run.
        unswept: The repositories the sweep skips: one a ref failed or was deferred in.
    """

    budget: dict[str, int]
    live: dict[str, set[str]] = field(default_factory=dict)
    tags: dict[str, set[str]] = field(default_factory=dict)
    unswept: set[str] = field(default_factory=set)
    tagged: int = 0
    untagged: int = 0
    deferred: int = 0
    failures: list[str] = field(default_factory=list)

    def fail(self, repo: str | None, message: str) -> None:
        self.failures.append(message)
        print(f"failed: {message}")
        if repo is not None:
            self.unswept.add(repo)

    def repo_tags(self, zot: "Zot", repo: str) -> set[str]:
        if repo not in self.tags:
            self.tags[repo] = set(zot.tags(repo))
        return self.tags[repo]

    def admit(self, zot: "Zot", repo: str, digest: str) -> bool:
        """Whether `digest` may be tagged this run: zot holds it, or its upstream has budget."""
        if keep_tag(digest) in self.repo_tags(zot, repo):
            return True
        prefix = repo.partition("/")[0]
        if self.budget.get(prefix, 0) > 0:
            self.budget[prefix] -= 1
            return True
        self.deferred += 1
        self.unswept.add(repo)
        return False


def keep_tag(digest: str) -> str:
    return KEEP + digest.removeprefix("sha256:")


def protect(zot: Zot, run: Run, repo: str, digest: str, platform: str) -> None:
    """Tag `digest` and its `platform` child in `repo`, and add both to the live set."""
    existing = run.repo_tags(zot, repo)
    index = zot.manifest(repo, digest)
    wanted: list[tuple[str, Manifest | None]] = [(digest, index)]
    child = index.child(platform)
    if child is not None:
        wanted.append((child, None))
    for each, manifest in wanted:
        run.live.setdefault(repo, set()).add(each)
        tag = keep_tag(each)
        if tag in existing:
            continue
        zot.tag(repo, tag, manifest or zot.manifest(repo, each))
        existing.add(tag)
        run.tagged += 1


def sweep(zot: Zot, run: Run, prefixes: Iterable[str]) -> None:
    """Untag each `keep-` tag whose digest no live ref names, outside `run.unswept`."""
    roots = tuple(f"{prefix}/" for prefix in prefixes)
    for repo in zot.repositories():
        if not repo.startswith(roots) or repo in run.unswept:
            continue
        live = run.live.get(repo, set())
        for tag in zot.tags(repo):
            match = KEEP_TAG.fullmatch(tag)
            if match is None or f"sha256:{match.group(1)}" in live:
                continue
            zot.untag(repo, tag)
            run.untagged += 1


def tag_cluster(
    kube: Http,
    zot: Zot,
    upstreams: Mapping[str, str],
    platform: str,
    new_per_run: int,
) -> Run:
    """One run's three steps; the module docstring has what each does."""
    run = Run({prefix: new_per_run for prefix in upstreams.values()})
    lists = {path: listed(kube, path) for path in WORKLOADS}
    # Read after the workloads: a promotion between the two reads then skips the sweep.
    settled = on_last_good(listed(kube, OCI_REPOSITORIES), listed(kube, KUSTOMIZATIONS))
    resolved = pod_digests(lists["/api/v1/pods"], upstreams)
    refs = {ref for image in images(lists) if (ref := parse_ref(image, upstreams))}
    for ref in sorted(refs, key=lambda r: (r.repo, r.tag or "", r.digest or "")):
        digest = ref.digest or resolved.get((ref.repo, ref.tag or ""))
        try:
            if digest is None:
                digest = zot.manifest(ref.repo, ref.tag or "").digest
            if run.admit(zot, ref.repo, digest):
                protect(zot, run, ref.repo, digest, platform)
        except Failed as err:
            run.fail(ref.repo, str(err))
    if not refs:
        run.fail(None, "no workload names an upstream image; the sweep is skipped")
        return run
    if settled:
        sweep(zot, run, upstreams.values())
    else:
        print("the cluster is not on the last-good release; the sweep is skipped")
    return run


def basic_auth(env: Mapping[str, str]) -> dict[str, str]:
    """The `Authorization` header for `ZOT_USER` and `ZOT_PASSWORD`."""
    pair = f"{env['ZOT_USER']}:{env['ZOT_PASSWORD']}".encode()
    return {"Authorization": "Basic " + base64.b64encode(pair).decode()}


def main(
    argv: list[str],
    env: Mapping[str, str],
    kube: Http | None = None,
    zot: Zot | None = None,
) -> int:
    """Run the tagger once; 0 when nothing failed."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.parse_args(argv)
    upstreams = json.loads(env["ZOT_UPSTREAMS"])
    if kube is None:
        token = Path(TOKEN_FILE).read_text().strip()
        kube = Http(
            API,
            {"Authorization": f"Bearer {token}", "Accept": "application/json"},
            API_TIMEOUT,
        )
    if zot is None:
        zot = Zot(Http(env["ZOT_URL"], basic_auth(env), ZOT_TIMEOUT))
    try:
        zot.wait()
        run = tag_cluster(
            kube,
            zot,
            upstreams,
            env["ZOT_PLATFORM"],
            int(env["ZOT_NEW_PER_RUN"]),
        )
    except Failed as err:
        print(f"failed: {err}; nothing was untagged")
        return 1
    held = sum(len(digests) for digests in run.live.values())
    print(
        f"{held} manifest(s) held in {len(run.live)} repository(ies): "
        f"{run.tagged} tagged, {run.untagged} untagged, "
        f"{run.deferred} deferred to a later run, {len(run.failures)} failure(s)"
    )
    return 1 if run.failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
