---
generated_from: scripts/docs/reference/secrets.py
generated_at: 2026-12-28 13:13 UTC
generated_sha: d147b00a2
---

??? note "Generated page: how to change it"
    This page is rendered from this repository by `scripts/docs/reference/secrets.py`. Hand edits are
    overwritten by the next run, and a prek hook rejects them at commit time.
    To change what appears here, change the generator or the source it reads.


# Secrets

124 secret(s) in the rotation registry (`secrets/secret_rotation.yml`).

!!! note "Names and dates only"
    This page is generated from the plaintext rotation registry. No secret VALUE is read here, and the generator never opens the encrypted store or invokes the decryption tool — a test enforces that.


## pinned

DANGER — rotating it breaks decryption or locks out access. Follow the procedure in the runbook, never the generic rotate path.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `authelia_storage` | 2026-08-30 | 2028-07-07 | 557 |
| `livesync_e2ee_passphrase` | 2026-11-27 | 2028-11-19 | 692 |
| `pi_wireguard_peers` | 2026-12-23 | 2028-11-21 | 694 |
| `pi_wireguard_private_key` | 2026-12-23 | 2028-11-30 | 703 |
| `zigbee_network_key` | 2026-06-16 | 2028-06-09 | 529 |

## assisted

needs a human to mint the new value in the app, then `secret.py set` it.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `airflow_github_token` | 2026-11-20 | 2027-10-31 | 307 |
| `airflow_ha_token` | 2026-11-19 | 2027-10-26 | 302 |
| `authelia_agent_password` | 2026-10-09 | 2027-09-30 | 276 |
| `authelia_claude_password` | 2026-09-06 | 2027-08-20 | 235 |
| `authelia_claude_totp_secret` | 2026-09-06 | 2027-08-29 | 244 |
| `authelia_jwt` | 2026-08-30 | 2027-08-03 | 218 |
| `authelia_oidc_hmac_secret` | 2026-06-11 | 2027-06-07 | 161 |
| `authelia_oidc_rsa_key_content` | 2026-06-11 | 2027-05-26 | 149 |
| `authelia_password` | 2026-08-30 | 2027-08-12 | 227 |
| `authelia_secret` | 2026-08-30 | 2027-08-23 | 238 |
| `calendar_1` | 2026-08-30 | 2027-08-22 | 237 |
| `calendar_2` | 2026-05-25 | 2027-05-15 | 138 |
| `calendar_3` | 2026-03-13 | 2027-02-12 | 46 |
| `calendar_4` | 2026-05-25 | 2027-05-23 | 146 |
| `claude_code_agent_gh_token` | 2026-11-13 | 2027-10-15 | 291 |
| `claude_code_triage_claude_oauth_token` | 2026-10-17 | 2027-09-29 | 275 |
| `claude_ha_token` | 2026-06-20 | 2027-05-27 | 150 |
| `cloudflare_analytics_token` | 2026-08-15 | 2027-07-30 | 214 |
| `flux_github_app_private_key` | 2026-11-12 | 2027-11-09 | 316 |
| `grafana_oidc_client_secret` | 2026-09-06 | 2027-08-26 | 241 |
| `headlamp_oidc_client_secret` | 2026-09-10 | 2027-09-01 | 247 |
| `healthchecks_api_read_only_key` | 2026-09-09 | 2027-09-07 | 253 |
| `healthchecks_ping_key` | 2026-08-31 | 2027-08-20 | 235 |
| `homelab_mcp_token` | 2026-07-18 | 2027-06-26 | 180 |
| `homepage_ha_token` | 2026-06-20 | 2027-06-03 | 157 |
| `jellyfin_api_key` | 2026-09-10 | 2027-08-15 | 230 |
| `karakeep_homepage_api_key` | 2026-05-27 | 2027-04-29 | 122 |
| `karakeep_nextauth_secret` | 2026-03-28 | 2027-03-13 | 75 |
| `karakeep_python_api_key` | 2026-05-22 | 2027-04-25 | 118 |
| `livesync_db_password` | 2026-03-02 | 2027-02-16 | 50 |
| `livesync_sync_token` | 2026-08-30 | 2027-08-05 | 220 |
| `longhorn_b2_application_key` | 2026-11-22 | 2027-11-06 | 313 |
| `monitor_bridge_ha_token` | 2026-06-19 | 2027-06-01 | 155 |
| `prometheus_ha_token` | 2026-06-22 | 2027-06-11 | 165 |
| `qui_oidc_client_secret` | 2026-12-06 | 2027-11-17 | 324 |
| `r2_secret_access_key` | 2026-08-15 | 2027-08-14 | 229 |
| `renovate_agent_claude_oauth_token` | 2026-10-05 | 2027-09-24 | 270 |
| `renovate_agent_gh_read_token` | 2026-11-13 | 2027-11-12 | 319 |
| `renovate_agent_gh_token` | 2026-11-05 | 2027-10-28 | 304 |
| `slskd_wireguard_private_key` | 2026-11-13 | 2027-10-23 | 299 |
| `smtp_notify_app_password` | 2026-07-12 | 2027-07-07 | 191 |
| `soulseek_password` | 2026-11-13 | 2027-10-15 | 291 |
| `uptimerobot_api_key` | 2026-11-20 | 2027-11-17 | 324 |
| `valheim_server_pass` | 2026-08-30 | 2027-08-01 | 216 |

