"""When each secret's ciphertext last changed, read out of git.

A real rotation changes a value in `secrets/secrets.yml`, or in the secret's own file under
`secrets/values/`. It leaves the registry's `last_rotated` behind, and a rotation nobody
recorded then ages into a false OVERDUE. These functions read the date back out of the git
history. `secret_rotation.py sync` writes it into the registry, where every reader takes its
dates from, and `audit --check` fails on a row left far behind.

Nothing here decrypts. Every read goes through `tools.git`, so a test drives the whole
derivation off a synthetic history.
"""

import datetime as dt
import subprocess
from collections.abc import Mapping

import yaml


from lib import secret_store
from secrets_mgmt.rotation_tools import RotationTools
from secrets_mgmt.secrets_lib.registry_model import Registry

# Repo-relative for git revspecs; `rotation_tools.SECRETS_FILE` is the absolute spelling for callers
# that open the file.
SECRETS_GIT_PATH = "secrets/secrets.yml"
# The directory every SOPS file sat under before ADR 0030 renamed it to `secrets/`. The walks
# read a file's history across the rename, so its older revisions are read at this path.
PRE_RENAME_DIR = "ansible/vars/"  # DECIDED: kept, the walks cross the rename (ADR-0030)
RENAMED_DIR = "secrets/"

# new name -> the name the same secret was stored under before it was renamed.
#
# A rename rewrites the ciphertext even when the plaintext is untouched: SOPS binds each
# value's ciphertext to its key path, so re-keying it forces a re-encrypt. A reader that
# compared values alone would call the rename commit a rotation and reset the clock on a
# credential nobody rotated — the same class of false clear that the reordering case in
# `ciphertext_rotation_dates` guards against, one level down.
#
# A renamed key gets NO derived date from before its rename: the walk stops at the boundary
# rather than following the old spelling backwards. Its pre-rename history is frozen into
# `secrets/secret_rotation.yml` at rename time instead, by carrying over the date the
# derivation reported on the commit before. A later real rotation derives normally, because
# both revisions then spell the key the same way.
#
# Written as prefix pairs rather than a literal name-to-name table because gitleaks reads
# `"<name>": "<name>"` as an api-key assignment and fails the commit on it. Merge a rename
# that does not share a prefix in with `|`.
RENAMED_FROM: dict[str, str] = {
    f"longhorn_b2_{suffix}": f"kopia_b2_{suffix}"
    for suffix in ("application_key", "bucket", "endpoint", "key_id")
} | {
    f"discord_alert_{suffix}": f"gitops_deploy_discord_{suffix}"
    for suffix in ("webhook",)
}

