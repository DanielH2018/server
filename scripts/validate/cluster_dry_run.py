#!/usr/bin/env python3
"""Dry-run the branch's k8s render against the live API server, with no secret decrypted.

The script renders every tag, or the `--role` tags, in stub mode, so each secret renders as its
stub. It then applies the render with `kubectl apply --server-side --dry-run=server` as the
`homelab-dryrun` ServiceAccount, whose admission policy refuses every request that is not a dry
run (`k8s/roles/cluster-base/templates/dryrun-rbac.yaml.j2`). It skips Secrets, because a
dry run returns a Secret's live keys, and RBAC and admission objects, because the identity
holds no grant on them. The `claude` agent user holds no age key, and this is the dry run it can
run before a merge.

The kubeconfig carries the `homelab-dryrun-token` Secret's token; `--kubeconfig` names it.
`docs/claude/sessions/claude-agent-user.md`, *A pre-merge dry run*, says how the operator
writes it.

Output: one count line, then each line kubectl wrote to stderr. Exit codes: kubectl's own, or
the renderer's when the render fails.

Run: uv run python scripts/validate/cluster_dry_run.py --role cluster-base
"""

import contextlib
import io
import subprocess
import sys
import tempfile
from argparse import ArgumentParser
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import yaml

from lib import yaml_fast
from lib.kubectl import kubectl_argv
from renderer import homelab_render
from renderer.shadow_diff import stub_file_text

DEFAULT_KUBECONFIG = Path.home() / ".kube" / "dryrun-config"
FIELD_MANAGER = "homelab-dryrun"
SKIPPED_GROUPS = frozenset(
    {"rbac.authorization.k8s.io", "admissionregistration.k8s.io"}
)


def api_group(api_version: str) -> str:
    """The API group of `api_version`: `apps` for `apps/v1`, `` for the core `v1`."""
    return api_version.rpartition("/")[0]


def is_skipped(group: str, kind: str) -> bool:
    """Whether the dry run leaves out an object of `kind` in `group`."""
    return group in SKIPPED_GROUPS or (group == "" and kind == "Secret")


@dataclass(frozen=True)
class Selection:
    """The render split into what the dry run applies and what it leaves out.

    Attributes:
        applied: The documents the dry run applies, in render order.
        skipped: The count of each left-out kind.
    """

    applied: list[dict]
    skipped: Counter[str]


def select(docs: Iterable[dict]) -> Selection:
    """Split `docs` into the documents to apply and the counts of the kinds left out."""
    applied: list[dict] = []
    skipped: Counter[str] = Counter()
    for doc in docs:
        kind = str(doc.get("kind", ""))
        if is_skipped(api_group(str(doc.get("apiVersion", ""))), kind):
            skipped[kind] += 1
        else:
            applied.append(doc)
    return Selection(applied, skipped)


class RenderFailed(Exception):
    """The stub render refused or failed; `code` is the renderer's exit code."""

    def __init__(self, code: int) -> None:
        super().__init__(f"homelab-render exited {code}")
        self.code = code


def _docs_under(cluster_dir: Path) -> list[dict]:
    return [
        doc
        for path in sorted(cluster_dir.glob("*/*.yaml"))
        if path.name != "kustomization.yaml"
        for doc in yaml_fast.safe_load_all(path.read_text())
        if isinstance(doc, dict)
    ]


def render_selection(roles: list[str] | None) -> Selection:
    """Render `roles`, or every tag, in stub mode and select what the dry run applies.

    The render covers the generated `-precheck`, `-verify`, `-prepull` and `-snapshot` tags too.
    The renderer's own output is printed only when it fails.

    Raises:
        RenderFailed: the render refused or failed.
    """
    with tempfile.TemporaryDirectory(prefix="cluster-dry-run-") as scratch:
        root = Path(scratch)
        stubs = root / "stubs.yml"
        stubs.write_text(stub_file_text())
        chatter = io.StringIO()
        with contextlib.redirect_stdout(chatter):
            code = homelab_render.cluster(root / "render", roles, stubs)
        if code != homelab_render.RENDER_OK:
            print(chatter.getvalue(), end="")
            raise RenderFailed(code)
        return select(_docs_under(root / "render" / "cluster"))


def apply_argv(kubeconfig: Path) -> list[str]:
    """The kubectl call that dry-runs a manifest stream read from stdin."""
    return kubectl_argv(
        "apply",
        "--server-side",
        "--dry-run=server",
        "--force-conflicts",
        f"--field-manager={FIELD_MANAGER}",
        "-f",
        "-",
        kubeconfig=kubeconfig,
    )


def count_line(selection: Selection) -> str:
    """The summary line: how many objects went to the dry run, and which kinds it left out."""
    skipped = ", ".join(f"{kind} {n}" for kind, n in sorted(selection.skipped.items()))
    return (
        f"{len(selection.applied)} objects dry-run, "
        f"{selection.skipped.total()} skipped ({skipped or 'none'})"
    )


def main(
    argv: list[str] | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> int:
    """Render, select and dry-run apply; return the exit code.

    Args:
        argv: The command line, or `sys.argv[1:]` when None.
        run: Runs the kubectl call; a test passes a fake.
    """
    parser = ArgumentParser(
        description="Dry-run the stub render against the API server as homelab-dryrun."
    )
    parser.add_argument(
        "--role",
        action="append",
        help="a tag to render (repeatable); default every tag",
    )
    parser.add_argument("--kubeconfig", type=Path, default=DEFAULT_KUBECONFIG)
    args = parser.parse_args(argv)
    try:
        selection = render_selection(args.role)
    except RenderFailed as exc:
        return exc.code
    proc = run(
        apply_argv(args.kubeconfig),
        input=yaml.safe_dump_all(selection.applied, sort_keys=False),
        capture_output=True,
        text=True,
        check=False,
    )
    print(count_line(selection), flush=True)
    if proc.stderr.strip():
        print(proc.stderr.rstrip(), file=sys.stderr)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
