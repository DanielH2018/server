"""The five secret rules against the real tree (target slice R2).

A fleet render in placeholder mode must pass the rules with no violation at all, and rules 1
to 4 must find their named members, so a rule that stops matching cannot pass. A `--role`
render asserts only the members of the tags it rendered. The fixture pairs for each rule are in
`test_renderer_secret_checks.py`. The pair that shows any violation alone fails the check runs
here, over the real tree's rule 5 result and keys, because only those meet every member and
so leave a clean report possible.

Run: uv run pytest scripts/renderer/tests/secrets/test_renderer_secret_checks_tree.py
"""

import dataclasses

import pytest

from render_share import sharing_placeholder_renders
from lib import secret_store
from renderer import homelab_render, standalone_map
from renderer.renderer_lib.cluster import RenderedTag
from renderer.renderer_lib.placeholders import apply_placeholders, sentinel
from renderer.renderer_lib.secret_checks import (
    CONFINED_TO_SECRET,
    Violation,
    check,
    output_members,
    var_violations,
)
from renderer.standalone_map import fleet_render


@pytest.fixture(scope="module")
def render():
    with sharing_placeholder_renders(standalone_map):
        return fleet_render()


@pytest.fixture(scope="module")
def keys():
    return secret_store.names()


@pytest.fixture(scope="module")
def whole():
    return secret_store.whole_names()


@pytest.fixture(scope="module")
def var_result(keys):
    return var_violations(keys)


def test_the_fleet_passes_with_no_violation_is_clean(render, keys, whole, var_result):
    report = check(render, keys, whole, var_result)
    assert report.lines() == []
    assert report.violations == []


KEY = "speedtest_app_key"


def _one_document(kind: str):
    doc = f"apiVersion: v1\nkind: {kind}\nmetadata:\n  name: c\ndata:\n  v: {sentinel(KEY)}\n"
    return lambda _tags, keys: apply_placeholders(
        [RenderedTag("bento-pdf", {"f.yaml": doc})], keys
    )


def test_a_render_with_no_violation_passes_the_check_is_clean(keys, whole, var_result):
    render = _one_document("Secret")([], keys)
    report = check(render, keys, whole, var_result)
    assert (report.lines(), report.ok()) == ([], True)


def test_one_violation_alone_fails_the_check_is_flagged(keys, whole, var_result):
    render = _one_document("ConfigMap")([], keys)
    report = check(render, keys, whole, var_result)
    violation = Violation(CONFINED_TO_SECRET, "bento-pdf", "f.yaml", "ConfigMap/c", KEY)
    assert report.lines() == [f"secret check: violation: {violation.line()}"]
    assert not report.ok()


def _without(render, directory: str, file_part: str, old: str):
    """`render` with `old` deleted from every file of `directory` whose name holds `file_part`."""
    tags = []
    for tag in render.tags:
        if tag.tag == directory:
            files = {
                name: text.replace(old, "") if file_part in name else text
                for name, text in tag.files.items()
            }
            tag = dataclasses.replace(tag, files=files)
        tags.append(tag)
    return dataclasses.replace(render, tags=tags)


@pytest.mark.parametrize(
    ("directory", "file_part", "old", "member"),
    [
        ("traefik", "static-config", "${email}", "${email} in traefik's"),
        ("authelia", "config-secret", "${", "a placeholder in authelia's"),
        ("qbittorrent", "netns", "$${", "an escaped $${ in qbittorrent's"),
    ],
)
def test_an_output_rule_member_removed_from_the_fleet_is_flagged(
    render, keys, directory, file_part, old, member
):
    assert output_members(render, keys) == []
    (missing,) = output_members(_without(render, directory, file_part, old), keys)
    assert member in missing


def test_a_role_render_without_the_named_members_is_clean(tmp_path, capsys):
    # traefik, authelia and qbittorrent are absent, so their members are not asserted.
    out = tmp_path / "out"
    assert (
        homelab_render.main(["cluster", "--out", str(out), "--role", "bento-pdf"]) == 0
    )
    assert "the five secret rules pass" in capsys.readouterr().out


def test_a_render_with_a_violation_exits_1_and_writes_nothing(tmp_path, capsys):
    # The check's verdict reaches `cluster`: a failing report exits 1 before any write.
    out = tmp_path / "out"
    code = homelab_render.cluster(out, ["bento-pdf"], None, _one_document("ConfigMap"))
    assert code == 1
    err = capsys.readouterr().err
    violation = Violation(CONFINED_TO_SECRET, "bento-pdf", "f.yaml", "ConfigMap/c", KEY)
    assert f"secret check: violation: {violation.line()}" in err
    assert "the secret checks failed. Nothing was written." in err
    assert not (out / "cluster").exists()