## external

lives in a third-party system; rotate there first.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `cloudflare_dns_token` | 2026-08-30 | 2027-08-29 | 244 |
| `discord_alert_webhook` | 2026-10-04 | 2027-09-29 | 275 |
| `homelab_builder_github_token` | 2026-10-14 | 2027-10-04 | 280 |
| `karakeep_anthropic_api_key` | 2026-12-22 | 2027-12-19 | 356 |
| `monitor_bridge_deploy_pipeline_github_token` | 2026-10-15 | 2027-09-26 | 272 |
| `monitor_discord_webhook_url` | 2026-09-19 | 2027-08-27 | 242 |
| `mullvad_account` | 2026-03-11 | 2027-02-10 | 44 |
| `riot_api_key` | 2026-12-23 | 2027-12-06 | 343 |
| `weather_api_key` | 2026-08-30 | 2027-08-04 | 219 |
| `wireguard_interface_private_key` | 2026-02-09 | 2027-02-06 | 40 |

## external-90d

lives in a third-party system and expires after 90 days; rotate there first.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `promote_token` | 2026-12-23 | 2027-03-17 | 79 |

## internal

no reminder: no provider issued it, and nothing accepts it from the internet without Authelia. Rotate it when it leaks.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `airflow_api_jwt_secret` | 2026-11-19 | never (no interval for this tier) | n/a |
| `airflow_postgres_password` | 2026-11-19 | never (no interval for this tier) | n/a |
| `airflow_warehouse_reader_password` | 2026-11-19 | never (no interval for this tier) | n/a |
| `airflow_warehouse_writer_password` | 2026-11-19 | never (no interval for this tier) | n/a |
| `authelia_redis_password` | 2026-09-10 | never (no interval for this tier) | n/a |
| `code_server_password` | 2026-08-30 | never (no interval for this tier) | n/a |
| `crowdsec_k8s_agent_password` | 2026-08-09 | never (no interval for this tier) | n/a |
| `crowdsec_k8s_bouncer_api_key` | 2026-08-09 | never (no interval for this tier) | n/a |
| `deploy_ui_proxy_key` | 2026-12-21 | never (no interval for this tier) | n/a |
| `freshrss_password` | 2026-06-01 | never (no interval for this tier) | n/a |
| `games_panel_token` | 2026-11-14 | never (no interval for this tier) | n/a |
| `grafana_admin_password` | 2026-06-01 | never (no interval for this tier) | n/a |
| `k3s_dryrun_token` | 2026-12-04 | never (no interval for this tier) | n/a |
| `k3s_readonly_token` | 2026-10-24 | never (no interval for this tier) | n/a |
| `karakeep_meili_master_key` | 2026-03-28 | never (no interval for this tier) | n/a |
| `lidarr_api_key` | 2026-11-13 | never (no interval for this tier) | n/a |
| `mqtt_agent_password` | 2026-12-18 | never (no interval for this tier) | n/a |
| `mqtt_agent_password_hash` | 2026-12-18 | never (no interval for this tier) | n/a |
| `mqtt_password` | 2026-06-16 | never (no interval for this tier) | n/a |
| `mqtt_password_hash` | 2026-10-14 | never (no interval for this tier) | n/a |
| `n8n_api_key` | 2026-06-08 | never (no interval for this tier) | n/a |
| `n8n_feed_paths` | 2026-12-23 | never (no interval for this tier) | n/a |
| `n8n_runner_auth_token` | 2026-02-19 | never (no interval for this tier) | n/a |
| `nut_ha_password` | 2026-06-15 | never (no interval for this tier) | n/a |
| `nut_monitor_password` | 2026-05-28 | never (no interval for this tier) | n/a |
| `peanut_auth_secret` | 2026-12-26 | never (no interval for this tier) | n/a |
| `peanut_password` | 2026-10-16 | never (no interval for this tier) | n/a |
| `pihole_password` | 2026-08-30 | never (no interval for this tier) | n/a |
| `prowlarr_api_key` | 2026-10-30 | never (no interval for this tier) | n/a |
| `qbittorrent_api_key` | 2026-11-26 | never (no interval for this tier) | n/a |
| `qbittorrent_password` | 2026-01-19 | never (no interval for this tier) | n/a |
| `radarr_api_key` | 2026-11-13 | never (no interval for this tier) | n/a |
| `sonarr_api_key` | 2026-11-13 | never (no interval for this tier) | n/a |
| `speedtest_admin_email` | 2026-12-09 | never (no interval for this tier) | n/a |
| `speedtest_admin_password` | 2026-12-09 | never (no interval for this tier) | n/a |
| `speedtest_api_token` | 2026-08-30 | never (no interval for this tier) | n/a |
| `speedtest_app_key` | 2026-01-20 | never (no interval for this tier) | n/a |
| `sports_db_postgres_password` | 2026-12-17 | never (no interval for this tier) | n/a |
| `sports_db_reader_password` | 2026-12-17 | never (no interval for this tier) | n/a |
| `sports_db_writer_password` | 2026-12-17 | never (no interval for this tier) | n/a |
| `wifi_password` | 2026-10-15 | never (no interval for this tier) | n/a |
| `zot_writer_password` | 2026-12-04 | never (no interval for this tier) | n/a |

