# home-assistant — Home automation platform

LinuxServer.io Home Assistant, built on the base `k8s/roles/home-assistant/templates/Dockerfile.j2` pins.
See repo-root `CLAUDE.md` for shared conventions, and
[`k8s/roles/home-assistant/SETUP.md`](SETUP.md) for a human-readable setup / operation / tuning guide to the bedroom suite
(this file is the editing-gotchas reference).

## At a glance
<!-- generated_from: scripts/docs/gen_role_glance.py -- do not edit between this line and the closing marker. Regenerate with `uv run python scripts/docs/gen_role_glance.py` after changing this role's defaults, templates or containers_list entry, or the Longhorn tier lists in k8s/roles/longhorn-reconcile/defaults/main.yml. -->
- **Applied by:** Flux, through `promote`; `land.sh --tags=home-assistant` gates the rollout
- **Images:** `ghcr.io/danielh2018/home-assistant` (built here), `alpine` (`k8s_alpine_image`)
- **Route:** `home-assistant.<domain>` · `home-assistant.local.<domain>`, no Authelia
- **Claim:** `home-assistant-config` (daily -> R2)
<!-- /generated_from -->

## The one convention that breaks edits

- **Automations, scenes, scripts, template sensors and shared Jinja macros are COPIED, not
  templated**.
  `k8s/roles/home-assistant/builder.py:configmaps` reads each with `role_file`, which never
  renders it, because they hold HA `{{ }}` Jinja that the renderer's Jinja would try to render and fail on
  — so no `{% raw %}` is needed, and **HA Jinja lives in these files, never inline in
  `configuration.yaml`**. `k8s/roles/home-assistant/templates/config/secrets.yaml.j2` is the
  only genuinely templated config file, and `validate_ha_config.py` rejects a `{{ }}` marker in
  the three verbatim root files (`scripts/home_assistant/validate_ha_config.py:_NO_JINJA_FILES`,
  `scripts/home_assistant/tests/test_validate_ha_config.py::test_assemble_rejects_ansible_markers`),
  where a role var would reach HA unrendered and render to nothing.
- **A NEW file ships nothing until its list in `defaults/main.yml` names it.** Four lists,
  one per shape: `home_assistant_automation_files` (merged by `!include_dir_merge_list`),
  `home_assistant_script_files` (`!include_dir_merge_named`), `home_assistant_template_files`
  and `home_assistant_root_files`, which also carries the `.py` scripts a `shell_command`
  runs (`scripts/home_assistant/validate_ha_config.py:_SHIPPED_DIR_LISTS`). The validator
  checks the directory and the list agree
  (`scripts/home_assistant/tests/test_validate_ha_config.py::test_automation_file_list_flags_unlisted_file`).
- **Git is the source of truth; HA UI edits are overwritten on deploy.** A config edit changes
  the rendered ConfigMap, so the renderer's restart annotation
  (`scripts/renderer/renderer_lib/restart.py:RESTART_ANNOTATION`) rolls the Deployment
  (~120s).

## Never hand-edit the derived state model; `probe.py ha verify-automations` is the post-deploy gate

- **The `home-assistant-engineer` agent and two skills** carry the authoring workflow
  (`.claude/agents/home-assistant-engineer.md`, `.claude/skills/ha-edit-automation/SKILL.md`,
  `.claude/skills/z2m-device-setting/SKILL.md`).
- **`scripts/diagnostics/probe.py ha`** is read-only live HA state; `probe.py ha --help` lists
  its subcommands. `ha verify-automations` is the post-deploy gate
  (`scripts/diagnostics/probe_lib/ha.py:automation_load_errors`). Prefer it over recorder-DB
  reads.
- **The derived state model** (`state/STATE.md`, `state/derived_state.yml`) is generated and
  freshness-gated by the `validate-ha-config` hook
  (`scripts/home_assistant/tests/test_ha_state_checks.py::test_freshness_errors_flag_stale_committed_file`)
  — never hand-edit it. The one hand-maintained file is
  `k8s/roles/home-assistant/state/expected_override_writers.yml`, the write tripwire for
  `bedroom_manual_off`, `bedroom_fan_manual` and `bedroom_sleep_mode`
  (`scripts/home_assistant/tests/test_ha_state_checks.py::test_override_writer_errors_flags_undeclared_writer`).

