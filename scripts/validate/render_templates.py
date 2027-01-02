#!/usr/bin/env python3
"""Render the repo's Jinja templates family by family, and check what each family renders.

`check-yaml`, shellcheck and the other file-type hooks never see a `.j2`, so a template edit that
breaks its output passes them and first fails on a host. Each family renders with stubbed
variables, so no SOPS access is needed, then checks the output with the tool that reads it:

  hosts    every file the host packages ship: `systemd-analyze verify` on units, `bash -n` and
           shellcheck on scripts, `node --check` on polkit rules, and a parse of YAML
           (`render_lib/package_files.py`)
  k8s      every file `render_tag` writes for a k8s role in stub mode: YAML, the vendored
           OpenAPI and CRD schemas, the joins across the whole tree, and `bash -n` and
           shellcheck on each ConfigMap script (`render_lib/k8s.py`)

Usage: render_templates.py [-v] [FILE ...]

Given files, as the ``validate-render-templates`` prek hook passes the staged ones, the run
covers only the families with one of them among their inputs, and the summary line names the
families it skipped. Given none, every family runs. `-v` / `--verbose` also lists each clean
template as an `[ok]` line; by default only failures and the summary print. Exits 1 when any
family reports a failure, 0 otherwise.

Environment:
  RENDER_TEMPLATES_SKIP  Comma-separated families to leave out whatever the files select. CI's
                         prek sweep names `k8s`, which its pytest job runs over the same tree.
                         A name that is no family fails the run.
"""

import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from lib.cli_help import answer_help
from validate.render_lib import k8s, package_files
from validate.validate_lib.ok_lines import ok_printer

Run = Callable[[Callable[[str], None]], tuple[int, int]]


@dataclass(frozen=True)
class Family:
    """One render family: its run, and the repo paths whose change it checks.

    Attributes:
        run: Renders and checks the family's templates.
        files: Matches a repo-relative path among the family's inputs.
    """

    run: Run
    files: re.Pattern[str]


# The render's import closure and the inventory it layers in, which every family reads. The
# closure is named by its script folders, test folders left out.
_SHARED = (
    r"hosts/lib/host_lib\.py|k8s/services\.yml"
    r"|scripts/(lib|renderer|validate|deploy_tools)/(?!(.*/)?tests/).*\.py"
    r"|(hosts/[^/]+/vars|hosts/vars|estate/vars|k8s/vars)\.yml"
)


def _family(run: Run, own: str) -> Family:
    return Family(run, re.compile(rf"^({_SHARED}|{own})$"))


FAMILIES: dict[str, Family] = {
    # Every file under hosts/: a package ships static files as well as templates.
    "hosts": _family(package_files.run, r"hosts/.*"),
    # Every `.j2` under a role, not only templates/, and every file under its files/: a manifest
    # embeds a script or config from either. A role's builder and its parts write its manifests.
    "k8s": _family(
        k8s.run,
        r"k8s/roles/.*\.j2|k8s/roles/[^/]+/files/.*|k8s/roles/[^/]+/(builder\.py|builder_lib/[^/]+\.py)"
        r"|k8s/roles/[^/]+/defaults/main\.yml"
        r"|scripts/validate/schemas/[^/]+\.io/.*\.json",
    ),
}

SKIP_ENV = "RENDER_TEMPLATES_SKIP"


def main(
    argv: Sequence[str] = (),
    families: dict[str, Family] | None = None,
    environ: Mapping[str, str] = os.environ,
) -> int:
    """Run each family whose inputs the given files touch, and print one summary line.

    Args:
        argv: The command-line arguments; see the module docstring.
        families: The families to choose from, `FAMILIES` by default. A test passes its own.
        environ: Where `RENDER_TEMPLATES_SKIP` is read. A test passes its own.

    Returns:
        1 if any family reported a failure, 0 otherwise.
    """
    answer_help(__doc__, list(argv))
    ok = ok_printer(argv)
    paths = [arg for arg in argv if not arg.startswith("-")]
    table = families or FAMILIES
    held = [name for name in environ.get(SKIP_ENV, "").split(",") if name]
    unknown = [name for name in held if name not in table]
    if unknown:
        print(
            f"{SKIP_ENV} names no family: {', '.join(unknown)}. "
            f"The families are {', '.join(table)}.",
            file=sys.stderr,
        )
        return 1
    chosen = [
        name
        for name, family in table.items()
        if name not in held
        and (not paths or any(family.files.match(path) for path in paths))
    ]
    counts = {name: table[name].run(ok) for name in chosen}
    checked = sum(n for n, _ in counts.values())
    failures = sum(f for _, f in counts.values())
    per_family = ", ".join(
        f"{name} {n}" + (f" ({f} failed)" if f else "")
        for name, (n, f) in counts.items()
    )
    unchanged = [name for name in table if name not in counts and name not in held]
    tail = f"; skipped {', '.join(unchanged)}, no input changed" if unchanged else ""
    if held:
        tail += f"; skipped {', '.join(held)}, {SKIP_ENV}"
    print(f"\n{checked} file(s) checked ({per_family}), {failures} failure(s){tail}.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
