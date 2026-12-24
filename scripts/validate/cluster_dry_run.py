#!/usr/bin/env python3
"""Dry-run the branch's k8s render against the live API server, with no secret decrypted.

The script renders every tag, or the `--role` tags, in stub mode, so each secret renders as its
stub. It reads each rendered directory's `kustomization.yaml` and takes the files under its
`resources`, the list Flux applies, so a role's vendored upstream manifests are sent too. They
go as upstream wrote them, without the role's patches, because a patch is a partial object.

It applies those files with `kubectl apply --server-side --dry-run=server` as the
`homelab-dryrun` ServiceAccount, whose admission policy refuses every request that is not a dry
run (`k8s/roles/cluster-base/builder.py:dryrun_rbac`). It skips Secrets, because a
dry run returns a Secret's live keys, and RBAC and admission objects other than a
ValidatingAdmissionPolicy, because the identity holds no grant on them. The `claude` agent user
holds no age key, and this is the dry run it can run before a merge.

Each ValidatingAdmissionPolicy goes to a second call, `kubectl create --dry-run=server`, so the
API server compiles the policy's CEL and checks its shape before a merge. The identity holds
`create` alone on policies, and a server-side apply needs `patch`. The call sends each policy
under a `generateName` prefix in place of its name, so a policy that is already live does not
fail as AlreadyExists.

The kubeconfig carries the `homelab-dryrun-token` Secret's token; `--kubeconfig` names it.
`docs/claude/sessions/claude-agent-user.md`, *A pre-merge dry run*, says how the operator
writes it.

Output: one count line, then each line kubectl wrote to stderr. Exit codes: the first non-zero
code of the two kubectl calls, or the renderer's when the render fails.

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
from lib.json_types import as_list, as_object
from lib.kubectl import kubectl_argv
from renderer import homelab_render
from renderer.renderer_lib.bundle import KUSTOMIZATION
from renderer.renderer_lib.placeholders import PlaceholderRender, render_placeholders
from renderer.shadow_diff import stub_file_text
from validate.validate_lib.scratch import SCRATCH_ROOT

DEFAULT_KUBECONFIG = Path.home() / ".kube" / "dryrun-config"
FIELD_MANAGER = "homelab-dryrun"
SKIPPED_GROUPS = frozenset(
    {"rbac.authorization.k8s.io", "admissionregistration.k8s.io"}
)
CREATED_KIND = ("admissionregistration.k8s.io", "ValidatingAdmissionPolicy")


def api_group(api_version: str) -> str:
    """The API group of `api_version`: `apps` for `apps/v1`, `` for the core `v1`."""
    return api_version.rpartition("/")[0]


def is_created(group: str, kind: str) -> bool:
    """Whether the dry run sends an object of `kind` in `group` by create, not apply."""
    return (group, kind) == CREATED_KIND


def is_skipped(group: str, kind: str) -> bool:
    """Whether the dry run leaves out an object of `kind` in `group`."""
    if is_created(group, kind):
        return False
    return group in SKIPPED_GROUPS or (group == "" and kind == "Secret")


def unnamed(doc: dict) -> dict:
    """`doc` with `metadata.name` replaced by the `generateName` prefix `<name>-`."""
    metadata = {k: v for k, v in doc["metadata"].items() if k != "name"}
    metadata["generateName"] = f"{doc['metadata']['name']}-"
    return {**doc, "metadata": metadata}


@dataclass(frozen=True)
class Selection:
    """The render split into what the dry run applies, what it creates and what it leaves out.

    Attributes:
        applied: The documents the dry run applies, in render order.
        created: The documents the dry run creates, each `unnamed`, in render order.
        skipped: The count of each left-out kind.
    """

    applied: list[dict]
    created: list[dict]
    skipped: Counter[str]


def select(docs: Iterable[dict]) -> Selection:
    """Split `docs` into the documents to apply, the documents to create and the kinds left out."""
    applied: list[dict] = []
    created: list[dict] = []
    skipped: Counter[str] = Counter()
    for doc in docs:
        kind = str(doc.get("kind", ""))
        group = api_group(str(doc.get("apiVersion", "")))
        if is_created(group, kind):
            created.append(unnamed(doc))
        elif is_skipped(group, kind):
            skipped[kind] += 1
        else:
            applied.append(doc)
    return Selection(applied, created, skipped)


class RenderFailed(Exception):
    """The stub render refused or failed; `code` is the renderer's exit code."""

    def __init__(self, code: int) -> None:
        super().__init__(f"homelab-render exited {code}")
        self.code = code