# Keys dropped with the service that read them rather than renamed. With `RENAMED_FROM` they must
# account for every departed name (`test_departed_secrets_are_accounted_for`); names only, never
# values.
RETIRED: frozenset[str] = frozenset(
    {
        # CrowdSec posts no ban to Discord, and only that post fetched a map image.
        "crowdsec_discord_webhook_url",
        "crowdsec_mapquest_api_key",
        # The Pi's Alloy container signed in to Loki with it; the log forwarder needs no password.
        "alloy_pi_http_password",
        # The weekly eval sweep read it. A hand run of evals/cases/ takes a key made for that run.
        "anthropic_api_key",
        # Healthchecks.io alerts by email, and nothing posts to that Discord channel.
        "healthchecks_discord_webhook_url",
        # Ansible's privilege escalation read it; nothing did once the Ansible tree was deleted.
        "become_password",
        # code-server's sudo password: no_new_privs and the read-only root left it inert.
        "code_server_sudo_password",
        # Karakeep tags with Claude, and the one n8n workflow that held a copy is archived.
        "karakeep_gemini_api_key",
        # Lidarr skips its own login form for a LAN client, and nothing else signed in through it.
        "lidarr_ui_password",
        "lidarr_ui_username",
        # The GitHub App that was to record a tested tree, withdrawn before anything read it.
        "tested_tree_app_private_key",
        # beszel, foundry and wallabag left with Duplicati.
        "beszel_agent_key",
        "beszel_password",
        "beszel_system",
        "foundry_password",
        "foundry_username",
        "wallabag_db_name",
        "wallabag_db_password",
        "wallabag_db_user",
        "wallabag_mysql_root_password",
        # Split into the gitops alive/status tokens, minted fresh.
        "gitops_deploy_kuma_push_token",
        # WireGuard settings that wg0.conf replaced.
        "wireguard_interface_address",
        "wireguard_interface_dns",
        "wireguard_peer_endpoint",
        "wireguard_peer_public_key",
        # recyclarr's monitor token.
        "monitor_bridge_recyclarr_push_token",
        # portainer's credentials.
        "portainer_agent_secret",
        "portainer_api_key",
        "kopia_password",
        "kopia_restore_drill_push_token",
        "monitor_bridge_b2_push_token",
        "monitor_bridge_b2_trend_push_token",
        "monitor_bridge_content_verify_push_token",
        "monitor_bridge_kopia_push_token",
        "monitor_bridge_maintenance_push_token",
        "monitor_bridge_verify_push_token",
        # The Docker prometheus remote-write reader's token.
        "monitor_bridge_remote_write_push_token",
        "crowdsec_bouncer_api_key",
        "crowdsec_bouncer_docker_traefik_key",
        "pihole_api_key",
        # Docker-era fleet and disk-prune monitors.
        "docker_fleet_push_token",
        "monitor_bridge_disk_prune_push_token",
        # beszel's Authelia hash, the docker-user monitor and traefik basic-auth.
        "authelia_beszel_password_hash",
        "monitor_bridge_docker_user_push_token",
        "traefik_password",
        "traefik_user",
        # wg-easy's hash lives outside SOPS.
        "wg_easy_password_hash",
        # crowdsec's console password and the healthchecks SMTP password.
        "crowdsec_password",
        "healthchecks_smtp_password",
        # A duplicate of a value held elsewhere; the Django signing key is a different credential,
        # not this one renamed.
        "healthchecks_smtp_user",
        # The staging-backfill ratchet's Kuma push token.
        "monitor_bridge_staging_backfill_push_token",
        # The remember log-rotation check's Kuma push token.
        "remember_logs_push_token",
        # The Cluster Prometheus gate's Kuma push token.
        "monitor_bridge_cluster_prometheus_push_token",
        "staging_gate_ssh_key",
        "healthchecks_password",
        "healthchecks_secret_key",
        # The vault connector's Authelia client became public, with no secret.
        "vault_mcp_oidc_client_secret",
        "vault_mcp_oidc_client_secret_hash",
        # Published as a variable; estate/vars.yml holds it.
        "domain",
        "monitor_bridge_kuma_notify_failures_push_token",
        "monitor_bridge_loki_push_token",
        "monitor_bridge_loki_reachable_push_token",
        "daniel_box_disk_push_token",
        "monitor_bridge_targets_push_token",
        "monitor_bridge_cluster_targets_push_token",
        "monitor_bridge_promtail_dropped_push_token",
        # A4:
        "monitor_bridge_cert_push_token",
        "monitor_bridge_traefik_push_token",
        "monitor_bridge_traefik_latency_push_token",
        "monitor_bridge_traefik_404_push_token",
        "monitor_bridge_traefik_421_push_token",
        # A2:
        "monitor_bridge_restarts_push_token",
        "monitor_bridge_oom_push_token",
        "monitor_bridge_cpu_push_token",
        # A5:
        "monitor_bridge_longhorn_volumes_push_token",
        "monitor_bridge_pvc_push_token",
        "monitor_bridge_snapshot_headroom_push_token",
        "monitor_bridge_kubelet_readonly_push_token",
        "monitor_bridge_etcd_db_size_push_token",
        # A1:
        "monitor_bridge_disk_push_token",
        "monitor_bridge_mem_push_token",
        "monitor_bridge_host_temp_push_token",
        "monitor_bridge_ups_push_token",
        # A7 and B8:
        "monitor_bridge_k8s_workloads_push_token",
        "monitor_bridge_pi_push_token",
        # B1:
        "longhorn_backup_push_token",
        "etcd_snapshot_push_token",
        "manifest_prune_push_token",
        "release_staleness_push_token",
        "live_drift_push_token",
        # B3:
        "ruleset_drift_push_token",
        "interaction_limit_push_token",
        # B5:
        "pi_sd_health_push_token",
        "pi_recovery_push_token",
        # B6a:
        "artifacts_sync_push_token",
        "claude_otel_push_token",
        # B7:
        "arr_autoblock_push_token",
        "cloudflare_ddns_direct_push_token",
        "cloudflare_ddns_proxied_push_token",
        "monitor_bridge_pi_peers_push_token",
        # B2 and B4:
        "docs_refresh_push_token",
        "homelab_eval_push_token",
        "secret_rotation_push_token",
        "setup_drift_push_token",
        "loki_route_witness_push_token",
        "loki_route_witness_daniel_server_push_token",
        "ups_secondary_push_token",
        "ups_secondary_daniel_server_push_token",
        "monitor_bridge_fake_remux_push_token",
        "monitor_bridge_fake_remux_replace_push_token",
        "mkv_attachment_repair_push_token",
        "etcd_drill_full_push_token",
        "etcd_drill_fence_push_token",
        "monitor_bridge_renovate_alive_push_token",
        "renovate_agent_kuma_push_token",
        # B6b:
        "crowdsec_remote_allowlist_push_token",
        "monitor_bridge_appsec_push_token",
        "monitor_bridge_home_allowlist_push_token",
        "monitor_bridge_configarr_push_token",
        "monitor_bridge_janitorr_push_token",
        # B6c:
        "registry_gc_push_token",
        # M6 C-5: Kuma's last status-page token, its login and its Prometheus scrape key.
        "kuma_status_page_sync_push_token",
        "prometheus_kuma_api_key",
        "uptime_kuma_password",
        "uptime_kuma_username",
        "aide_daniel_box_push_token",
        "aide_daniel_pi_push_token",
        "aide_daniel_server_push_token",
        "rkhunter_daniel_box_push_token",
        "rkhunter_daniel_pi_push_token",
        "rkhunter_daniel_server_push_token",
        # monitor-bridge's push tokens; it exports metrics and pushes nothing.
        "monitor_bridge_arr_queue_push_token",
        "monitor_bridge_b2_reachable_push_token",
        "monitor_bridge_b2_storage_push_token",
        "monitor_bridge_bazarr_push_token",
        "monitor_bridge_cloudflare_drift_push_token",
        "monitor_bridge_discord_push_token",
        "monitor_bridge_etcd_drill_push_token",
        "monitor_bridge_gitops_alive_push_token",
        "monitor_bridge_gitops_status_push_token",
        "monitor_bridge_ha_push_token",
        "monitor_bridge_healthchecks_drift_push_token",
        "monitor_bridge_host_packages_push_token",
        "monitor_bridge_n8n_push_token",
        "monitor_bridge_prometheus_push_token",
        "monitor_bridge_prowlarr_indexers_push_token",
        "monitor_bridge_r2_usage_push_token",
        "monitor_bridge_scrutiny_push_token",
        "monitor_bridge_speedtest_push_token",
        "monitor_bridge_swallowed_verdicts_push_token",
        "monitor_bridge_wan_reachable_push_token",
        # R4: its only reader was the render_records role, since deleted.
        "render_records_push_token",
        "flux_github_status_token",
        # The B2 bucket name, which the BackupTarget renders from inventory.
        "longhorn_b2_bucket",
        # vault-mcp's slice-2 LAN bearer token, which Authelia OAuth replaced.
        "vault_mcp_token",
        # Read by nothing: happy's relay secret, terraria's unset server password, crowdsec's
        # console login and a CoinMarketCap key.
        "coinmarket_api_key",
        "crowdsec_username",
        "handy_master_secret",
        "terraria_password",
    }
)


