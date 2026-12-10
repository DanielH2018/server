"""A comment-only edit to a manifest template that a verify or precheck Job digests renames no Job.

Each role's `templates/verify/` and `templates/precheck/` name the manifest templates their Jobs
digest by `lookup('template', '<name>')`. The test renders each such role twice: from the tree
as it stands, and from a copy in which each of those templates opens with a comment and a blank
line. The Job names must match.

Run: uv run pytest tests/k8s/flux/test_job_names_ignore_template_comments.py
"""

import re
import shutil
from collections import defaultdict
from pathlib import Path

import pytest

from lib.k8s_roles import K8S_ROLES
from lib.repo_paths import HOST_LIB_FILES, SCRIPTS, SECRETS
from lib.tag_kinds import PRECHECK, VERIFY
from renderer import shadow_diff
from renderer.renderer_lib import cluster
from renderer.renderer_lib.context import load_stubs
from renderer.renderer_lib.documents import parse_documents

LOOKUP = re.compile(r"lookup\('template', '([^']+)'\)")
COMMENT = "# a comment that changes no object\n\n"

# Named so a change to the lookup form cannot empty the census unnoticed.
KNOWN = {
    "sonarr": "deployment.yaml.j2",
    "netpol-baseline": "networkpolicy-callers.yaml.j2",
    "pihole": "configmap.yaml.j2",
    "observability": "collector.yaml.j2",
}


def digested_templates() -> dict[str, set[str]]:
    """Each role's manifest templates that a template under `verify/` or `precheck/` looks up."""
    found = defaultdict(set)
    for kind in ("verify", "precheck"):
        for path in K8S_ROLES.glob(f"*/templates/{kind}/*.j2"):
            found[path.parents[2].name].update(LOOKUP.findall(path.read_text()))
    return {role: names for role, names in found.items() if names}


DIGESTED = digested_templates()


def test_the_census_finds_the_known_digests():
    missing = {
        role: name
        for role, name in KNOWN.items()
        if name not in DIGESTED.get(role, set())
    }
    assert not missing


@pytest.fixture(scope="module")
def stubs(tmp_path_factory):
    path = tmp_path_factory.mktemp("stubs") / "stubs.yml"
    assert shadow_diff.main(["stubs", "--out", str(path)]) == 0
    return load_stubs(path)


@pytest.fixture(scope="module")
def commented_roles(tmp_path_factory) -> Path:
    """A copy of the role tree with a comment opening every digested template."""
    tree = tmp_path_factory.mktemp("commented")
    roles = tree / "k8s" / "roles"
    shutil.copytree(K8S_ROLES, roles)
    # Job ConfigMaps ship repo_file('hosts/lib/...') and repo_file('scripts/renderer/...').
    (tree / "hosts").symlink_to(HOST_LIB_FILES.parent)
    (tree / "scripts").symlink_to(SCRIPTS)
    (tree / "secrets").mkdir()
    shutil.copy(SECRETS / "cluster-vars.source", tree / "secrets")
    for role, names in DIGESTED.items():
        for name in names:
            path = roles / role / "templates" / name
            path.write_text(COMMENT + path.read_text())
    return roles


def job_names(rendered: cluster.RenderedTag) -> set[str]:
    texts = [
        text
        for kind in (VERIFY, PRECHECK)
        for text in rendered.kinds.get(kind, {}).values()
    ]
    return {obj.name for obj, _ in parse_documents(texts) if obj.kind == "Job"}


@pytest.mark.parametrize("role", sorted(DIGESTED))
def test_a_comment_in_a_digested_template_renames_no_job(role, stubs, commented_roles):
    before = job_names(cluster.render_tag(role, stubs))
    after = job_names(cluster.render_tag(role, stubs, roles=commented_roles))
    assert before
    assert after == before
