"""The renderer and reconcile agree on which legacy paths under /etc/systemd/system retire.

Run: uv run pytest scripts/renderer/tests/host/test_legacy_dropin_properties.py
"""

from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st
from test_renderer_host_manifest import _reconcile

from renderer.renderer_lib.cluster import RenderRefused
from renderer.renderer_lib.host_manifest import legacy_entry

RECONCILE = _reconcile()

unit_names = st.tuples(
    st.text("ab@_.:-", min_size=1, max_size=6),
    st.sampled_from([".timer", ".service", ".socket", ".path", ".target", ""]),
).map("".join)
paths = st.tuples(
    st.sampled_from(["/etc/systemd/system", "/etc/systemd", "/etc/systemd/system/x"]),
    unit_names,
    st.sampled_from([".d", ""]),
    st.sampled_from(["", "/quiet-hour.conf", "/quiet-hour", "/.conf", "/a/b.conf"]),
    st.sampled_from(["", "/"]),
).map(lambda parts: f"{parts[0]}/{''.join(parts[1:])}")


def renders(path: str) -> bool:
    try:
        legacy_entry({"path": path}, Path("pi-tuning"), lambda text: text)
    except RenderRefused:
        return False
    return True


@given(paths)
def test_the_renderer_refuses_exactly_the_paths_reconcile_refuses(path):
    assert renders(path) == (RECONCILE.parse_legacy({"path": path}) is not None)


@given(
    unit_names.filter(RECONCILE.UNIT_NAME.fullmatch),
    st.sampled_from(["", "/", "/quiet-hour.conf", "/50-x.conf/"]),
)
def test_a_dropin_under_the_unit_dir_renders_and_names_the_unit_it_shadows(unit, tail):
    path = f"{RECONCILE.ETC_UNIT_DIR}/{unit}.d{tail}"
    parsed = RECONCILE.parse_legacy({"path": path})
    assert renders(path)
    assert parsed is not None
    assert parsed.shadows == unit
