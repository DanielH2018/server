#!/usr/bin/env python3
"""The source-guard case of the Flux deletion drill (`flux-deletion-drill.yml`).

It proves on the drill's kind cluster what the flux role's `flux-source-guard` policy does to the
real source-controller: an older bundle is refused and the cluster stays on the one it runs, a
newer bundle and a reset to `last-good` pass, and a broken policy has a way out.

Each bundle holds one ConfigMap with its position, so the ConfigMap in the cluster names the
bundle Flux applied. A case points the `prod` or `last-good` tag at a bundle, as `promote` or a
registry with old data would, then waits for the change or holds for a while and expects none.
A hold counts only when source-controller logged a refusal in it, because a source that was
never polled also changes nothing.

Every `kubectl` call names the context `kind-drill`, so the script cannot reach another cluster.

Run (the workflow's form):
    uv run python scripts/deploy_tools/source_guard_drill.py --registry kind-zot:5006 \
        --push 127.0.0.1:5001 --out DIR
"""

import copy
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from lib import secret_store, yaml_fast
from lib.cli_help import ArgumentParser
from lib.exit_codes import FAILED, OK
from lib.json_types import as_object
from lib.kubectl import kubectl_argv
from lib.k8s_conditions import NO_CONDITION, parse_conditions
from lib.tag_kinds import DEFERRED
from renderer.deletion_drill import FLUX_NAMESPACE, ROOT
from renderer.renderer_lib.cluster import render_tag
from renderer.renderer_lib.placeholders import placeholder_vars

CONTEXT = "kind-drill"
REPO = "guard"
LAST_GOOD = "last-good"
MARKER = "guard-marker"
POLICY = "flux-source-guard"
POSITION = "io.homelab.position"
REFUSAL = "older bundle than the one Flux holds"
OCI = "ocirepository.source.toolkit.fluxcd.io"
KUSTOMIZATION = "kustomization.kustomize.toolkit.fluxcd.io"


def bundle_files(position: int) -> dict[str, str]:
    """The bundle at `position`: one ConfigMap that names it."""
    doc = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": MARKER, "namespace": FLUX_NAMESPACE},
        "data": {"position": str(position)},
    }
    return {"marker.yaml": yaml.safe_dump(doc, sort_keys=False)}


def deferred_documents(registry: str) -> dict[tuple[str, str], dict]:
    """The flux role's sources and policy, following `registry`'s drill repository.

    The sources lose `verify`, because keyless signing needs GitHub's own workflow identity.
    """
    rendered = render_tag(
        "flux",
        {
            **placeholder_vars(secret_store.names()),
            "flux_artifact_url": f"oci://{registry}/{REPO}",
        },
    ).kinds[DEFERRED]
    docs: list[dict] = [
        as_object(d, name)
        for name in ("sync.yaml", "admission-policy.yaml")
        for d in yaml_fast.safe_load_all(rendered[name])
        if d
    ]
    held = {(d["kind"], d["metadata"]["name"]): d for d in docs}
    for name in (ROOT, LAST_GOOD):
        spec = held["OCIRepository", name]["spec"]
        spec.pop("verify")
        spec["insecure"] = True
    return held


def with_expression(policy: dict, expression: str) -> dict:
    """`policy` with its rule replaced, for the broken-policy cases."""
    changed = copy.deepcopy(policy)
    changed["spec"]["validations"][0]["expression"] = expression
    return changed


def held_position(source: dict) -> int | None:
    """The position of the bundle an OCIRepository stores, or None when it stores none."""
    artifact = source.get("status", {}).get("artifact")
    return int(artifact["metadata"][POSITION]) if artifact else None


@dataclass(frozen=True)
class State:
    """What the cluster holds: each source's bundle, and the bundle Flux applied."""

    prod: int | None
    last_good: int | None
    applied: int | None