# DECIDED: a commit reads as a whole-file re-encrypt when it changes the ciphertext of at
# least 90% of the keys the two revisions share, and at least 10 keys are shared (so a
# file with only a handful of secrets can't hit the fraction on an ordinary rotation).
# Measured: 3e731bcec (a merge-conflict re-encrypt) changed 165 of 166 shared keys
# (99.4%); every other commit in the last 25 changed 0-2 (<=1.2%). 90% sits far above that
# noise floor and well below "half the registry rotated at once", which a real bulk
# rotation could plausibly do and this guard must not swallow.
_REENCRYPT_FRACTION = 0.9
_REENCRYPT_MIN_SHARED = 10


def _is_whole_file_reencrypt(newer: dict[str, str], current: dict[str, str]) -> bool:
    """True when `current` differs from `newer` at nearly every key both revisions share.

    Resolving a merge conflict on secrets.yml means decrypting both sides and re-encrypting
    the merged result, which assigns every value a fresh SOPS nonce whether or not its
    plaintext changed. That is indistinguishable, key by key, from a real rotation — the
    whole-file version of the single-key case `RENAMED_FROM` guards, where re-keying a
    value also forces a re-encrypt with nothing rotated. See `_REENCRYPT_FRACTION` for the
    threshold and the measurement behind it.
    """
    shared = set(newer) & set(current)
    if len(shared) < _REENCRYPT_MIN_SHARED:
        return False
    changed = sum(1 for name in shared if newer[name] != current[name])
    return changed / len(shared) >= _REENCRYPT_FRACTION