def _resources(kustomization: Path) -> list[Path]:
    """The files `kustomization` lists under `resources`, in its order."""
    where = f"{kustomization.parent.name}/{kustomization.name}"
    parsed = as_object(yaml_fast.safe_load(kustomization.read_text()), where)
    files = []
    for name in as_list(parsed["resources"], f"{where} resources"):
        if not isinstance(name, str):
            raise ValueError(f"{where} resources: {name!r} is not a file name")
        files.append(kustomization.parent / name)
    return files


def _docs_under(cluster_dir: Path) -> list[dict]:
    return [
        doc
        for kustomization in sorted(cluster_dir.glob(f"*/{KUSTOMIZATION}"))
        for path in _resources(kustomization)
        for doc in yaml_fast.safe_load_all(path.read_text())
        if isinstance(doc, dict)
    ]


def render_selection(
    roles: list[str] | None,
    render: Callable[[list[str], list[str]], PlaceholderRender] = render_placeholders,
) -> Selection:
    """Render `roles`, or every tag, in stub mode and select what the dry run sends.

    The render covers the generated `-precheck`, `-verify`, `-prepull` and `-snapshot` tags too.
    The renderer's own output is printed only when it fails.

    Args:
        roles: The tags to render, or None for every one.
        render: The placeholder render the restart stamps are hashed from; a test passes a
            shared one.

    Raises:
        RenderFailed: the render refused or failed.
    """
    with tempfile.TemporaryDirectory(
        prefix="cluster-dry-run-", dir=SCRATCH_ROOT
    ) as scratch:
        root = Path(scratch)
        stubs = root / "stubs.yml"
        stubs.write_text(stub_file_text())
        chatter = io.StringIO()
        with contextlib.redirect_stdout(chatter):
            code = homelab_render.cluster(root / "render", roles, stubs, render)
        if code != homelab_render.RENDER_OK:
            print(chatter.getvalue(), end="")
            raise RenderFailed(code)
        return select(_docs_under(root / "render" / "cluster"))


def apply_argv(kubeconfig: Path) -> list[str]:
    """The kubectl call that dry-runs an apply of a manifest stream read from stdin."""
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


def create_argv(kubeconfig: Path) -> list[str]:
    """The kubectl call that dry-runs a create of a manifest stream read from stdin."""
    return kubectl_argv("create", "--dry-run=server", "-f", "-", kubeconfig=kubeconfig)


def count_line(selection: Selection) -> str:
    """The summary line: how many objects went to the dry run, and which kinds it left out."""
    skipped = ", ".join(f"{kind} {n}" for kind, n in sorted(selection.skipped.items()))
    sent = len(selection.applied) + len(selection.created)
    return (
        f"{sent} objects dry-run ({len(selection.created)} by create), "
        f"{selection.skipped.total()} skipped ({skipped or 'none'})"
    )


def main(
    argv: list[str] | None = None,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> int:
    """Render, select, then dry-run the apply and the create; return the exit code.

    Args:
        argv: The command line, or `sys.argv[1:]` when None.
        run: Runs each kubectl call; a test passes a fake.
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
    calls = [(apply_argv(args.kubeconfig), selection.applied)]
    if selection.created:
        calls.append((create_argv(args.kubeconfig), selection.created))
    procs = [
        run(
            call,
            input=yaml.safe_dump_all(docs, sort_keys=False),
            capture_output=True,
            text=True,
            check=False,
        )
        for call, docs in calls
    ]
    print(count_line(selection), flush=True)
    for proc in procs:
        if proc.stderr.strip():
            print(proc.stderr.rstrip(), file=sys.stderr)
    return next((proc.returncode for proc in procs if proc.returncode), 0)


if __name__ == "__main__":
    sys.exit(main())
