"""The files `decide` hands `verify` under `--bundle-dir`, read back as `decide` wrote them.

Run: uv run pytest scripts/deploy_tools/tests/promote/test_verify_handoff.py
"""

from test_verify_promotion import CHANGED, PROD

from deploy_tools.promote_lib import verify_handoff


def test_the_handoff_carries_digests_and_flux_files_and_nothing_else(tmp_path):
    verify_handoff.write_handoff(
        tmp_path, {**PROD, "cluster/bento-pdf/x.yaml": b"x"}, CHANGED
    )
    prod, target = verify_handoff.read_handoff(tmp_path)
    assert prod == PROD and target == CHANGED