@dataclass
class Drill:
    """The cluster, the registry and the results so far."""

    registry: str
    push: str
    out: Path
    hold_seconds: int = 40
    wait_seconds: int = 240
    results: list[tuple[str, bool, str]] = field(default_factory=list)

    def run(self, *argv: str, stdin: str | None = None, check: bool = True) -> str:
        done = subprocess.run(
            argv, input=stdin, capture_output=True, text=True, check=False
        )
        if check and done.returncode:
            raise RuntimeError(f"{argv[:6]} exited {done.returncode}: {done.stderr}")
        return done.stdout if check else done.stdout + done.stderr

    def kubectl(self, *argv: str, stdin: str | None = None, check: bool = True) -> str:
        return self.run(
            *kubectl_argv("--context", CONTEXT, *argv), stdin=stdin, check=check
        )

    def apply(self, *docs: dict) -> None:
        self.kubectl(
            "apply", "--server-side", "--force-conflicts", "-f", "-",
            stdin=yaml.safe_dump_all(docs, sort_keys=False),
        )  # fmt: skip

    def point(self, tag: str, position: int) -> None:
        """Make `tag` answer with the bundle at `position`."""
        path = self.out / str(position)
        path.mkdir(parents=True, exist_ok=True)
        for name, text in bundle_files(position).items():
            (path / name).write_text(text)
        self.run(
            "flux", "push", "artifact", f"oci://{self.push}/{REPO}:{tag}",
            f"--path={path}", "--source=source-guard-drill",
            f"--revision=master@sha1:{position:040x}",
            f"--annotations={POSITION}={position}",
            "--reproducible", "--insecure-registry",
        )  # fmt: skip

    def request(self, kind: str, name: str) -> None:
        """Ask Flux to reconcile the object at once."""
        self.kubectl(
            "-n", FLUX_NAMESPACE, "annotate", "--overwrite", kind, name,
            f"reconcile.fluxcd.io/requestedAt={time.time_ns()}",
        )  # fmt: skip

    def source(self, name: str) -> dict:
        text = self.kubectl("-n", FLUX_NAMESPACE, "get", OCI, name, "-o", "json")
        return as_object(json.loads(text), name)

    def state(self) -> State:
        applied = self.kubectl(
            "-n", FLUX_NAMESPACE, "get", "configmap", MARKER, "--ignore-not-found",
            "-o", "jsonpath={.data.position}",
        )  # fmt: skip
        return State(
            held_position(self.source(ROOT)),
            held_position(self.source(LAST_GOOD)),
            int(applied) if applied else None,
        )

    def ready(self, name: str) -> str:
        condition = parse_conditions(self.source(name)).get("Ready", NO_CONDITION)
        return f"{name} Ready={condition.status.value}: {condition.message[:160]}"

    def refusals(self, seconds: int) -> int:
        log = self.kubectl(
            "-n", FLUX_NAMESPACE, "logs", "deployment/source-controller",
            f"--since={seconds}s",
        )  # fmt: skip
        return sum(REFUSAL in line for line in log.splitlines())

    def record(self, case: str, passed: bool, detail: str) -> None:
        self.results.append((case, passed, detail))
        print(
            f"case={case!r} verdict={'pass' if passed else 'fail'} {detail}", flush=True
        )

    def reaches(self, case: str, wanted: State) -> None:
        """Pass when the cluster holds `wanted` within `wait_seconds`."""
        began = time.monotonic()
        seen = self.state()
        while seen != wanted and time.monotonic() - began < self.wait_seconds:
            time.sleep(2)
            seen = self.state()
        self.record(
            case, seen == wanted, f"{seen} after {time.monotonic() - began:.0f}s"
        )

    def holds(self, case: str, wanted: State, *, factor: int = 1) -> None:
        """Pass when the cluster stays on `wanted` for `hold_seconds`, by the policy's refusal."""
        seconds = self.hold_seconds * factor
        began = time.monotonic()
        seen = {self.state()}
        while time.monotonic() - began < seconds:
            time.sleep(2)
            seen.add(self.state())
        count = self.refusals(seconds + 5)
        passed = seen == {wanted} and count > 0
        self.record(
            case,
            passed,
            f"{sorted(map(str, seen))}, {count} refusals; {self.ready(ROOT)}",
        )

    def wait_for(self, what: str, met: Callable[[], bool]) -> None:
        for _ in range(60):
            if met():
                return
            time.sleep(2)
        raise RuntimeError(f"never saw: {what}")

    def policy_answers(self, fragment: str) -> Callable[[], bool]:
        """Whether a dry-run status update to position 1 is answered with `fragment`."""
        metadata = {POSITION: "1", "org.opencontainers.image.revision": "probe"}
        patch = json.dumps({"status": {"artifact": {"metadata": metadata}}})

        def met() -> bool:
            answer = self.kubectl(
                "-n", FLUX_NAMESPACE, "patch", OCI, ROOT, "--subresource=status",
                "--type=merge", "--dry-run=server", "-p", patch, check=False,
            )  # fmt: skip
            return fragment in answer

        return met


def marker_kustomization() -> dict:
    return {
        "apiVersion": "kustomize.toolkit.fluxcd.io/v1",
        "kind": "Kustomization",
        "metadata": {"name": MARKER, "namespace": FLUX_NAMESPACE},
        "spec": {
            "interval": "1m",
            "path": "./",
            "prune": False,
            "sourceRef": {"kind": "OCIRepository", "name": ROOT},
        },
    }