## ignore

not rotated, and deliberately so.

| Secret | Last rotated | Due | Days left |
|---|---|---|---|
| `authelia_agent_password_argon2` | 2026-10-15 | never (no interval for this tier) | n/a |
| `authelia_claude_password_argon2` | 2026-10-15 | never (no interval for this tier) | n/a |
| `authelia_password_argon2` | 2026-10-15 | never (no interval for this tier) | n/a |
| `authelia_user` | None | never (no interval for this tier) | n/a |
| `email` | 2026-03-03 | never (no interval for this tier) | n/a |
| `flux_github_app_id` | 2026-11-12 | never (no interval for this tier) | n/a |
| `flux_github_app_installation_id` | 2026-11-12 | never (no interval for this tier) | n/a |
| `freshrss_username` | None | never (no interval for this tier) | n/a |
| `grafana_oidc_client_secret_hash` | 2026-09-06 | never (no interval for this tier) | n/a |
| `headlamp_oidc_client_secret_hash` | 2026-09-10 | never (no interval for this tier) | n/a |
| `longhorn_b2_endpoint` | 2026-05-29 | never (no interval for this tier) | n/a |
| `longhorn_b2_key_id` | 2026-11-22 | never (no interval for this tier) | n/a |
| `mqtt_agent_username` | None | never (no interval for this tier) | n/a |
| `mqtt_username` | None | never (no interval for this tier) | n/a |
| `peanut_username` | None | never (no interval for this tier) | n/a |
| `qbittorrent_username` | None | never (no interval for this tier) | n/a |
| `qui_oidc_client_secret_hash` | 2026-12-06 | never (no interval for this tier) | n/a |
| `r2_access_key_id` | 2026-08-15 | never (no interval for this tier) | n/a |
| `r2_account_id` | None | never (no interval for this tier) | n/a |
| `r2_bucket` | None | never (no interval for this tier) | n/a |
| `soulseek_username` | None | never (no interval for this tier) | n/a |
| `wifi_ssid` | None | never (no interval for this tier) | n/a |

## Rotating one

`uv run python scripts/secrets_mgmt/secret_rotation.py audit` reports what is due. Adding a secret means `secret.py set <name>`, then `secret_rotation.py sync`, then a commit — the `/add-secret` skill walks it. The `pinned` procedures are in [secret rotation](../deploy/secret-rotation.md) and are the ones to read before touching anything in that tier.