def rotation_evidence(
    name: str,
    newer_value: str,
    older: dict[str, str],
    renamed_from: Mapping[str, str] = RENAMED_FROM,
) -> bool:
    """True when `older` shows `name` held a value different from `newer_value`.

    False at a rename boundary — where the older revision spells the key its old way under
    `renamed_from` — because a rename is not a rotation. See `RENAMED_FROM`.
    """
    if name in older:
        return older[name] != newer_value
    was = renamed_from.get(name)
    if was is not None and was in older:
        return False
    return True


def ciphertext_at(
    rev: str, tools: RotationTools, path: str = SECRETS_GIT_PATH
) -> dict[str, str]:
    """name -> stored ciphertext of the SOPS file `path` at `rev`.

    Never decrypts: the `diff=sops` textconv driver rewrites diff output only, so `git show
    <rev>:<path>` streams the raw blob.
    """
    return secret_store.parse(tools.git("show", f"{rev}:{path}"), f"{rev}:{path}")


def _log(tools: RotationTools, *paths: str) -> list[tuple[str, str, list[str]]]:
    """Every commit that touched `paths`, newest first, as (sha, "YYYY-MM-DD", paths touched)."""
    out = tools.git(
        "log", "--no-renames", "--name-only", "--format=@%H %ad", "--date=short",
        "--", *paths,
    )  # fmt: skip
    commits = []
    for block in out.split("@")[1:]:
        head, *touched = [line for line in block.splitlines() if line]
        sha, day = head.split(" ", 1)
        commits.append((sha, day, touched))
    return commits


def _revisions(
    tools: RotationTools, path: str = SECRETS_GIT_PATH
) -> list[tuple[str, str, str]]:
    """Every commit that touched `path`, newest first, as (sha, "YYYY-MM-DD", path at sha).

    A commit from before ADR 0030's rename touched the file under `PRE_RENAME_DIR`.
    """
    paths = [path]
    if path.startswith(RENAMED_DIR):
        paths.append(PRE_RENAME_DIR + path.removeprefix(RENAMED_DIR))
    return [
        (sha, day, path if path in touched or not touched else touched[0])
        for sha, day, touched in _log(tools, *paths)
    ]


def ciphertext_rotation_dates(
    tools: RotationTools, path: str = SECRETS_GIT_PATH
) -> dict[str, dt.date]:
    """name -> date of the newest commit that changed that secret's ciphertext.

    `path` is the SOPS file to walk: `secrets.yml`, or a per-host file. Only the
    `secrets.yml` walk keeps the whole-file re-encrypt guard (`_rotation_walk`).

    Compares the parsed value per key rather than the diff text. A commit that only
    reorders or regroups secrets.yml rewrites lines without changing any value, and a
    line-level reader would call every secret freshly rotated — marking genuinely
    overdue ones green. ca5ae25b rewrote 149 of 156 lines doing exactly that.

    A commit that resolves a merge conflict on secrets.yml is the same trap one level up:
    decrypting both sides and re-encrypting the merged result assigns every value a fresh
    SOPS nonce, so every ciphertext changes with no plaintext touched. `_is_whole_file_reencrypt`
    is that case's guard, sitting beside `RENAMED_FROM` (its single-key analogue). 3e731bcec
    changed 165 of 166 tracked keys resolving exactly this kind of conflict.
    """
    walked = _rotation_walk(tools, path)
    return {name: dt.date.fromisoformat(day) for name, (_sha, day) in walked.items()}


