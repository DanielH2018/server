"""`new_k8s_service.py:image_pin` admits exactly the pins the digest census accepts.

The census is the `every-external-image-pin-carries-a-digest` row, run over the defaults the
scaffolder writes. The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/repo_tools/test_new_k8s_service_properties.py
"""

import argparse

import pytest
from repo._defaults_and_inventory_rows import DEFAULTS_AND_INVENTORY_ROWS
from _row_table import Subject
from dev import new_k8s_service as scaffold
from hypothesis import given
from hypothesis import strategies as st

(_DIGEST_ROW,) = [
    r
    for r in DEFAULTS_AND_INVENTORY_ROWS
    if r.name == "every-external-image-pin-carries-a-digest"
]

_segment = st.from_regex(r"[a-z0-9]([a-z0-9._-]{0,10}[a-z0-9])?", fullmatch=True)
_repos = st.lists(_segment, min_size=1, max_size=4).map("/".join)
_tags = st.from_regex(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,20}", fullmatch=True)
_digests = st.from_regex(r"[0-9a-f]{64}", fullmatch=True).map("sha256:".__add__)


def _offences(image: str) -> list[str]:
    text = scaffold.defaults_main("widget", image, True, "a reason", 1000)
    return _DIGEST_ROW.offence(Subject("k8s/roles/widget/defaults/main.yml", text))


@given(repo=_repos, tag=_tags, digest=_digests)
def test_a_tagged_digest_pin_is_admitted_and_passes_the_census(repo, tag, digest):
    image = f"{repo}:{tag}@{digest}"
    assert scaffold.image_pin(image) == image
    assert _offences(image) == []


@given(repo=_repos, tag=_tags)
def test_a_tag_only_pin_is_refused(repo, tag):
    image = f"{repo}:{tag}"
    assert _offences(image), "the census accepts what the scaffolder refuses"
    with pytest.raises(argparse.ArgumentTypeError):
        scaffold.image_pin(image)


@given(repo=_repos, digest=_digests)
def test_a_digest_without_a_tag_is_refused(repo, digest):
    with pytest.raises(argparse.ArgumentTypeError):
        scaffold.image_pin(f"{repo}@{digest}")
