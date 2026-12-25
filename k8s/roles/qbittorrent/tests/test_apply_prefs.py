"""Tests for the qBittorrent preference diff.

THE INJECTION POINT IS `diff_prefs`, DELIBERATELY. It takes (current, desired) and
returns the delta, so every case below exercises the decision the script actually makes
without a socket. Testing the HTTP transport instead would prove only that urllib works
and would leave the comparison — the part with the trap in it — unexercised.
"""

import fnmatch

import apply_prefs
import desired_prefs
import pytest


def _int_pref(key: str) -> int:
    value = apply_prefs.DESIRED[key]
    assert isinstance(value, int)
    return value


def test_no_changes_when_everything_matches() -> None:
    current = dict(apply_prefs.DESIRED)
    assert apply_prefs.diff_prefs(current, apply_prefs.DESIRED) == {}


def test_reports_current_and_desired_for_a_changed_key() -> None:
    current = dict(apply_prefs.DESIRED) | {"connection_speed": 30}
    assert apply_prefs.diff_prefs(current, apply_prefs.DESIRED) == {
        "connection_speed": (30, 100)
    }


def test_absent_key_counts_as_a_change() -> None:
    current = dict(apply_prefs.DESIRED)
    del current["hashing_threads"]
    changes = apply_prefs.diff_prefs(current, apply_prefs.DESIRED)
    assert changes == {"hashing_threads": ("<absent>", 2)}


def test_extra_keys_in_current_are_ignored() -> None:
    current = dict(apply_prefs.DESIRED) | {"web_ui_port": 8080, "dht": True}
    assert apply_prefs.diff_prefs(current, apply_prefs.DESIRED) == {}


@pytest.mark.parametrize(
    ("filename", "excluded"),
    [
        # The three fake-episode shapes indexers served.
        ("isooy2.exe", True),
        ("VisionQuest S01E05 Firewall 1080p WEB H264-EZTV.7z", True),
        ("[SubsPlease] Kimetsu no Yaiba - 05 (1080p) [57D14100].iso", True),
        ("Setup.EXE", True),
        # RAR volumes: nothing in the stack unpacks them, so they cannot be imported.
        ("show.s01e05.rar", True),
        ("show.s01e05.r00", True),
        ("show.s01e05.r17", True),
        # What a real release carries must still download.
        ("Show.S01E05.rmvb", False),
        ("Show.S01E05.1080p.WEB.H264-GRP.mkv", False),
        ("Show.S01E05.1080p.WEB.H264-GRP.mp4", False),
        ("[shincaps] Show - 12 (AT-X 1440x1080 MPEG2 AAC).ts", False),
        ("Show.S01E05.en.srt", False),
        ("Show.S01E05.ass", False),
        ("show.s01e05.nfo", False),
    ],
)
def test_excluded_file_names_skip_fakes_and_keep_real_releases(
    filename: str, excluded: bool
) -> None:
    # fact: k8s/roles/qbittorrent/CLAUDE.md#Throughput settings live on the PVC, not in this role
    assert apply_prefs.DESIRED["excluded_file_names_enabled"] is True
    patterns = desired_prefs.EXCLUDED_FILE_NAMES
    matched = any(fnmatch.fnmatchcase(filename.lower(), p.lower()) for p in patterns)
    assert matched is excluded


def test_every_desired_key_is_reported_when_current_is_empty() -> None:
    changes = apply_prefs.diff_prefs({}, apply_prefs.DESIRED)
    assert set(changes) == set(apply_prefs.DESIRED)


def test_desired_values_are_scalars_the_api_accepts() -> None:
    for key, value in apply_prefs.DESIRED.items():
        expected = str if key == "excluded_file_names" else bool | int
        assert isinstance(value, expected), f"{key} is {type(value).__name__}"


def test_a_dead_swarm_does_not_hold_a_download_slot() -> None:
    # fact: k8s/roles/qbittorrent/CLAUDE.md#Throughput settings live on the PVC, not in this role
    assert apply_prefs.DESIRED["dont_count_slow_torrents"] is True
    assert _int_pref("max_active_torrents") >= 4 * _int_pref("max_active_downloads")


def test_a_finished_torrent_does_not_seed() -> None:
    # fact: k8s/roles/qbittorrent/CLAUDE.md#Throughput settings live on the PVC, not in this role
    assert apply_prefs.DESIRED["max_ratio_enabled"] is True
    assert _int_pref("max_ratio") == 0
    assert _int_pref("max_active_uploads") == 0


def test_hashing_threads_stays_within_the_container_cpu_limit() -> None:
    assert _int_pref("hashing_threads") <= 2


def test_memory_working_set_fits_the_container_memory_limit() -> None:
    assert _int_pref("memory_working_set_limit") <= 1536


def test_checking_memory_use_leaves_room_under_the_container_memory_limit() -> None:
    assert _int_pref("checking_memory_use") <= 256


class _StubClient(apply_prefs.QbtClient):
    """Stands in for QbtClient so main()'s --dry-run exit code is tested without a socket.

    It skips the base __init__, so it builds no opener and can open no connection.
    """

    def __init__(self, preferences: dict[str, object]) -> None:
        self._preferences = preferences

    def login(self, username: str, password: str) -> None:
        pass

    def preferences(self) -> dict[str, object]:
        return self._preferences


def _run_dry_run(
    monkeypatch,
    current_preferences: dict[str, object],
) -> int:
    monkeypatch.setenv("QBT_USERNAME", "admin")
    monkeypatch.setenv("QBT_PASSWORD", "hunter2")
    return apply_prefs.main(
        ["--dry-run", "--url", "http://qbittorrent.test:8080"],
        client_factory=lambda base_url: _StubClient(current_preferences),
    )


def test_dry_run_exits_ok_when_nothing_has_changed(monkeypatch) -> None:
    exit_code = _run_dry_run(monkeypatch, dict(apply_prefs.DESIRED))
    assert exit_code == apply_prefs.EXIT_OK


def test_dry_run_exits_drift_when_a_preference_has_changed(monkeypatch) -> None:
    current: dict[str, object] = {**apply_prefs.DESIRED, "connection_speed": 30}
    exit_code = _run_dry_run(monkeypatch, current)
    assert exit_code == apply_prefs.EXIT_DRIFT


def test_missing_credentials_exits_bad_args(monkeypatch) -> None:
    monkeypatch.delenv("QBT_USERNAME", raising=False)
    monkeypatch.delenv("QBT_PASSWORD", raising=False)
    assert apply_prefs.main(["--dry-run"]) == apply_prefs.EXIT_BAD_ARGS