def ciphertext_rotation_commits(
    tools: RotationTools, path: str = SECRETS_GIT_PATH
) -> dict[str, str]:
    """name -> SHA of the newest commit that changed that secret's ciphertext in `path`.

    The sibling of `ciphertext_rotation_dates` that `host_secrets.py check` orders with
    `git merge-base --is-ancestor`, because a day cannot order two commits made on one day.
    A rename counts as a change here: a host copy has to postdate the commit that first
    stored the value under its current name, whatever `RENAMED_FROM` says about rotation.
    """
    walked = _rotation_walk(tools, path, renamed_from={})
    return {name: sha for name, (sha, _day) in walked.items()}


def _rotation_walk(
    tools: RotationTools, path: str, renamed_from: Mapping[str, str] = RENAMED_FROM
) -> dict[str, tuple[str, str]]:
    """name -> (SHA, "YYYY-MM-DD") of the newest commit that changed the key in `path`.

    Only a key that the newest revision of `path` holds has an entry.
    """
    # DECIDED: the whole-file re-encrypt guard runs for `secrets.yml` only. Every
    # `host_secrets.py sync` rewrites each value of a host file, and that commit is the event
    # the host-file check looks for. With the guard, a host file of `_REENCRYPT_MIN_SHARED`
    # keys or more would have its `sync` commits skipped and a correct copy would fail.
    guard = path == SECRETS_GIT_PATH
    revs = _revisions(tools, path)
    found: dict[str, tuple[str, str]] = {}
    if not revs:
        return found
    tracked = set(ciphertext_at(revs[0][0], tools, revs[0][2]))
    newer: dict[str, str] = {}
    newer_rev = newer_day = ""
    for rev, day, at in revs:
        current = ciphertext_at(rev, tools, at)
        reencrypt = guard and _is_whole_file_reencrypt(newer, current)
        for name, value in newer.items():
            if name in found or name not in tracked:
                continue
            if reencrypt and name in current:
                # Every shared key changed here because the whole file was re-encrypted, not because
                # this one rotated; leave it undated and keep walking so an earlier real rotation is
                # still found.
                continue
            if rotation_evidence(name, value, current, renamed_from):
                found[name] = (newer_rev, newer_day)
        if tracked <= set(found):
            break
        newer, newer_rev, newer_day = current, rev, day
    # Whatever never changed existed back to the oldest revision, the best evidence of when its
    # value was set.
    for name in tracked & newer.keys():
        found.setdefault(name, (newer_rev, newer_day))
    return found


def value_rotation_dates(tools: RotationTools) -> dict[str, dt.date]:
    """name -> date of the newest commit that changed the value in the secret's own file.

    A secret that moved out of `secrets.yml`, or was renamed (`RENAMED_FROM`), has no date until
    its value changes again. Either one encrypts the value afresh without rotating it, and the
    registry holds the date the value already had.
    """
    live = secret_store.value_names_at(tools.git, "HEAD")
    found: dict[str, dt.date | None] = {}
    for sha, day, touched in _log(tools, secret_store.VALUES_PATH):
        names = (secret_store.value_names_in(touched) & live) - found.keys()
        if not names:
            continue
        before = f"{sha}^"
        held = secret_store.value_names_at(tools.git, before)
        stored = secret_store.store_at(tools.git, before) if names - held else {}
        for name in names:
            if name not in held:
                carried = {name, RENAMED_FROM.get(name)} & (held | stored.keys())
                found[name] = None if carried else dt.date.fromisoformat(day)
            elif secret_store.value_at(tools.git, sha, name) != secret_store.value_at(
                tools.git, before, name
            ):
                found[name] = dt.date.fromisoformat(day)
    return {name: day for name, day in found.items() if day is not None}


class GitDatesUnavailable(Exception):
    """Git cannot say when a secret's value last changed; the message says why."""


def is_shallow(tools: RotationTools) -> bool:
    """Whether the clone lacks history, so a walk would date a value at the wrong commit."""
    return tools.git("rev-parse", "--is-shallow-repository").strip() == "true"


