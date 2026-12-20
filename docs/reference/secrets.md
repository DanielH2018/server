---
generated_from: scripts/docs/reference/secrets.py
generated_at: 2026-12-20 06:17 UTC
generated_sha: df56b59fd
---

!!! warning "Generated file — do not edit"
    This page is rendered from this repository by `scripts/docs/reference/secrets.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Secrets

136 secret(s) in the rotation registry (`secrets/secret_rotation.yml`).

!!! note "Names and dates only"
    This page is generated from the plaintext rotation registry. No secret VALUE is read here, and the generator never opens the encrypted store or invokes the decryption tool — a test enforces that.


## pinned

DANGER — rotating it breaks decryption or locks out access. Follow the procedure in the runbook, never the generic rotate path.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `authelia_storage` | 2025-06-27 | 2027-05-05 | 136 |
| `livesync_e2ee_passphrase` | 2026-04-26 | 2028-04-18 | 485 |
| `zigbee_network_key` | 2026-05-26 | 2028-05-19 | 516 |

## assisted

needs a human to mint the new value in the app, then `sops set` it.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `airflow_api_jwt_secret` | 2026-09-20 | 2027-08-27 | 250 |
| `airflow_github_token` | 2026-03-07 | 2027-02-15 | 57 |
| `airflow_ha_token` | 2026-08-20 | 2027-07-27 | 219 |
| `airflow_postgres_password` | 2026-09-17 | 2027-09-07 | 261 |
| `airflow_warehouse_reader_password` | 2026-06-13 | 2027-05-24 | 155 |
| `airflow_warehouse_writer_password` | 2026-05-09 | 2027-04-21 | 122 |
| `alloy_pi_http_password` | 2026-04-25 | 2027-04-17 | 118 |
| `anthropic_api_key` | 2026-11-15 | 2027-10-20 | 304 |
| `arr_discord_webhook_url` | 2026-09-07 | 2027-08-30 | 253 |
| `authelia_agent_password` | 2026-08-27 | 2027-08-18 | 241 |
| `authelia_agent_password_argon2` | 2026-07-16 | 2027-06-18 | 180 |
| `authelia_claude_password` | 2026-01-05 | 2026-12-19 | -1 |
| `authelia_claude_password_argon2` | 2025-12-25 | 2026-12-20 | 0 |
| `authelia_claude_totp_secret` | 2026-02-03 | 2027-01-26 | 37 |
| `authelia_client_password_hash` | 2025-10-08 | 2026-09-15 | -96 |
| `authelia_jwt` | 2026-01-02 | 2026-12-06 | -14 |
| `authelia_oidc_hmac_secret` | 2026-02-04 | 2027-01-31 | 42 |
| `authelia_oidc_rsa_key_content` | 2026-05-15 | 2027-04-29 | 130 |
| `authelia_password` | 2026-07-23 | 2027-07-05 | 197 |
| `authelia_password_argon2` | 2026-02-12 | 2027-01-18 | 29 |
| `authelia_redis_password` | 2026-06-13 | 2027-06-03 | 165 |
| `authelia_secret` | 2025-12-15 | 2026-12-08 | -12 |
| `bazarr_api_key` | 2026-08-30 | 2027-08-24 | 247 |
| `calendar_1` | 2026-08-30 | 2027-08-22 | 245 |
| `calendar_2` | 2026-05-21 | 2027-05-11 | 142 |
| `calendar_3` | 2025-09-25 | 2026-08-27 | -115 |
| `calendar_4` | 2025-09-01 | 2026-08-30 | -112 |
| `claude_code_agent_gh_token` | 2026-11-13 | 2027-10-15 | 299 |
| `claude_code_triage_claude_oauth_token` | 2026-04-10 | 2027-03-23 | 93 |
| `claude_ha_token` | 2025-10-03 | 2026-09-09 | -102 |
| `cloudflare_analytics_token` | 2026-04-03 | 2027-03-18 | 88 |
| `code_server_password` | 2026-08-30 | 2027-08-29 | 252 |
| `crowdsec_k8s_agent_password` | 2026-05-23 | 2027-05-14 | 145 |
| `crowdsec_k8s_bouncer_api_key` | 2025-12-14 | 2026-11-19 | -31 |
| `flux_github_app_id` | 2026-10-28 | 2027-10-24 | 308 |
| `flux_github_app_installation_id` | 2026-04-06 | 2027-03-08 | 78 |
| `flux_github_app_private_key` | 2026-05-21 | 2027-05-18 | 149 |
| `freshrss_password` | 2026-06-01 | 2027-05-03 | 134 |
| `games_panel_token` | 2026-11-14 | 2027-11-01 | 316 |
| `google_assistant_project_id` | 2026-06-25 | 2027-05-31 | 162 |
| `google_assistant_service_account` | 2025-12-31 | 2026-12-08 | -12 |
| `grafana_admin_password` | 2026-02-02 | 2027-01-31 | 42 |
| `grafana_oidc_client_secret` | 2026-08-18 | 2027-08-07 | 230 |
| `grafana_oidc_client_secret_hash` | 2026-06-08 | 2027-05-22 | 153 |
| `headlamp_oidc_client_secret` | 2026-05-17 | 2027-05-08 | 139 |
| `headlamp_oidc_client_secret_hash` | 2026-05-29 | 2027-05-02 | 133 |
| `healthchecks_api_read_only_key` | 2025-11-12 | 2026-11-10 | -40 |
| `healthchecks_ping_key` | 2026-08-31 | 2027-08-20 | 243 |
| `homelab_mcp_token` | 2025-09-01 | 2026-08-10 | -132 |
| `homepage_ha_token` | 2025-09-14 | 2026-08-28 | -114 |
| `jellyfin_api_key` | 2026-09-10 | 2027-08-15 | 238 |
| `k3s_dryrun_token` | 2026-12-04 | 2027-11-05 | 320 |
| `k3s_readonly_token` | 2026-01-20 | 2027-01-14 | 25 |
| `karakeep_homepage_api_key` | 2026-03-03 | 2027-02-03 | 45 |
| `karakeep_meili_master_key` | 2026-02-17 | 2027-01-25 | 36 |
| `karakeep_nextauth_secret` | 2026-03-24 | 2027-03-09 | 79 |
| `karakeep_python_api_key` | 2025-09-17 | 2026-08-21 | -121 |
| `lidarr_api_key` | 2026-07-07 | 2027-07-07 | 199 |
| `lidarr_ui_password` | 2026-03-06 | 2027-02-06 | 48 |
| `livesync_db_password` | 2025-11-16 | 2026-11-02 | -48 |
| `livesync_sync_token` | 2025-09-04 | 2026-08-10 | -132 |
| `longhorn_b2_application_key` | 2026-11-22 | 2027-11-06 | 321 |
| `longhorn_b2_endpoint` | 2026-05-29 | 2027-05-04 | 135 |
| `longhorn_b2_key_id` | 2026-11-22 | 2027-10-28 | 312 |
| `monitor_bridge_ha_token` | 2025-11-06 | 2026-10-19 | -62 |
| `mqtt_agent_password` | 2026-10-30 | 2027-10-24 | 308 |
| `mqtt_agent_password_hash` | 2026-09-15 | 2027-09-06 | 260 |
| `mqtt_password` | 2026-06-08 | 2027-05-20 | 151 |
| `mqtt_password_hash` | 2026-04-23 | 2027-03-29 | 99 |
| `n8n_api_key` | 2025-10-10 | 2026-09-18 | -93 |
| `n8n_runner_auth_token` | 2025-11-09 | 2026-11-03 | -47 |
| `nut_ha_password` | 2026-03-23 | 2027-03-03 | 73 |
| `nut_monitor_password` | 2026-03-13 | 2027-03-10 | 80 |
| `peanut_password` | 2026-10-16 | 2027-10-03 | 287 |
| `pi_peer_backup_ssh_key` | 2026-03-31 | 2027-03-29 | 99 |
| `pihole_password` | 2026-07-23 | 2027-07-03 | 195 |
| `prometheus_ha_token` | 2025-11-06 | 2026-10-26 | -55 |
| `prowlarr_api_key` | 2026-10-30 | 2027-10-10 | 294 |
| `qbittorrent_api_key` | 2026-09-26 | 2027-09-09 | 263 |
| `qbittorrent_password` | 2025-09-20 | 2026-08-28 | -114 |
| `qui_oidc_client_secret` | 2026-06-19 | 2027-05-31 | 162 |
| `qui_oidc_client_secret_hash` | 2026-10-08 | 2027-10-07 | 291 |
| `r2_access_key_id` | 2026-04-28 | 2027-04-18 | 119 |
| `r2_secret_access_key` | 2026-04-11 | 2027-04-10 | 111 |
| `radarr_api_key` | 2026-11-13 | 2027-10-20 | 304 |
| `renovate_agent_claude_oauth_token` | 2026-06-01 | 2027-05-21 | 152 |
| `renovate_agent_gh_read_token` | 2026-04-03 | 2027-04-02 | 103 |
| `renovate_agent_gh_token` | 2026-11-05 | 2027-10-28 | 312 |
| `scrutiny_influxdb_admin_password` | 2026-07-23 | 2027-06-29 | 191 |
| `scrutiny_influxdb_token` | 2026-03-10 | 2027-02-09 | 51 |
| `slskd_wireguard_private_key` | 2026-04-12 | 2027-03-22 | 92 |
| `smtp_notify_app_password` | 2026-04-29 | 2027-04-24 | 125 |
| `sonarr_api_key` | 2026-11-13 | 2027-11-12 | 327 |
| `soulseek_password` | 2026-04-20 | 2027-03-22 | 92 |
| `speedtest_admin_email` | 2026-04-22 | 2027-04-17 | 118 |
| `speedtest_admin_password` | 2026-03-30 | 2027-03-25 | 95 |
| `speedtest_api_token` | 2026-08-30 | 2027-08-24 | 247 |
| `speedtest_app_key` | 2025-08-25 | 2026-07-29 | -144 |
| `sports_db_postgres_password` | 2026-07-08 | 2027-07-04 | 196 |
| `sports_db_reader_password` | 2026-10-15 | 2027-09-17 | 271 |
| `sports_db_writer_password` | 2026-03-05 | 2027-02-06 | 48 |
| `uptimerobot_api_key` | 2026-03-30 | 2027-03-27 | 97 |
| `valheim_server_pass` | 2026-08-30 | 2027-08-01 | 224 |
| `zot_writer_password` | 2026-09-18 | 2027-09-12 | 266 |

## external

lives in a third-party system; rotate there first.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `cloudflare_dns_token` | 2026-08-30 | 2027-08-29 | 252 |
| `crowdsec_discord_webhook_url` | 2026-03-17 | 2027-03-14 | 84 |
| `crowdsec_mapquest_api_key` | 2026-04-05 | 2027-03-28 | 98 |
| `discord_alert_webhook` | 2026-10-04 | 2027-09-29 | 283 |
| `healthchecks_discord_webhook_url` | 2026-04-17 | 2027-04-05 | 106 |
| `homelab_builder_github_token` | 2026-05-31 | 2027-05-21 | 152 |
| `karakeep_gemini_api_key` | 2026-04-17 | 2027-03-21 | 91 |
| `monitor_bridge_deploy_pipeline_github_token` | 2026-10-11 | 2027-09-22 | 276 |
| `monitor_discord_webhook_url` | 2026-09-19 | 2027-08-27 | 250 |
| `mullvad_account` | 2025-11-16 | 2026-10-18 | -63 |
| `riot_api_key` | 2026-12-09 | 2027-11-22 | 337 |
| `vaultwarden_push_installation_id` | 2026-12-03 | 2027-11-16 | 331 |
| `vaultwarden_push_installation_key` | 2026-12-03 | 2027-11-27 | 342 |
| `weather_api_key` | 2026-08-30 | 2027-08-04 | 227 |
| `wifi_password` | 2026-07-20 | 2027-06-24 | 186 |
| `wireguard_interface_private_key` | 2026-02-09 | 2027-02-06 | 48 |

## external-90d

lives in a third-party system and expires after 90 days; rotate there first.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `promote_token` | 2026-10-12 | 2027-01-04 | 15 |

## ignore

not rotated, and deliberately so.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `authelia_user` | None | never (no interval for this tier) | n/a |
| `email` | 2026-01-12 | never (no interval for this tier) | n/a |
| `freshrss_username` | None | never (no interval for this tier) | n/a |
| `lidarr_ui_username` | None | never (no interval for this tier) | n/a |
| `mqtt_agent_username` | None | never (no interval for this tier) | n/a |
| `mqtt_username` | None | never (no interval for this tier) | n/a |
| `peanut_username` | None | never (no interval for this tier) | n/a |
| `qbittorrent_username` | None | never (no interval for this tier) | n/a |
| `r2_account_id` | None | never (no interval for this tier) | n/a |
| `r2_bucket` | None | never (no interval for this tier) | n/a |
| `soulseek_username` | None | never (no interval for this tier) | n/a |
| `wifi_ssid` | None | never (no interval for this tier) | n/a |

## Rotating one

`uv run python scripts/secrets_mgmt/secret_rotation.py audit` reports what is due. Adding a secret means `sops secrets/secrets.yml`, then `secret_rotation.py sync`, then a commit — the `/add-secret` skill walks it. The `pinned` procedures are in [secret rotation](../deploy/secret-rotation.md) and are the ones to read before touching anything in that tier.
