"""claude-cgroup-metrics.sh must emit the cgroup counters Prometheus needs for the Claude hosts.

The script writes them as a node-exporter textfile gauge set (k8s/roles/node-exporter/CLAUDE.md
describes the `--collector.textfile.directory` hook).

Run: uv run pytest hosts/tests/claude_code/test_claude_cgroup_metrics.py
"""

import subprocess
from pathlib import Path

import pytest
from lib.proc_testing import run
from _setup_render import CLAUDE_CODE

SCRIPT = CLAUDE_CODE / "files" / "claude-cgroup-metrics.sh"

RC_UNIT = "homelab-claude-rc.service"

CGROUPS = {
    "fleet": "user.slice",
    "claude-rc": f"user.slice/{RC_UNIT}",
    "user-1000-slice": "user.slice/user-1000.slice",
}


def _write_cgroup_fixture(cgroot: Path, rel: str) -> Path:
    d = cgroot / rel
    d.mkdir(parents=True, exist_ok=True)
    (d / "memory.current").write_text("399777792\n")
    (d / "memory.swap.current").write_text("0\n")
    (d / "memory.events").write_text(
        "low 0\nhigh 3\nmax 0\noom 0\noom_kill 0\noom_group_kill 0\n"
    )
    (d / "memory.events.local").write_text(
        "low 0\nhigh 1\nmax 0\noom 0\noom_kill 0\noom_group_kill 0\n"
    )
    (d / "memory.pressure").write_text(
        "some avg10=0.00 avg60=0.00 avg300=0.00 total=291\n"
        "full avg10=0.00 avg60=0.00 avg300=0.00 total=291\n"
    )
    (d / "cpu.stat").write_text("usage_usec 67096514000\nnr_periods 0\n")
    (d / "pids.current").write_text("65\n")
    return d


def _run(cgroot: Path, textfile_dir: Path) -> subprocess.CompletedProcess:
    env = {
        "CGROOT": str(cgroot),
        "TEXTFILE_DIR": str(textfile_dir),
        "PATH": "/usr/bin:/bin",
    }
    return run(["bash", str(SCRIPT)], env=env, check=False)


@pytest.fixture()
def full_fixture(tmp_path: Path) -> tuple[Path, Path]:
    cgroot = tmp_path / "cgroup"
    for rel in CGROUPS.values():
        _write_cgroup_fixture(cgroot, rel)
    textfile_dir = tmp_path / "textfile"
    textfile_dir.mkdir()
    return cgroot, textfile_dir


def test_emits_every_metric_family_for_both_cgroups(
    full_fixture: tuple[Path, Path],
) -> None:
    cgroot, textfile_dir = full_fixture
    result = _run(cgroot, textfile_dir)
    assert result.returncode == 0, result.stderr

    out = (textfile_dir / "claude_cgroup.prom").read_text()
    families = [
        "claude_cgroup_memory_current_bytes",
        "claude_cgroup_memory_swap_current_bytes",
        "claude_cgroup_memory_events_total",
        "claude_cgroup_memory_events_local_total",
        "claude_cgroup_memory_pressure_stalled_usec_total",
        "claude_cgroup_cpu_usage_usec_total",
        "claude_cgroup_pids_current",
    ]
    for family in families:
        assert f"# TYPE {family}" in out, f"{family} missing its TYPE line: {out}"
        for label in CGROUPS:
            assert f'{family}{{cgroup="{label}"' in out, (
                f"{family} missing a sample for cgroup={label}: {out}"
            )

    assert 'claude_cgroup_memory_events_total{cgroup="claude-rc",event="high"} 3' in out
    # The local file, read apart: the fleet's own MemoryHigh, not its batches'.
    assert (
        'claude_cgroup_memory_events_local_total{cgroup="fleet",event="high"} 1' in out
    )
    for line in out.splitlines():
        if line and not line.startswith("#"):
            name_labels, _, value = line.rpartition(" ")
            assert name_labels and value, f"malformed metric line: {line!r}"
            float(value)


