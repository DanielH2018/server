"""A running batch stalled over its unit's MemoryHigh reads as needing a hand, not as `running`.

Run: uv run pytest scripts/dev/tests/fanout_status/test_fanout_status_throttled.py
"""

import json

import pytest

from dev.fanout_lib.manifest import Batch, Manifest, save
from dev.fanout_lib.place import main
from dev.fanout_lib.status import parse_status, status_line
from dev.fanout_lib.unit_state import unit_props_command
from lib.proc_testing import fake_bin, run
from _fanout_fakes import fake_tools, ok

B = Batch("b", "daniel-box", "/w/b", "worktree-fanout-b", "fanout-b.service", [1], "t")
GIB = 1024**3


def _running(current: str, high: str, pressure: str | None) -> str:
    props = (
        f"=== b\nActiveState=active\nResult=success\nExecMainStatus=0\n"
        f"MemoryCurrent={current}\nMemoryHigh={high}\nMemoryMax={6 * GIB}\n"
    )
    if pressure is not None:
        props += f"MemoryPressureFull={pressure}\n"
    return props + "--- stderr\n--- report\n"


# 4.78 GiB against a 4 GiB MemoryHigh with every task stalled, as batch 11948 read.
STALLED = _running(str(int(4.78 * GIB)), str(4 * GIB), "97.31")


def test_a_unit_stalled_over_its_memory_high_is_flagged():
    # fact: .claude/skills/issue-fanout/SKILL.md#3. Spawn
    st = parse_status([B], STALLED)[0]
    line, tier = status_line(st, B.host, B.branch, lambda *_: "", str)
    assert st.state == "running" and st.throttled and tier == 1
    assert (
        "on daniel-box run `systemctl --user set-property --runtime fanout-b.service "
        f"MemoryHigh={6 * GIB}`" in line
    )


@pytest.mark.parametrize(
    "block",
    [
        # Over MemoryHigh while reclaim keeps up: healthy batches do this every week.
        _running(str(int(4.2 * GIB)), str(4 * GIB), "0.40"),
        _running(str(4 * GIB), str(4 * GIB), "97.31"),
        # Stalled, but under MemoryHigh: the pressure comes from somewhere else.
        _running(str(3 * GIB), str(4 * GIB), "97.31"),
        _running(str(5 * GIB), "infinity", "97.31"),
        # No cgroup to read pressure from.
        _running(str(5 * GIB), str(4 * GIB), None),
        _running("[not set]", str(4 * GIB), "97.31"),
    ],
)
def test_a_unit_not_stalled_over_its_memory_high_is_clean(block):
    st = parse_status([B], block)[0]
    _, tier = status_line(st, B.host, B.branch, lambda *_: "", str)
    assert st.state == "running" and not st.throttled and tier == 0


def test_the_unit_read_takes_the_pressure_from_the_units_cgroup(tmp_path):
    systemctl = (
        'case "$*" in\n'
        '  *--value*) echo "/app.slice/fanout-b.service" ;;\n'
        f"  *) printf 'ActiveState=active\\nMemoryCurrent={5 * GIB}\\n"
        f"MemoryHigh={4 * GIB}\\nMemoryMax={6 * GIB}\\n' ;;\n"
        "esac\n"
    )
    cgroup = tmp_path / "cg" / "app.slice" / "fanout-b.service"
    cgroup.mkdir(parents=True)
    (cgroup / "memory.pressure").write_text(
        "some avg10=99.00 avg60=50.10 avg300=20.00 total=1\n"
        "full avg10=98.00 avg60=50.00 avg300=19.00 total=1\n"
    )
    out = run(
        ["sh", "-c", unit_props_command(B, cgroup_root=str(tmp_path / "cg"))],
        stub_bin=fake_bin(tmp_path / "bin", systemctl=systemctl),
        check=True,
    ).stdout
    assert "MemoryPressureFull=50.00\n" in out
    assert parse_status([B], out)[0].throttled


def test_status_names_a_throttled_batch_in_its_count_line_and_json_row(
    tmp_path, capsys
):
    manifest = Manifest("20260101T000012Z", "o", [B])
    save(manifest, root=tmp_path)
    tools, _ = fake_tools(answers={"daniel-box": ok(STALLED)})
    args = ["status", manifest.run_id, "--manifest-root", str(tmp_path)]
    assert main(args, tools) == 1
    assert "b throttled over MemoryHigh" in capsys.readouterr().out.splitlines()[0]
    assert main([*args, "--json"], tools) == 1
    (row,) = json.loads(capsys.readouterr().out)
    assert row["state"] == "running" and row["throttled"]
