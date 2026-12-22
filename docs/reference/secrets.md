---
generated_from: scripts/docs/reference/secrets.py
generated_at: 2026-12-22 18:17 UTC
generated_sha: 3407f796d
---

!!! warning "Generated file — do not edit"
    This page is rendered from this repository by `scripts/docs/reference/secrets.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Secrets

137 secret(s) in the rotation registry (`secrets/secret_rotation.yml`).

!!! note "Names and dates only"
    This page is generated from the plaintext rotation registry. No secret VALUE is read here, and the generator never opens the encrypted store or invokes the decryption tool — a test enforces that.


## pinned

DANGER — rotating it breaks decryption or locks out access. Follow the procedure in the runbook, never the generic rotate path.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `authelia_storage` | 2025-06-27 | 2027-05-05 | 134 |
| `livesync_e2ee_passphrase` | 2026-04-26 | 2028-04-18 | 483 |
| `zigbee_network_key` | 2026-05-26 | 2028-05-19 | 514 |

## assisted

needs a human to mint the new value in the app, then `sops set` it.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `airflow_api_jwt_secret` | 2026-09-20 | 2027-08-27 | 248 |
| `airflow_github_token` | 2026-03-07 | 2027-02-15 | 55 |
| `airflow_ha_token` | 2026-08-20 | 2027-07-27 | 217 |
| `airflow_postgres_password` | 2026-09-17 | 2027-09-07 | 259 |
| `airflow_warehouse_reader_password` | 2026-06-13 | 2027-05-24 | 153 |
| `airflow_warehouse_writer_password` | 2026-05-09 | 2027-04-21 | 120 |
| `alloy_pi_http_password` | 2026-04-25 | 2027-04-17 | 116 |
| `anthropic_api_key` | 2026-11-15 | 2027-10-20 | 302 |
| `arr_discord_webhook_url` | 2026-09-07 | 2027-08-30 | 251 |
| `authelia_agent_password` | 2026-08-27 | 2027-08-18 | 239 |
| `authelia_agent_password_argon2` | 2026-07-16 | 2027-06-18 | 178 |
| `authelia_claude_password` | 2026-01-05 | 2026-12-19 | -3 |
| `authelia_claude_password_argon2` | 2025-12-25 | 2026-12-20 | -2 |
| `authelia_claude_totp_secret` | 2026-02-03 | 2027-01-26 | 35 |
| `authelia_client_password_hash` | 2025-10-08 | 2026-09-15 | -98 |
| `authelia_jwt` | 2026-01-02 | 2026-12-06 | -16 |
| `authelia_oidc_hmac_secret` | 2026-02-04 | 2027-01-31 | 40 |
| `authelia_oidc_rsa_key_content` | 2026-05-15 | 2027-04-29 | 128 |
| `authelia_password` | 2026-07-23 | 2027-07-05 | 195 |
| `authelia_password_argon2` | 2026-02-12 | 2027-01-18 | 27 |
| `authelia_redis_password` | 2026-06-13 | 2027-06-03 | 163 |
| `authelia_secret` | 2025-12-15 | 2026-12-08 | -14 |
| `bazarr_api_key` | 2026-08-30 | 2027-08-24 | 245 |
| `calendar_1` | 2026-08-30 | 2027-08-22 | 243 |
| `calendar_2` | 2026-05-21 | 2027-05-11 | 140 |
| `calendar_3` | 2025-09-25 | 2026-08-27 | -117 |
| `calendar_4` | 2025-09-01 | 2026-08-30 | -114 |
| `claude_code_agent_gh_token` | 2026-11-13 | 2027-10-15 | 297 |
| `claude_code_triage_claude_oauth_token` | 2026-04-10 | 2027-03-23 | 91 |
| `claude_ha_token` | 2025-10-03 | 2026-09-09 | -104 |
| `cloudflare_analytics_token` | 2026-04-03 | 2027-03-18 | 86 |
| `code_server_password` | 2026-08-30 | 2027-08-29 | 250 |
| `crowdsec_k8s_agent_password` | 2026-05-23 | 2027-05-14 | 143 |
| `crowdsec_k8s_bouncer_api_key` | 2025-12-14 | 2026-11-19 | -33 |
| `deploy_ui_proxy_key` | 2026-06-10 | 2027-05-20 | 149 |
| `flux_github_app_id` | 2026-10-28 | 2027-10-24 | 306 |
| `flux_github_app_installation_id` | 2026-04-06 | 2027-03-08 | 76 |
| `flux_github_app_private_key` | 2026-05-21 | 2027-05-18 | 147 |
| `freshrss_password` | 2026-06-01 | 2027-05-03 | 132 |
| `games_panel_token` | 2026-11-14 | 2027-11-01 | 314 |
| `google_assistant_project_id` | 2026-06-25 | 2027-05-31 | 160 |
| `google_assistant_service_account` | 2025-12-31 | 2026-12-08 | -14 |
| `grafana_admin_password` | 2026-02-02 | 2027-01-31 | 40 |
| `grafana_oidc_client_secret` | 2026-08-18 | 2027-08-07 | 228 |
| `grafana_oidc_client_secret_hash` | 2026-06-08 | 2027-05-22 | 151 |
| `headlamp_oidc_client_secret` | 2026-05-17 | 2027-05-08 | 137 |
| `headlamp_oidc_client_secret_hash` | 2026-05-29 | 2027-05-02 | 131 |
| `healthchecks_api_read_only_key` | 2025-11-12 | 2026-11-10 | -42 |
| `healthchecks_ping_key` | 2026-08-31 | 2027-08-20 | 241 |
| `homelab_mcp_token` | 2025-09-01 | 2026-08-10 | -134 |
| `homepage_ha_token` | 2025-09-14 | 2026-08-28 | -116 |
| `jellyfin_api_key` | 2026-09-10 | 2027-08-15 | 236 |
| `k3s_dryrun_token` | 2026-12-04 | 2027-11-05 | 318 |
| `k3s_readonly_token` | 2026-01-20 | 2027-01-14 | 23 |
| `karakeep_homepage_api_key` | 2026-03-03 | 2027-02-03 | 43 |
| `karakeep_meili_master_key` | 2026-02-17 | 2027-01-25 | 34 |
| `karakeep_nextauth_secret` | 2026-03-24 | 2027-03-09 | 77 |
| `karakeep_python_api_key` | 2025-09-17 | 2026-08-21 | -123 |
| `lidarr_api_key` | 2026-07-07 | 2027-07-07 | 197 |
| `lidarr_ui_password` | 2026-03-06 | 2027-02-06 | 46 |
| `livesync_db_password` | 2025-11-16 | 2026-11-02 | -50 |
| `livesync_sync_token` | 2025-09-04 | 2026-08-10 | -134 |
| `longhorn_b2_application_key` | 2026-11-22 | 2027-11-06 | 319 |
| `longhorn_b2_endpoint` | 2026-05-29 | 2027-05-04 | 133 |
| `longhorn_b2_key_id` | 2026-11-22 | 2027-10-28 | 310 |
| `monitor_bridge_ha_token` | 2025-11-06 | 2026-10-19 | -64 |
| `mqtt_agent_password` | 2026-10-30 | 2027-10-24 | 306 |
| `mqtt_agent_password_hash` | 2026-09-15 | 2027-09-06 | 258 |
| `mqtt_password` | 2026-06-08 | 2027-05-20 | 149 |
| `mqtt_password_hash` | 2026-04-23 | 2027-03-29 | 97 |
| `n8n_api_key` | 2025-10-10 | 2026-09-18 | -95 |
| `n8n_runner_auth_token` | 2025-11-09 | 2026-11-03 | -49 |
| `nut_ha_password` | 2026-03-23 | 2027-03-03 | 71 |
| `nut_monitor_password` | 2026-03-13 | 2027-03-10 | 78 |
| `peanut_password` | 2026-10-16 | 2027-10-03 | 285 |
| `pi_peer_backup_ssh_key` | 2026-03-31 | 2027-03-29 | 97 |
| `pihole_password` | 2026-07-23 | 2027-07-03 | 193 |
| `prometheus_ha_token` | 2025-11-06 | 2026-10-26 | -57 |
| `prowlarr_api_key` | 2026-10-30 | 2027-10-10 | 292 |
| `qbittorrent_api_key` | 2026-09-26 | 2027-09-09 | 261 |
| `qbittorrent_password` | 2025-09-20 | 2026-08-28 | -116 |
| `qui_oidc_client_secret` | 2026-06-19 | 2027-05-31 | 160 |
| `qui_oidc_client_secret_hash` | 2026-10-08 | 2027-10-07 | 289 |
| `r2_access_key_id` | 2026-04-28 | 2027-04-18 | 117 |
| `r2_secret_access_key` | 2026-04-11 | 2027-04-10 | 109 |
| `radarr_api_key` | 2026-11-13 | 2027-10-20 | 302 |
| `renovate_agent_claude_oauth_token` | 2026-06-01 | 2027-05-21 | 150 |
| `renovate_agent_gh_read_token` | 2026-04-03 | 2027-04-02 | 101 |
| `renovate_agent_gh_token` | 2026-11-05 | 2027-10-28 | 310 |
| `scrutiny_influxdb_admin_password` | 2026-07-23 | 2027-06-29 | 189 |
| `scrutiny_influxdb_token` | 2026-03-10 | 2027-02-09 | 49 |
| `slskd_wireguard_private_key` | 2026-04-12 | 2027-03-22 | 90 |
| `smtp_notify_app_password` | 2026-04-29 | 2027-04-24 | 123 |
| `sonarr_api_key` | 2026-11-13 | 2027-11-12 | 325 |
| `soulseek_password` | 2026-04-20 | 2027-03-22 | 90 |
| `speedtest_admin_email` | 2026-04-22 | 2027-04-17 | 116 |
| `speedtest_admin_password` | 2026-03-30 | 2027-03-25 | 93 |
| `speedtest_api_token` | 2026-08-30 | 2027-08-24 | 245 |
| `speedtest_app_key` | 2025-08-25 | 2026-07-29 | -146 |
| `sports_db_postgres_password` | 2026-07-08 | 2027-07-04 | 194 |
| `sports_db_reader_password` | 2026-10-15 | 2027-09-17 | 269 |
| `sports_db_writer_password` | 2026-03-05 | 2027-02-06 | 46 |
| `uptimerobot_api_key` | 2026-03-30 | 2027-03-27 | 95 |
| `valheim_server_pass` | 2026-08-30 | 2027-08-01 | 222 |
| `zot_writer_password` | 2026-09-18 | 2027-09-12 | 264 |

## external

lives in a third-party system; rotate there first.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `cloudflare_dns_token` | 2026-08-30 | 2027-08-29 | 250 |
| `crowdsec_discord_webhook_url` | 2026-03-17 | 2027-03-14 | 82 |
| `crowdsec_mapquest_api_key` | 2026-04-05 | 2027-03-28 | 96 |
| `discord_alert_webhook` | 2026-10-04 | 2027-09-29 | 281 |
| `healthchecks_discord_webhook_url` | 2026-04-17 | 2027-04-05 | 104 |
| `homelab_builder_github_token` | 2026-05-31 | 2027-05-21 | 150 |
| `karakeep_anthropic_api_key` | 2026-12-22 | 2027-12-19 | 362 |
| `monitor_bridge_deploy_pipeline_github_token` | 2026-10-11 | 2027-09-22 | 274 |
| `monitor_discord_webhook_url` | 2026-09-19 | 2027-08-27 | 248 |
| `mullvad_account` | 2025-11-16 | 2026-10-18 | -65 |
| `riot_api_key` | 2026-12-09 | 2027-11-22 | 335 |
| `vaultwarden_push_installation_id` | 2026-12-03 | 2027-11-16 | 329 |
| `vaultwarden_push_installation_key` | 2026-12-03 | 2027-11-27 | 340 |
| `weather_api_key` | 2026-08-30 | 2027-08-04 | 225 |
| `wifi_password` | 2026-07-20 | 2027-06-24 | 184 |
| `wireguard_interface_private_key` | 2026-02-09 | 2027-02-06 | 46 |

## external-90d

lives in a third-party system and expires after 90 days; rotate there first.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `promote_token` | 2026-10-12 | 2027-01-04 | 13 |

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
