"""A hardened container's root filesystem is read-only unless its call site says why not.

`hardened_security_context()` in `k8s/templates/security-context.yml.j2` sets
`readOnlyRootFilesystem: true` by default. `writable_root="<reason>"` is the only way to set it
false, and the reason must be a phrase of two or more words.
"""

import jinja2
import pytest

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import (
    BUILDER_FILE,
    K8S_ROLES,
    REPO,
    SCRIPTS,
    SHARED_TPL,
    builder_files,
)
from renderer.renderer_lib.environment import renderer_env

_IMPORT = "{% from 'security-context.yml.j2' import hardened_security_context %}\n"

# Call sites that have not been tried read-only. Lower it as each container is moved to
# read-only; raising it needs a reason a container cannot run read-only.
UNTRIED = 'writable_root="not tried read-only"'
UNTRIED_CEILING = 0


def _security_context(arguments: str) -> dict:
    rendered = (
        renderer_env(SHARED_TPL)
        .from_string(_IMPORT + "{{ hardened_security_context(" + arguments + ") }}")
        .render()
    )
    document: dict = as_object(yaml_fast.safe_load(rendered), "security-context")
    return document["securityContext"]


def test_a_container_without_a_reason_is_read_only():
    assert _security_context("non_root=true")["readOnlyRootFilesystem"] is True


def test_a_writable_root_with_a_reason_is_clean():
    context = _security_context('writable_root="s6-overlay writes /run"')
    assert context["readOnlyRootFilesystem"] is False


@pytest.mark.parametrize("reason", ['""', "true", '"untested"'])
def test_a_writable_root_without_a_reason_is_flagged(reason):
    with pytest.raises((jinja2.UndefinedError, TypeError)):
        _security_context(f"writable_root={reason}")


def test_untried_writable_roots_only_shrink():
    count = sum(
        path.read_text().count(UNTRIED) for path in (REPO / "k8s").rglob("*.j2")
    )
    count += sum(
        path.read_text().count(UNTRIED)
        for builder in K8S_ROLES.glob(f"*/{BUILDER_FILE}")
        for path in builder_files(builder.parent)
    )
    count += sum(
        path.read_text().count(UNTRIED)
        for path in (SCRIPTS / "renderer" / "builders").glob("*.py")
    )
    assert count <= UNTRIED_CEILING, (
        f"{count} call sites pass {UNTRIED}, over the ceiling of {UNTRIED_CEILING}. A new "
        "container starts read-only; give writable_root the reason it cannot."
    )
    assert count == UNTRIED_CEILING, (
        f"{count} call sites pass {UNTRIED}; lower UNTRIED_CEILING to {count}."
    )