@pytest.mark.parametrize("parent", ["user.slice", "system.slice"])
def test_the_packaged_remote_control_unit_is_found_under_either_slice(
    tmp_path: Path, parent: str
) -> None:
    """Its `Slice=` puts it in user.slice; one started before that line sits in system.slice."""
    _write_cgroup_fixture(tmp_path / "cgroup", f"{parent}/{RC_UNIT}")
    out = _run_batches(tmp_path)
    assert 'claude_cgroup_memory_current_bytes{cgroup="claude-rc"}' in out, out


def test_output_file_is_world_readable(full_fixture: tuple[Path, Path]) -> None:
    """node-exporter's container reads this file as a non-root user; mktemp defaults to 0600,
    which reads as node_textfile_scrape_error=1 rather than a clean skip."""
    cgroot, textfile_dir = full_fixture
    _run(cgroot, textfile_dir)
    mode = (textfile_dir / "claude_cgroup.prom").stat().st_mode & 0o777
    assert mode == 0o644, f"expected mode 644, got {oct(mode)}"


def _write_batch_unit(cgroot: Path, rel: str, *, stat: bool = True) -> None:
    d = cgroot / rel
    d.mkdir(parents=True)
    if stat:
        (d / "memory.stat").write_text("anon 48394240\nfile 315789312\nkernel 9000\n")
    (d / "memory.peak").write_text("6121443328\n")
    (d / "cpu.stat").write_text("usage_usec 1585000000\nuser_usec 1\n")
    (d / "pids.current").write_text("12\n")


def _run_batches(tmp_path: Path) -> str:
    textfile_dir = tmp_path / "textfile"
    textfile_dir.mkdir()
    result = _run(tmp_path / "cgroup", textfile_dir)
    assert result.returncode == 0, result.stderr
    return (textfile_dir / "claude_cgroup.prom").read_text()


def test_a_fanout_batch_unit_under_any_user_manager_gets_its_series(
    tmp_path: Path,
) -> None:
    """The named member: a batch under another uid's manager, in a nested slice, is found.

    anon and file are split because memory.current and the peak both count page cache, and
    the reservation has to cover anon.
    """
    _write_batch_unit(
        tmp_path / "cgroup",
        "user.slice/user-1001.slice/user@1001.service/app.slice/fanout-5651-5654.service",
    )
    out = _run_batches(tmp_path)
    for line in (
        'claude_fanout_batch_memory_bytes{batch="5651-5654",kind="anon"} 48394240',
        'claude_fanout_batch_memory_bytes{batch="5651-5654",kind="file"} 315789312',
        'claude_fanout_batch_memory_bytes{batch="5651-5654",kind="peak"} 6121443328',
        'claude_fanout_batch_cpu_usage_usec_total{batch="5651-5654"} 1585000000',
        'claude_fanout_batch_pids_current{batch="5651-5654"} 12',
    ):
        assert line in out, out
    assert 'kind="kernel"' not in out, out


def _write_plane(cgroot: Path, slice_name: str, anon: int) -> None:
    d = cgroot / slice_name
    d.mkdir(parents=True, exist_ok=True)
    (d / "memory.stat").write_text(f"anon {anon}\nfile 2000\nkernel 300\nshmem 7\n")
    (d / "memory.swap.current").write_text("40\n")


def test_each_plane_reports_anon_file_kernel_and_swap(tmp_path: Path) -> None:
    """The fleet cap is derived from these: MemAvailable nets out each plane's anon and kernel."""
    cgroot = tmp_path / "cgroup"
    for slice_name, anon in (
        ("user.slice", 11),
        ("kubepods.slice", 22),
        ("system.slice", 33),
    ):
        _write_plane(cgroot, slice_name, anon)
    out = _run_batches(tmp_path)
    for plane, anon in (("user", 11), ("kubepods", 22), ("system", 33)):
        for kind, value in (
            ("anon", anon),
            ("file", 2000),
            ("kernel", 300),
            ("swap", 40),
        ):
            line = f'claude_host_plane_memory_bytes{{plane="{plane}",kind="{kind}"}} {value}'
            assert line in out, out
    assert 'kind="shmem"' not in out, out
    # The ClaudeCgroup* rules carry no cgroup filter, so a pod's OOM there pages as the fleet's.
    alerted = [ln for ln in out.splitlines() if ln.startswith("claude_cgroup_")]
    assert alerted and not any("kubepods" in ln or "system" in ln for ln in alerted)
