"""`_k8s_render.rendered_role_texts` and `rendered_role_docs`: one role's part of the render.

The routing case runs in a child process, because this process holds the shared render and a
fresh one is the only place a role renders alone, as it does under the affected-test recorder.
"""

import os
import sys

import _k8s_render
from _k8s_render import rendered_docs, rendered_role_docs, rendered_texts
from lib.proc_testing import run
from lib.repo_paths import REPO, SCRIPTS

# Prints each k8s role directory the process opened a file under while rendering one role.
_OPENED_ROLES = """
import sys

opened = set()


def hook(event, args):
    if event == "open" and isinstance(args[0], str) and "/k8s/roles/" in args[0]:
        opened.add(args[0].split("/k8s/roles/", 1)[1].split("/", 1)[0])


sys.addaudithook(hook)
from _k8s_render import rendered_role_texts

assert rendered_role_texts(sys.argv[1])
print("ROLES", " ".join(sorted(opened)))
"""


def test_a_role_rendered_alone_matches_its_part_of_the_shared_render():
    texts = tuple(rendered_texts())
    docs = list(rendered_docs())
    roles = sorted({role for role, _, _ in texts})
    assert {"homepage", "loki-homelab", "tft-assistant"} <= set(roles)
    for role in roles:
        assert _k8s_render._one_role_texts(role) == tuple(
            entry for entry in texts if entry[0] == role
        ), role
        assert list(rendered_role_docs(role)) == [e for e in docs if e[0] == role]


def test_a_role_rendered_alone_opens_no_other_roles_files():
    proc = run(
        [sys.executable, "-c", _OPENED_ROLES, "homepage"],
        cwd=REPO,
        env=os.environ
        | {"PYTHONPATH": os.pathsep.join([str(REPO / "tests"), str(SCRIPTS)])},
        timeout=120,
    )
    lines = [line for line in proc.stdout.splitlines() if line.startswith("ROLES")]
    assert lines, proc.stdout[-2000:] + proc.stderr[-2000:]
    opened = set(lines[-1].split()[1:])
    assert "homepage" in opened
    assert "tft-assistant" not in opened, sorted(opened)
