"""The renderer and reconcile retire the same legacy paths under /etc/systemd/system: drop-ins.

Run: uv run pytest scripts/renderer/tests/host/test_legacy_dropin_properties.py
"""

from dataclasses import dataclass
from pathlib import Path

from hypothesis import example, given
from hypothesis import strategies as st
from test_renderer_host_manifest import _reconcile

from renderer.renderer_lib.cluster import RenderRefused
from renderer.renderer_lib.host_manifest import legacy_entry

RECONCILE = _reconcile()
DROPIN_TAILS = ("", "/quiet-hour.conf")


@dataclass(frozen=True)
class Case:
    path: str
    unit: str
    dropin: bool  # a unit's drop-in or its `.d` directory, directly in the unit dir


def case(prefix: str, unit: str, suffix: str, tail: str, slash: str) -> Case:
    dropin = (
        prefix == str(RECONCILE.ETC_UNIT_DIR)
        and RECONCILE.UNIT_NAME.fullmatch(unit) is not None
        and suffix == ".d"
        and tail in DROPIN_TAILS
    )
    return Case(f"{prefix}/{unit}{suffix}{tail}{slash}", unit, dropin)


unit_names = st.tuples(
    st.text("ab@_.:-", min_size=1, max_size=6),
    st.sampled_from([".timer", ".service", ".socket", ".path", ".target", ""]),
).map("".join)
cases = st.builds(
    case,
    st.sampled_from(["/etc/systemd/system", "/etc/systemd", "/etc/systemd/system/x"]),
    unit_names,
    st.sampled_from([".d", ""]),
    st.sampled_from([*DROPIN_TAILS, "/quiet-hour", "/.conf", "/a/b.conf"]),
    st.sampled_from(["", "/"]),
)


def renders(path: str) -> bool:
    try:
        legacy_entry({"path": path}, Path("pi-tuning"), lambda text: text)
    except RenderRefused:
        return False
    return True


@example(case("/etc/systemd", "..", "", "", ""))
@given(cases)
def test_both_gates_accept_under_the_unit_dir_only_a_dropin_and_name_its_unit(c):
    parsed = RECONCILE.parse_legacy({"path": c.path})
    under = RECONCILE.ETC_UNIT_DIR in Path(c.path).parents
    accepted = (c.dropin or not under) and ".." not in c.path.split("/")
    assert renders(c.path) == (parsed is not None) == accepted
    if c.dropin:
        assert parsed.shadows == c.unit
