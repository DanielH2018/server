"""`pin_lines` over generated `_image:` keys: a built image is exempt by its value, whatever its key.

The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/validate/tests/pins/test_renovate_extract_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from validate.renovate_extract import pin_lines

ROLE = "k8s/roles/x/defaults/main.yml"

keys = st.from_regex(r"[a-z][a-z0-9_]{0,20}_image", fullmatch=True)
refs = st.from_regex(r"[a-z0-9./-]{1,20}:[a-z0-9.-]{1,10}", fullmatch=True)
built_names = st.from_regex(r"[a-z][a-z0-9-]{0,15}", fullmatch=True)


def _pins(text: str) -> list[str]:
    return [text[p.start : p.end] for p in pin_lines([ROLE], {ROLE: text}.__getitem__)]


@given(keys, built_names)
def test_an_image_reading_the_built_tags_is_no_pin_line(key: str, name: str) -> None:
    value = (
        f'"{{{{ k8s_ghcr_pull_host }}}}/{name}:'
        f"{{{{ k8s_built_image_tags.get('{name}', 'latest') }}}}\""
    )
    assert _pins(f"{key}: {value}\n") == []


@given(keys, refs)
def test_any_other_image_is_a_pin_line(key: str, ref: str) -> None:
    assert _pins(f"{key}: {ref}  # k8s_built_image_tags\n") == [ref]