def drill(d: Drill) -> None:
    """Run every case in order; each starts from the state the one before it left."""
    docs = deferred_documents(d.registry)
    policy = docs["ValidatingAdmissionPolicy", POLICY]
    binding = docs["ValidatingAdmissionPolicyBinding", POLICY]
    homelab = docs["OCIRepository", ROOT]
    # The deletion cases' root reads the source this case replaces.
    for kind in (KUSTOMIZATION, OCI):
        d.kubectl("-n", FLUX_NAMESPACE, "delete", kind, ROOT, "--ignore-not-found")

    d.point("prod", 10)
    d.point(LAST_GOOD, 10)
    d.apply(homelab, docs["OCIRepository", LAST_GOOD], marker_kustomization())
    d.reaches("no policy: the first bundle", State(10, 10, 10))
    d.point("prod", 5)
    d.reaches("no policy: a stale prod is applied", State(5, 10, 5))
    d.point("prod", 10)
    d.reaches("no policy: prod answers right again", State(10, 10, 10))

    d.apply(policy, binding)
    d.wait_for("the policy refuse a probe", d.policy_answers(REFUSAL))
    d.point("prod", 12)
    d.reaches("a promotion", State(12, 10, 12))
    d.point("prod", 5)
    # Past the minute for which source-controller keeps an artifact nothing names.
    d.holds("a stale prod, older than last-good", State(12, 10, 12), factor=3)
    d.kubectl(
        "-n", FLUX_NAMESPACE, "delete", "configmap", MARKER
    )  # Flux must still be able to serve the bundle it kept.
    d.request(KUSTOMIZATION, MARKER)
    d.reaches("while refusing, Flux repairs from the kept bundle", State(12, 10, 12))
    d.point("prod", 11)
    d.request(OCI, ROOT)  # The refusals above put the next poll more than a hold away.
    d.holds("a stale prod, between last-good and prod", State(12, 10, 12))
    d.point("prod", 13)
    d.reaches("the next promotion after refusals", State(13, 10, 13))
    d.point("prod", 10)
    d.reaches("a real reset to last-good", State(10, 10, 10))
    d.point("prod", 14)
    d.reaches("a promotion after the reset", State(14, 10, 14))
    d.point(LAST_GOOD, 14)
    d.reaches("last-good moves up when it settles", State(14, 14, 14))
    d.point("prod", 5)
    d.point(LAST_GOOD, 5)
    d.holds("both tags stale at once", State(14, 14, 14))
    d.point("prod", 14)
    d.point(LAST_GOOD, 14)

    d.apply(with_expression(policy, "int(variables.next['io.homelab.absent']) > 0"))
    d.wait_for("the erroring policy admit a probe", d.policy_answers("patched"))
    d.point("prod", 5)
    d.reaches("a policy that errors is off, not a stop", State(5, 14, 5))
    d.point("prod", 14)
    d.reaches("a promotion under a policy that errors", State(14, 14, 14))

    d.apply(with_expression(policy, "false"))
    d.wait_for("the refusing policy refuse a probe", d.policy_answers(REFUSAL))
    d.point("prod", 15)
    d.holds("a policy that refuses everything stops a deploy", State(14, 14, 14))
    d.kubectl("delete", "validatingadmissionpolicybinding", POLICY)
    d.reaches("deleting the binding lets the deploy go on", State(15, 14, 15))
    d.point(LAST_GOOD, 15)
    d.reaches("last-good follows with no binding", State(15, 15, 15))
    d.apply(policy, binding)
    d.wait_for("the restored policy refuse a probe", d.policy_answers(REFUSAL))

    d.kubectl(
        "-n", FLUX_NAMESPACE, "rollout", "restart", "deployment/source-controller"
    )
    d.kubectl(
        "-n", FLUX_NAMESPACE, "rollout", "status", "deployment/source-controller",
        "--timeout=180s",
    )  # fmt: skip
    d.point("prod", 16)
    d.reaches("a promotion after source-controller lost its storage", State(16, 15, 16))
    d.point("prod", 5)
    d.holds("a stale prod after that restart", State(16, 15, 16))


def summary(results: list[tuple[str, bool, str]]) -> str:
    """The results as a Markdown table."""
    rows = [
        f"| {case} | {'pass' if ok else '**fail**'} | {detail} |"
        for case, ok, detail in results
    ]
    return "\n".join(["| Case | Verdict | Seen |", "|---|---|---|", *rows, ""])


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--registry", required=True, help="HOST:PORT Flux pulls from")
    parser.add_argument("--push", required=True, help="HOST:PORT this script pushes to")
    parser.add_argument("--out", type=Path, required=True, help="where bundles go")
    args = parser.parse_args(argv)
    d = Drill(args.registry, args.push, args.out)
    try:
        drill(d)
    finally:
        text = summary(d.results)
        print(text)
        if target := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(target, "a") as handle:
                handle.write(text)
    return OK if all(ok for _, ok, _ in d.results) else FAILED


if __name__ == "__main__":
    sys.exit(main())
