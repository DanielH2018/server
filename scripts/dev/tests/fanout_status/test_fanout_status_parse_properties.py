"""`parse_status` over generated `status_command` output.

On any stdout, `parse_status` returns one status per batch, in the batches' order, and does not
raise. A batch whose block the stdout never opens reads as it does under empty stdout, so another
batch's block cannot leak into it. The property tests run under the profile
`tests/hypothesis_profiles.py` loads.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_status_parse_properties.py
"""

from hypothesis import example, given
from hypothesis import strategies as st

from dev.fanout_lib.manifest import Batch
from dev.fanout_lib.status import parse_status

_IDS = st.lists(st.integers(1, 99).map(str), min_size=1, max_size=4, unique=True)
# What `status_command` prints around each batch, so a draw reaches the parser's branches.
_FRAGMENTS = [
    "ActiveState=active\n",
    "ActiveState=inactive\n",
    "Result=success\n",
    "Result=exit-code\n",
    "ExecMainStatus=0\n",
    "ExecMainStatus=1\n",
    "ExecMainStatus=\n",
    "--- stderr\n",
    "--- report\n",
    "--- ended\n",
    "--- verdict\n",
    "1700000000\n",
    "VERDICT: settled\n",
    '{"type":"result","result":"Opened https://github.com/o/r/pull/9"}\n',
    '{"type":"result","is_error":true,"result":"x"}\n',
    '{"type":"result","result":"needs input: which?"}\n',
    '{"type":"result","result":"parked: the lander is busy"}\n',
    "=== ",
    "\n",
]


def _batch(batch: str, host: str) -> Batch:
    return Batch(
        batch,
        host,
        f"/w/{batch}",
        f"worktree-fanout-{batch}",
        f"fanout-{batch}",
        [1],
        "t",
    )


@st.composite
def _batches_and_stdout(draw) -> tuple[list[Batch], str]:
    ids = draw(_IDS)
    batches = [
        _batch(i, draw(st.sampled_from(["daniel-box", "daniel-server"]))) for i in ids
    ]
    pieces = st.one_of(
        st.sampled_from(_FRAGMENTS),
        st.sampled_from([f"=== {i}\n" for i in ids]),
        st.text(max_size=20),
    )
    return batches, "".join(draw(st.lists(pieces, max_size=40)))


def _opens_a_block(stdout: str, batch: str) -> bool:
    return any(
        line.startswith("=== ") and line[4:].strip() == batch
        for line in stdout.split("\n")
    )


@given(case=_batches_and_stdout())
@example(case=([_batch("1", "daniel-box")], "=== 1\nExecMainStatus=²\n"))
@example(case=([_batch("1", "daniel-box")], "=== 1\n--- ended\n²\n"))
def test_one_status_per_batch_in_order_on_any_stdout(
    case: tuple[list[Batch], str],
):
    batches, stdout = case
    assert [s.batch for s in parse_status(batches, stdout)] == [
        b.batch for b in batches
    ]


@given(case=_batches_and_stdout())
def test_a_batch_whose_block_is_absent_reads_as_under_empty_stdout(
    case: tuple[list[Batch], str],
):
    batches, stdout = case
    for status, batch in zip(parse_status(batches, stdout), batches, strict=True):
        if not _opens_a_block(stdout, batch.batch):
            assert status == parse_status([batch], "")[0]
