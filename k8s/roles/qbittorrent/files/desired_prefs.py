"""The qBittorrent preferences this repo holds, for the hand run, the drift check and the Flux Job.

A module of its own because the Job census refuses the cookie jar and opener of `apply_prefs.py`.
"""

# The patterns behind `excluded_file_names` below; that key's comment says why each is here.
EXCLUDED_FILE_NAMES = (
    "*.exe",
    "*.scr",
    "*.com",
    "*.pif",
    "*.bat",
    "*.cmd",
    "*.msi",
    "*.lnk",
    "*.vbs",
    "*.ps1",
    "*.7z",
    "*.zip",
    "*.zipx",
    "*.arj",
    "*.iso",
    "*.rar",
    "*.r[0-9][0-9]",
)

# Chosen for a dial-only client: Mullvad has no port forwarding, so inbound never arrives.
DESIRED: dict[str, bool | int | str] = {
    "connection_speed": 100,
    "max_connec": 1000,
    "max_connec_per_torrent": 200,
    "announce_to_all_trackers": True,
    # Burst capacity, not reserved cores: the CPU limit is 2 and the request 100m.
    "hashing_threads": 2,
    # Inert on Linux: only persisted, never applied; the cgroup limit is the only memory bound.
    "memory_working_set_limit": 1024,
    # MiB held while hash-checking, on top of the session; raised so hashing is not window-bound.
    "checking_memory_use": 128,
    "preallocate_all": True,
    # Group piece requests by file extent, reducing write scatter. Modest on NVMe, free.
    "enable_piece_extent_affinity": True,
    # A torrent under the slow_torrent_* rates frees its max_active_downloads slot; a dead swarm held one.
    "dont_count_slow_torrents": True,
    # KiB/s and seconds: below both rates for the timer, a torrent counts as slow.
    "slow_torrent_dl_rate_threshold": 2,
    "slow_torrent_ul_rate_threshold": 2,
    "slow_torrent_inactive_timer": 60,
    "max_active_downloads": 10,
    # libtorrent's active_limit counts slow torrents too, so it must sit well above max_active_downloads.
    "max_active_torrents": 50,
    # Not throughput: skips fake-release executables/archives and RARs, which nothing here unpacks.
    "excluded_file_names_enabled": True,
    # The WebUI API joins and splits this list on "\n" (appcontroller.cpp).
    "excluded_file_names": "\n".join(EXCLUDED_FILE_NAMES),
    # DECIDED: no seeding; every indexer is public, so a torrent stops at ratio 0 (operator, 2026-12-09).
    "max_ratio_enabled": True,
    "max_ratio": 0,
    "max_ratio_act": 0,
    "max_active_uploads": 0,
    "max_seeding_time_enabled": False,
    # Local peer discovery is LAN multicast, which never crosses the wg0 tunnel all traffic is bound to.
    "lsd": False,
}
