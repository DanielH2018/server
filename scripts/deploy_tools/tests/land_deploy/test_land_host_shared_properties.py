"""Properties of `changed_arches` and `changed_installs` over generated per-architecture renders.

A shared package with tools renders one deb directory per architecture. A change confined to
some architectures' debs names exactly those architectures, and reaches only the hosts of one
of them, plus any host `HOST_ARCHES` does not name. The property tests run under the profile `tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/deploy_tools/tests/land_deploy/test_land_host_shared_properties.py
"""

from hypothesis import given
from hypothesis import strategies as st

from deploy_tools.land_lib.host_shared import (
    HOST_ARCHES,
    NFPM,
    changed_arches,
    changed_installs,
)
from renderer.renderer_lib.host_tools import ARCHES

_files = st.dictionaries(
    st.sampled_from(["tools.json", "root/usr/lib/homelab/bin/x", "root/etc/y"]),
    st.tuples(st.just("file"), st.sampled_from([0o644, 0o755]), st.binary(max_size=4)),
)
_hosts = st.sampled_from([*HOST_ARCHES, "a-host-not-in-host-arches"])


def _render(per_arch: dict[str, dict]) -> dict:
    return {
        f"{arch}/{key}": entry
        for arch, files in per_arch.items()
        for key, entry in {
            **files,
            NFPM: ("file", 0o644, f"arch: {arch}\n".encode()),
        }.items()
    }


@st.composite
def _renders(draw):
    """Two renders of one package with tools, and the architectures whose files differ."""
    old = {arch: draw(_files) for arch in ARCHES}
    new = {arch: draw(_files) for arch in ARCHES}
    for arch in ARCHES:
        if draw(st.booleans()):
            new[arch] = old[arch]
    differ = {arch for arch in ARCHES if new[arch] != old[arch]}
    return _render(new), _render(old), differ


@given(_renders())
def test_changed_arches_names_exactly_the_architectures_whose_deb_differs(renders):
    new, old, differ = renders
    assert changed_arches(new, old) == differ


@given(_renders(), _hosts)
def test_a_host_is_reached_through_its_own_architectures_deb_or_any_when_unlisted(
    renders, host
):
    new, old, differ = renders
    tree = {NFPM: ("file", 0o644, b"depends:\n- homelab-tools\n")}
    changed = {"homelab-tools": changed_arches(new, old)}
    arch = HOST_ARCHES.get(host)
    reached = bool(differ) if arch is None else arch in differ
    assert changed_installs(host, tree, changed) == (
        {"homelab-tools"} if reached else set()
    )