## Traps: a disappeared entity passes validation, and nobody proposes a reset on `homeassistant` start again

- **The entity-reference check is blind to a DISAPPEARANCE.** It resolves against a snapshot
  (`state/external_entities.yml`) that only `ha_state_model.py refresh` rewrites, so a name
  that stopped existing reads like one that resolves. Three features sat inert behind clean
  validation for weeks. Run `probe.py ha verify-entities` as a post-deploy gate,
  and fix the config before refreshing the snapshot. The gate also fails on an entity Home
  Assistant still lists as `unavailable` but only restored
  (`scripts/diagnostics/probe_lib/ha.py:provided_entity_ids`).
- **A PR that removes or renames an automation, script or helper drops the old id's line from
  `state/external_entities.yml`**, where it has one.
- **`| float(0)` and `unknown` in an exclusion list hide a dead entity**, converting a crash
  into a permanent wrong answer. Treat both idioms as suspects when reviewing HA Jinja.
- **HA lists Repairs only over the WebSocket API**, so a probe or a clear needs a WebSocket
  client. `k8s/roles/home-assistant/docs/testing-and-tooling.md` has how to clear one.
- **After an unclean shutdown, a deploy's restart can restore stale `bedroom_sleep_mode` and
  `bedroom_manual_off`.** The operator chose not to add a reset on `homeassistant` start,
  because the Tap Dial's exit-sleep action and the morning reset clear them. Do not propose it
  again without new evidence. `bedroom_fan_startup_reconcile` rebuilds `bedroom_fan_manual`.

## Edit config in `files/`; merge the PR and `promote` applies it, so nothing applies it by hand

- Only `templates/config/secrets.yaml.j2` is rendered. The Google service account JSON has
  its own Secret, which `builder.py:google_sa_secret` writes.
- After the apply, run the gates of `/ha-edit-automation` (`probe.py ha verify-automations`).
  `k8s/roles/home-assistant/docs/platform.md` has the deploy path and the Secret wiring.

## New math goes in a tested macro, never inline in an automation

- **New math goes in a macro with a test, never inline in an automation.** A macro ships only
  once `home_assistant_template_files` names it, and the validator fails the prek hook until
  it does.
- **The test harness mirrors HA's `round`, which is banker's rounding.** The fan curve lands
  on `.5` midpoints by design, so stock Jinja rounding would silently disagree.

## Where things are documented

This file holds the at-a-glance facts, the copy-not-template convention (the trap that
breaks most edits), and the rules for testing and tooling. Everything else is split by topic,
because a role doc is loaded on every task in this directory whether it is needed or not.

| Looking for | Read |
|---|---|
| Auth, Marketplace, the read-only root and built image, `configuration.yaml` templating, entity naming, the PVC, pod networking, how the role deploys | [`k8s/roles/home-assistant/docs/platform.md`](docs/platform.md) |
| Presence, adaptive lighting, the light/fan mediator, the Tap Dial, the lux gate, manual override, bedtime + wake | [`k8s/roles/home-assistant/docs/lighting-and-presence.md`](docs/lighting-and-presence.md) |
| Threshold alerts, `bedroom_notify` routing, away-hold, UPS/CO2/sensor-offline alerts | [`k8s/roles/home-assistant/docs/alerts-and-notifications.md`](docs/alerts-and-notifications.md) |
| Fan control, the YAML dashboard, outdoor AQI + window advisor | [`k8s/roles/home-assistant/docs/climate-and-air.md`](docs/climate-and-air.md) |
| Playing made-up days, with restarts and lost replies, through the real automations | [`k8s/roles/home-assistant/docs/bedroom-simulator.md`](docs/bedroom-simulator.md) |
| The tested macros, the scenario harness, `probe.py ha`, the state model, the entity-snapshot trap | [`k8s/roles/home-assistant/docs/testing-and-tooling.md`](docs/testing-and-tooling.md) |
