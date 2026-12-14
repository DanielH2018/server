---
generated_from: scripts/docs/reference/secrets.py
generated_at: 2026-12-14 06:17 UTC
generated_sha: 9fb00fd14
---

!!! warning "Generated file — do not edit"
    This page is rendered from this repository by `scripts/docs/reference/secrets.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Secrets

130 secret(s) in the rotation registry (`secrets/secret_rotation.yml`).

!!! note "Names and dates only"
    This page is generated from the plaintext rotation registry. No secret VALUE is read here, and the generator never opens the encrypted store or invokes the decryption tool — a test enforces that.


## pinned

DANGER — rotating it breaks decryption or locks out access. Follow the procedure in the runbook, never the generic rotate path.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `authelia_storage` | 2025-06-27 | 2027-05-05 | 142 |
| `livesync_e2ee_passphrase` | 2026-04-26 | 2028-04-18 | 491 |
| `zigbee_network_key` | 2026-05-26 | 2028-05-19 | 522 |

## assisted

needs a human to mint the new value in the app, then `sops set` it.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `airflow_api_jwt_secret` | 2026-09-20 | 2027-08-27 | 256 |
| `airflow_github_token` | 2026-03-07 | 2027-02-15 | 63 |
| `airflow_ha_token` | 2026-08-20 | 2027-07-27 | 225 |
| `airflow_postgres_password` | 2026-09-17 | 2027-09-07 | 267 |
| `airflow_warehouse_reader_password` | 2026-06-13 | 2027-05-24 | 161 |
| `airflow_warehouse_writer_password` | 2026-05-09 | 2027-04-21 | 128 |
| `alloy_pi_http_password` | 2026-04-25 | 2027-04-17 | 124 |
| `anthropic_api_key` | 2026-11-15 | 2027-10-20 | 310 |
| `arr_discord_webhook_url` | 2026-09-07 | 2027-08-30 | 259 |
| `authelia_agent_password` | 2026-08-27 | 2027-08-18 | 247 |
| `authelia_agent_password_argon2` | 2026-07-16 | 2027-06-18 | 186 |
| `authelia_claude_password` | 2026-01-05 | 2026-12-19 | 5 |
| `authelia_claude_password_argon2` | 2025-12-25 | 2026-12-20 | 6 |
| `authelia_claude_totp_secret` | 2026-02-03 | 2027-01-26 | 43 |
| `authelia_client_password_hash` | 2025-10-08 | 2026-09-15 | -90 |
| `authelia_jwt` | 2026-01-02 | 2026-12-06 | -8 |
| `authelia_oidc_hmac_secret` | 2026-02-04 | 2027-01-31 | 48 |
| `authelia_oidc_rsa_key_content` | 2026-05-15 | 2027-04-29 | 136 |
| `authelia_password` | 2026-07-23 | 2027-07-05 | 203 |
| `authelia_password_argon2` | 2026-02-12 | 2027-01-18 | 35 |
| `authelia_redis_password` | 2026-06-13 | 2027-06-03 | 171 |
| `authelia_secret` | 2025-12-15 | 2026-12-08 | -6 |
| `bazarr_api_key` | 2026-08-30 | 2027-08-24 | 253 |
| `calendar_1` | 2026-08-30 | 2027-08-22 | 251 |
| `calendar_2` | 2026-05-21 | 2027-05-11 | 148 |
| `calendar_3` | 2025-09-25 | 2026-08-27 | -109 |
| `calendar_4` | 2025-09-01 | 2026-08-30 | -106 |
| `claude_code_agent_gh_token` | 2026-11-13 | 2027-10-15 | 305 |
| `claude_code_triage_claude_oauth_token` | 2026-04-10 | 2027-03-23 | 99 |
| `claude_ha_token` | 2025-10-03 | 2026-09-09 | -96 |
| `cloudflare_analytics_token` | 2026-04-03 | 2027-03-18 | 94 |
| `code_server_password` | 2026-08-30 | 2027-08-29 | 258 |
| `crowdsec_k8s_agent_password` | 2026-05-23 | 2027-05-14 | 151 |
| `crowdsec_k8s_bouncer_api_key` | 2025-12-14 | 2026-11-19 | -25 |
| `flux_github_app_id` | 2026-10-28 | 2027-10-24 | 314 |
| `flux_github_app_installation_id` | 2026-04-06 | 2027-03-08 | 84 |
| `flux_github_app_private_key` | 2026-05-21 | 2027-05-18 | 155 |
| `freshrss_password` | 2026-06-01 | 2027-05-03 | 140 |
| `games_panel_token` | 2026-11-14 | 2027-11-01 | 322 |
| `google_assistant_project_id` | 2026-06-25 | 2027-05-31 | 168 |
| `google_assistant_service_account` | 2025-12-31 | 2026-12-08 | -6 |
| `grafana_admin_password` | 2026-02-02 | 2027-01-31 | 48 |
| `grafana_oidc_client_secret` | 2026-08-18 | 2027-08-07 | 236 |
| `grafana_oidc_client_secret_hash` | 2026-06-08 | 2027-05-22 | 159 |
| `headlamp_oidc_client_secret` | 2026-05-17 | 2027-05-08 | 145 |
| `headlamp_oidc_client_secret_hash` | 2026-05-29 | 2027-05-02 | 139 |
| `healthchecks_api_read_only_key` | 2025-11-12 | 2026-11-10 | -34 |
| `healthchecks_ping_key` | 2026-08-31 | 2027-08-20 | 249 |
| `homelab_mcp_token` | 2025-09-01 | 2026-08-10 | -126 |
| `homepage_ha_token` | 2025-09-14 | 2026-08-28 | -108 |
| `jellyfin_api_key` | 2026-09-10 | 2027-08-15 | 244 |
| `k3s_dryrun_token` | 2026-12-04 | 2027-11-05 | 326 |
| `k3s_readonly_token` | 2026-01-20 | 2027-01-14 | 31 |
| `karakeep_homepage_api_key` | 2026-03-03 | 2027-02-03 | 51 |
| `karakeep_meili_master_key` | 2026-02-17 | 2027-01-25 | 42 |
| `karakeep_nextauth_secret` | 2026-03-24 | 2027-03-09 | 85 |
| `karakeep_python_api_key` | 2025-09-17 | 2026-08-21 | -115 |
| `lidarr_api_key` | 2026-07-07 | 2027-07-07 | 205 |
| `lidarr_ui_password` | 2026-03-06 | 2027-02-06 | 54 |
| `livesync_db_password` | 2025-11-16 | 2026-11-02 | -42 |
| `livesync_sync_token` | 2025-09-04 | 2026-08-10 | -126 |
| `longhorn_b2_application_key` | 2026-11-22 | 2027-11-06 | 327 |
| `longhorn_b2_endpoint` | 2026-05-29 | 2027-05-04 | 141 |
| `longhorn_b2_key_id` | 2026-11-22 | 2027-10-28 | 318 |
| `monitor_bridge_ha_token` | 2025-11-06 | 2026-10-19 | -56 |
| `mqtt_password` | 2026-06-08 | 2027-05-20 | 157 |
| `mqtt_password_hash` | 2026-04-23 | 2027-03-29 | 105 |
| `n8n_api_key` | 2025-10-10 | 2026-09-18 | -87 |
| `n8n_runner_auth_token` | 2025-11-09 | 2026-11-03 | -41 |
| `nut_ha_password` | 2026-03-23 | 2027-03-03 | 79 |
| `nut_monitor_password` | 2026-03-13 | 2027-03-10 | 86 |
| `peanut_password` | 2026-10-16 | 2027-10-03 | 293 |
| `pi_peer_backup_ssh_key` | 2026-03-31 | 2027-03-29 | 105 |
| `pihole_password` | 2026-07-23 | 2027-07-03 | 201 |
| `prometheus_ha_token` | 2025-11-06 | 2026-10-26 | -49 |
| `prowlarr_api_key` | 2026-10-30 | 2027-10-10 | 300 |
| `qbittorrent_api_key` | 2026-09-26 | 2027-09-09 | 269 |
| `qbittorrent_password` | 2025-09-20 | 2026-08-28 | -108 |
| `qui_oidc_client_secret` | 2026-06-19 | 2027-05-31 | 168 |
| `qui_oidc_client_secret_hash` | 2026-10-08 | 2027-10-07 | 297 |
| `r2_access_key_id` | 2026-04-28 | 2027-04-18 | 125 |
| `r2_secret_access_key` | 2026-04-11 | 2027-04-10 | 117 |
| `radarr_api_key` | 2026-11-13 | 2027-10-20 | 310 |
| `renovate_agent_claude_oauth_token` | 2026-06-01 | 2027-05-21 | 158 |
| `renovate_agent_gh_read_token` | 2026-04-03 | 2027-04-02 | 109 |
| `renovate_agent_gh_token` | 2026-11-05 | 2027-10-28 | 318 |
| `scrutiny_influxdb_admin_password` | 2026-07-23 | 2027-06-29 | 197 |
| `scrutiny_influxdb_token` | 2026-03-10 | 2027-02-09 | 57 |
| `slskd_wireguard_private_key` | 2026-04-12 | 2027-03-22 | 98 |
| `smtp_notify_app_password` | 2026-04-29 | 2027-04-24 | 131 |
| `sonarr_api_key` | 2026-11-13 | 2027-11-12 | 333 |
| `soulseek_password` | 2026-04-20 | 2027-03-22 | 98 |
| `speedtest_admin_email` | 2026-04-22 | 2027-04-17 | 124 |
| `speedtest_admin_password` | 2026-03-30 | 2027-03-25 | 101 |
| `speedtest_api_token` | 2026-08-30 | 2027-08-24 | 253 |
| `speedtest_app_key` | 2025-08-25 | 2026-07-29 | -138 |
| `uptimerobot_api_key` | 2026-03-30 | 2027-03-27 | 103 |
| `valheim_server_pass` | 2026-08-30 | 2027-08-01 | 230 |
| `zot_writer_password` | 2026-09-18 | 2027-09-12 | 272 |

## external

lives in a third-party system; rotate there first.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `cloudflare_dns_token` | 2026-08-30 | 2027-08-29 | 258 |
| `crowdsec_discord_webhook_url` | 2026-03-17 | 2027-03-14 | 90 |
| `crowdsec_mapquest_api_key` | 2026-04-05 | 2027-03-28 | 104 |
| `discord_alert_webhook` | 2026-10-04 | 2027-09-29 | 289 |
| `healthchecks_discord_webhook_url` | 2026-04-17 | 2027-04-05 | 112 |
| `homelab_builder_github_token` | 2026-05-31 | 2027-05-21 | 158 |
| `karakeep_gemini_api_key` | 2026-04-17 | 2027-03-21 | 97 |
| `monitor_bridge_deploy_pipeline_github_token` | 2026-10-11 | 2027-09-22 | 282 |
| `monitor_discord_webhook_url` | 2026-09-19 | 2027-08-27 | 256 |
| `mullvad_account` | 2025-11-16 | 2026-10-18 | -57 |
| `riot_api_key` | 2026-12-09 | 2027-11-22 | 343 |
| `vaultwarden_push_installation_id` | 2026-12-03 | 2027-11-16 | 337 |
| `vaultwarden_push_installation_key` | 2026-12-03 | 2027-11-27 | 348 |
| `weather_api_key` | 2026-08-30 | 2027-08-04 | 233 |
| `wifi_password` | 2026-07-20 | 2027-06-24 | 192 |
| `wireguard_interface_private_key` | 2026-02-09 | 2027-02-06 | 54 |

## external-90d

lives in a third-party system and expires after 90 days; rotate there first.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `promote_token` | 2026-10-12 | 2027-01-04 | 21 |

## ignore

not rotated, and deliberately so.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `authelia_user` | None | never (no interval for this tier) | n/a |
| `email` | 2026-01-12 | never (no interval for this tier) | n/a |
| `freshrss_username` | None | never (no interval for this tier) | n/a |
| `lidarr_ui_username` | None | never (no interval for this tier) | n/a |
| `mqtt_username` | None | never (no interval for this tier) | n/a |
| `peanut_username` | None | never (no interval for this tier) | n/a |
| `qbittorrent_username` | None | never (no interval for this tier) | n/a |
| `r2_account_id` | None | never (no interval for this tier) | n/a |
| `r2_bucket` | None | never (no interval for this tier) | n/a |
| `soulseek_username` | None | never (no interval for this tier) | n/a |
| `wifi_ssid` | None | never (no interval for this tier) | n/a |

## Rotating one

`uv run python scripts/secrets_mgmt/secret_rotation.py audit` reports what is due. Adding a secret means `sops secrets/secrets.yml`, then `secret_rotation.py sync`, then a commit — the `/add-secret` skill walks it. The `pinned` procedures are in [secret rotation](../deploy/secret-rotation.md) and are the ones to read before touching anything in that tier.