def derived_rotation_dates(tools: RotationTools) -> dict[str, dt.date]:
    """name -> date git shows the secret's value last changed, wherever the store holds it.

    Raises:
        GitDatesUnavailable: The clone is shallow, git failed, or a revision does not parse.
            An empty result would read as "no row trails git".
    """
    try:
        if is_shallow(tools):
            raise GitDatesUnavailable(
                "the clone is shallow: fetch full history (`git fetch --unshallow`)"
            )
        return ciphertext_rotation_dates(tools) | value_rotation_dates(tools)
    except subprocess.CalledProcessError as exc:
        raise GitDatesUnavailable((exc.stderr or "").strip() or str(exc)) from exc
    except yaml.YAMLError as exc:
        # The error text quotes the file, so only its type is safe to print.
        reason = f"a committed revision does not parse ({type(exc).__name__})"
        raise GitDatesUnavailable(reason) from exc
    except (OSError, ValueError) as exc:
        raise GitDatesUnavailable(str(exc)) from exc


# DECIDED: `audit --check` lets a row trail git by this many days instead of none. A squash
# merge dates the change to the day it merges, which can be after the day `sync` wrote on the
# branch, so an exact check would fail every PR once such a merge lands. A row that trails only
# brings a reminder forward by as many days, and never delays one.
MERGE_GRACE = dt.timedelta(days=30)


def _behind(
    reg: Registry, dates: Mapping[str, dt.date]
) -> dict[str, tuple[dt.date, dt.date]]:
    """name -> (recorded, git's date) for each row git shows a later change for."""
    return {
        name: (entry.last_rotated, dates[name])
        for name, entry in reg.entries.items()
        if entry.last_rotated and name in dates and entry.last_rotated < dates[name]
    }


def rows_left_behind(reg: Registry, dates: Mapping[str, dt.date]) -> list[str]:
    """The rows whose date is more than `MERGE_GRACE` older than git's, sorted."""
    behind = _behind(reg, dates).items()
    return sorted(name for name, (old, new) in behind if new - old > MERGE_GRACE)


def advance_last_rotated(
    reg: Registry, dates: Mapping[str, dt.date]
) -> list[tuple[str, str, str]]:
    """Move `last_rotated` forward where git shows a later change.

    Returns (name, old, new) for each row advanced. Mutates `reg`; the caller saves it.

    Advance-only, so it can clear an overdue secret that a real rotation already fixed and never
    create one. A date `record` set for an app-side rotation can be later than git's, and stays.
    """
    # DECIDED: git evidence beats an older recorded date even though it can overstate freshness
    # for a credential minted before this file's first commit (2026-01-17) — such a secret dates
    # to when it was committed, not when it was created. The older row is not a better reading:
    # rows registered before 2026-12-24 took an invented, backdated date. That fiction is what
    # aged calendar_1 into a false OVERDUE and took the monitor down on 2026-08-25.
    behind = _behind(reg, dates)
    for name, (_old, new) in behind.items():
        reg.entries[name].last_rotated = new
    return [(n, old.isoformat(), new.isoformat()) for n, (old, new) in behind.items()]


def historical_names(tools: RotationTools) -> set[str]:
    """Every secret any committed revision has held, in either place. Names, never values."""
    names: set[str] = set()
    for _rev, _day, touched in _log(tools, secret_store.VALUES_PATH):
        names |= secret_store.value_names_in(touched)
    for rev, _day, at in _revisions(tools):
        names |= set(ciphertext_at(rev, tools, at))
    return names


def undeclared_departures(
    history: set[str],
    current: set[str],
    *,
    renamed_from: Mapping[str, str] = RENAMED_FROM,
    retired: frozenset[str] = RETIRED,
) -> set[str]:
    """Names the store once held and holds no longer that neither table accounts for.

    Each one is a rename nobody recorded or a retirement nobody listed, and the two look the
    same from here — which is why the tables exist rather than a heuristic.
    """
    return (history - current) - set(renamed_from.values()) - retired


def revived_departures(
    current: set[str],
    *,
    renamed_from: Mapping[str, str] = RENAMED_FROM,
    retired: frozenset[str] = RETIRED,
) -> set[str]:
    """Names a table calls gone that the store holds again.

    A revived `RENAMED_FROM` source makes `rotation_evidence` read the live key as a rename
    boundary, so it stops dating the target. A revived `RETIRED` name only lies, but a table
    that lies once is a table nobody trusts.
    """
    return (set(renamed_from.values()) | retired) & current
