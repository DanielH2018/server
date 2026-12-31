---
name: ha-edit-automation
description: "Use when adding, changing or debugging a Home Assistant automation, scene, script or template sensor in this homelab, or when you need live HA state. Carries the repo's conventions, the validate → deploy → confirm-loaded steps and the live-API commands."
allowed-tools: Read, Edit, Write, Bash, Glob
---

Make a correct, idempotent HA change under `k8s/roles/home-assistant/`. The repo
is the source of truth — **HA UI edits are overwritten on deploy.** Read the role `CLAUDE.md`
(editing gotchas) and `SETUP.md` (how the bedroom suite fits together) before changing
interdependent logic. Run everything from the repo root (your worktree).

HA runs on the k3s cluster. The `k8s/roles/home-assistant/` role copies these files verbatim
into ConfigMaps, so this role is the only place to change config. Merging the PR deploys it.
Verify with a rollout and the pod, not a container — see step 5.

## 1. Pick the right file

All under `k8s/roles/home-assistant/`:

| Change | File (shipped verbatim) |
|---|---|
| Automation | `files/automations/<topic>.yaml` (lighting, wake-and-sleep, fan-and-air, alerts, presence, system); a NEW file also goes in `home_assistant_automation_files` in `defaults/main.yml` |
| Scene | `files/scenes.yaml` |
| Script | `files/scripts/<topic>.yaml` (lighting, wake-and-sleep, fan, alerts); a NEW file also goes in `home_assistant_script_files` in `defaults/main.yml` |
| Template sensor / binary_sensor | `files/templates.yaml` |
| **Tunable math** (curve/threshold/ramp) | `files/custom_templates/*.jinja` macro **+ a test** |
| A `threshold` sensor | `files/thresholds.yaml` |
| A helper (`input_*`, `timer`) | `files/<domain>.yaml` (`input_boolean.yaml`, `input_number.yaml`, …) |
| Recorder, logger, `adaptive_lighting:` and other YAML integrations | `files/configuration.yaml` |
| HTTP settings (trusted proxies, IP ban) and UI-only integrations | not in git: `k8s/roles/home-assistant/docs/platform.md` |
| Dashboard / entity friendly-names | `files/ui-lovelace.yaml` / `files/customize.yaml` |
| A NEW root file behind a fresh `!include` | also goes in `home_assistant_root_files` in `defaults/main.yml` |

**The rule that bites:** HA `{{ }}` Jinja goes in `templates.yaml`, `rest.yaml`, the automations
and the scripts, **never** inline in `configuration.yaml`, `customize.yaml` or `ui-lovelace.yaml`.
Everything ships verbatim (`role_file` in `builder.py:configmaps`, which never renders it),
and `validate_ha_config.py` **rejects any `{{`/`{% %}` in those three files**: a role variable
there would reach HA unrendered. `template: !include templates.yaml` pulls template sensors in.
`templates/config/secrets.yaml.j2` is the only templated config file. `builder.py` writes the
k8s manifests, and the role has no manifest template, so never put HA config in `templates/`.

## 2. If it's math, put it in a tested macro — don't inline

Tunable formulas (fan curve, lux gate, wake ramp, hysteresis, caps) live in
`files/custom_templates/*.jinja` as macros: **plain numbers/bools in → number/bool out**. Entity
and time reads (`states()`, `now()`) stay in the YAML caller and are passed in as arguments.

1. Add/extend the macro in `custom_templates/fan.jinja` / `lighting.jinja` (or a new `*.jinja` —
   a new file also goes in `home_assistant_template_files` in `defaults/main.yml`; the validator fails until it does,
   `scripts/home_assistant/tests/test_validate_ha_config.py::test_automation_file_list_flags_unlisted_file`).
2. Add a test in its subject's group under `tests/` (e.g. `climate/test_fan_macros.py`, `lighting/test_lighting_macros.py`) via the
   `jinja_harness.py` env
   (`k8s/roles/home-assistant/tests/harness/test_macro_coverage.py::test_every_macro_has_a_test`). **HA's `round` is banker's rounding** (`forgiving_round`, half-to-even)
   — the harness mirrors it
   (`k8s/roles/home-assistant/tests/harness/test_ha_round_semantics.py::test_half_rounds_to_even_not_away_from_zero`) and the fan curve hits `.5` midpoints by design, so test the midpoints.
3. Import the macro from the YAML caller; don't duplicate the formula anywhere.

Keep cross-cutting logic single-sourced: callers read the lux gate only through
`binary_sensor.bedroom_auto_light_allowed`; its number is in `auto_light_allowed` and in the
trigger of `bedroom_presence_on`. Alerts route through `script.bedroom_notify`, except
the held-notes digest in `files/automations/alerts.yaml`, which pushes directly on purpose.

## 3. Carry a NEW config file into the ConfigMap

Files that already exist redeploy automatically — the ConfigMap embeds them, so an edit changes
the rendered manifest and the renderer's restart stamp rolls the pod
(`scripts/renderer/renderer_lib/restart.py:RESTART_ANNOTATION`). But a **new** `files/*.yaml` or
`custom_templates/*.jinja` needs its name in its `home_assistant_*_files` list in
`defaults/main.yml`: `builder.py:configmaps` loops over those lists, and the init container
installs whatever each ConfigMap holds. `validate_ha_config.py` fails while a list and its
directory disagree (`scripts/home_assistant/validate_ha_config.py:shipped_dir_list_errors`). Add an
`!include` too if HA must load it. Miss the `!include` and the deploy is green while HA never
loads the file.

## 3b. Regenerate the state model if you changed who writes what

Adding/moving a service call that writes an entity makes `state/STATE.md`
stale, and `validate_ha_config.py` fails on it
(`scripts/home_assistant/tests/test_ha_state_checks.py::test_freshness_errors_flag_stale_committed_file`):

```
uv run python scripts/home_assistant/ha_state_model.py generate
```

Review the diff. If the single-writer invariant (`state/sanctioned_writers.yml`,
`scripts/home_assistant/tests/test_ha_state_checks.py::test_single_writer_errors_flags_unsanctioned_writer`) or the
override-boolean tripwire (`state/expected_override_writers.yml`,
`scripts/home_assistant/tests/test_ha_state_checks.py::test_override_writer_errors_flags_undeclared_writer`) fires, declare the new writer
there deliberately — those two are hand-maintained on purpose; don't widen them on reflex.

If the PR removes or renames an automation, script or helper, also delete the old id's line from
`state/external_entities.yml`, where it has one. Delete it by hand: a refresh reads live HA, so it
drops the id only after the deploy.

## 4. Validate

```
uv run python scripts/home_assistant/validate_ha_config.py          # YAML, dup keys, !include, template syntax, state-model guardrails
uv run pytest k8s/roles/home-assistant/tests   # if you touched a macro
```
(The `validate-ha-config` prek hook runs the first on commit; CI's `pytest` job runs the macro
tests.) Fix before deploying — validation catches Jinja-syntax and structural errors and resolves
entity references against the snapshot, but NOT HA schema or an entity that vanished live
(`scripts/home_assistant/validate_ha_config.py:validate`; the deploy surfaces those).

## 5. Deploy + confirm it loaded

A green deploy is not done — the live evidence is. Deploying without verifying is not a supported
path here. **Prefer the live REST API over the recorder DB.** This section is also the entry
point when an automation didn't fire, or when you need ground-truth live HA state.

HA runs in the k3s cluster on `daniel-box` and is Flux-owned: no script deploys it by hand.
The change reaches the cluster when its PR merges and `promote` publishes it (ConfigMaps + Secret, then a rollout restart of
~60-120s).

1. **A new config file must be added to its `home_assistant_*_files` list in the role's
   `defaults/main.yml`** — the ConfigMap loops over those lists and the init container installs
   whatever the ConfigMap holds. A file no list names never reaches `/config`, and
   `validate_ha_config.py` fails on the disagreement
   (`scripts/home_assistant/tests/test_validate_ha_config.py::test_automation_file_list_flags_unlisted_file`).

2. **Commit (step 6), push, open the PR, then land it.** Merging is what deploys, and
   `land.sh` follows the promotion:
   ```
   ./scripts/deploy_tools/land.sh --pr <n> --arm-merge --await-merge --detach
   cc-wait land <n>
   ```
   There is no config-only mode: the config *is* the ConfigMap, so shipping it is the rollout.

3. **Gate on health:** `uv run python scripts/diagnostics/probe.py health home-assistant` exits 0.
   Pods reading `1/1 Running` is not the gate, because a crashloop can read green between restarts.
   The "could not validate that the sqlite3 database was shutdown cleanly" line on boot is not a
   deploy failure. It means the old pod was killed, so a helper can come back up to 15 minutes old;
   *Storage and networking* in the role's `docs/platform.md` has what is known.

4. **Prove it loaded**, using the live-API commands below:
   - **Assert ALL automations loaded** (not just one): `uv run python scripts/diagnostics/probe.py ha
     verify-automations` — exit 0 = every automation in `files/automations/*.yaml` is present in
     the live instance and not `unavailable`. A non-zero exit lists the dropped/errored ids
     (a schema error HA silently skipped at load;
     `scripts/diagnostics/tests/probe_workloads/test_probe_ha.py::test_automation_load_errors_flags_missing_and_unavailable`).
   - **Assert something still PROVIDES every referenced entity**: `uv run python scripts/diagnostics/probe.py ha
     verify-entities` — it diffs `state/external_entities.yml` against live HA and exits non-zero
     on anything that vanished or that Home Assistant only restored
     (`scripts/diagnostics/tests/probe_workloads/test_probe_ha_properties.py::test_an_id_vanished_exactly_when_it_is_absent_or_restored`).
     A restored id has two causes, and the output names what to do for each.
     Run it every deploy, not only when you touched entities. Nothing
     else in this repo can see a disappearance: `validate_ha_config.py` resolves references against
     that snapshot (`scripts/home_assistant/ha_state_checks.py:resolution_errors`), so a name that
     *stopped* existing reads exactly like one that resolves. When something does turn up dead,
     **fix the config first and refresh the snapshot second**: `refresh` alone drops the ids and
     makes the validator start failing on the still-present config refs, which is the desired
     signal, not a fix.
   - Edited an automation → `probe.py ha automation <id-or-alias>` must find it, and
     `last_triggered` must advance once you trigger it.
   - Edited an entity/template → `probe.py ha state <entity_id>` — value present and
     `last_updated` newer than the pod's start time.

5. **Report** the deploy result, the health line, and the live load/fire evidence. If health
   fails or the automation didn't load, pull logs
   (`kubectl -n homelab logs deploy/home-assistant --tail=50` from daniel-box) before
   declaring success.

### The live API

`scripts/diagnostics/probe.py ha …` is read-only and allow-listed (no prompt); it queries HA's
REST API with the `claude_ha_token` (`scripts/diagnostics/probe_lib/ha.py:ha_token`):

- **Entity state:** `probe.py ha state <entity_id>` → current `state` + attributes +
  `last_changed`/`last_updated`. `--json` for raw.
- **Did an automation load / fire?** `probe.py ha automation <id-or-alias>` → on/off +
  `last_triggered`. It accepts the automation's `id`, its alias-slug or the full
  `automation.<slug>`
  (`scripts/diagnostics/tests/probe_workloads/test_probe_ha.py::test_match_automation_finds_it_by_id_slug_or_entity_id`).
  A non-zero exit + "not found" means it did NOT load (`scripts/diagnostics/probe_lib/ha.py:run_ha`).
- **Why did it run but no-op?** `probe.py ha why <id-or-alias>` pulls the live per-condition
  trace. Traces are in-memory and wiped on every HA restart, and an automation whose trigger
  NEVER matched leaves no trace — for that case use `probe.py ha get "logbook?entity=<entity_id>"` + `last_triggered`.
  The logbook is empty for the high-churn automations `configuration.yaml`'s `recorder:` excludes
  (`k8s/roles/home-assistant/tests/ha_config/test_recorder_keeps_automation_attribution.py::test_no_automation_or_script_domain_exclude`).
- **Live error log:** `probe.py ha get error_log` — catches a template that parsed structurally
  but throws at render time, or an integration that failed to set up.

To confirm an automation *fired*: note `last_triggered`, cause the trigger, re-query, and check
it advanced.

`probe.py ha` needs a host age key to decrypt the token (`scripts/diagnostics/probe_lib/ha.py:ha_token`),
so run it on daniel-server or daniel-box. If HA is down, check first with `probe.py health home-assistant`, then drill down
with `kubectl -n homelab get pods -l app=home-assistant` and the pod logs. The agent user
`claude` holds no age key, so every `probe.py ha` command fails for it on both hosts. As that
user, gate on `probe.py health home-assistant`, report the change as not verified live, and name
the two commands for the operator: `probe.py ha verify-automations` and
`probe.py ha verify-entities`.

### The verification traps

1. **alias-slug ≠ id.** An automation's `entity_id` is derived from its **alias** (slugified) at
   first creation, NOT its `id`. So `id: bedroom_fan_temperature` lives at
   `automation.bedroom_fan_temperature_control`. `probe.py ha automation` handles this
   (`scripts/diagnostics/tests/probe_workloads/test_probe_ha.py::test_match_automation_finds_it_by_id_slug_or_entity_id`); if you
   ever read `/api/states` or the recorder directly, match by the alias-slug or `attributes.id`.
2. **The recorder DB goes stale after a restart.** Rows can predate the restart. Discriminate
   live vs stale by comparing a row's `last_updated_ts` against the pod's start time
   (`kubectl -n homelab get pod -l app=home-assistant -o jsonpath='{.items[0].status.startTime}'`).
   The DB lives on the Longhorn PVC, so reaching it means going through the pod.
3. **The recorder needs its WAL.** If you must read the SQLite recorder, copy `*.db` **plus**
   `*.db-wal` and `*.db-shm` together — the `.db` alone (or `immutable=1`) gives a stale
   snapshot. A `null` context column does NOT mean "external" — custom integrations stamp their
   own context.

## 6. Commit

Commit the changed file(s) under the role. Only a merged commit deploys: `promote` publishes
master, never a working tree (`scripts/deploy_tools/promote.py:decide`).
Note any non-templated side-effects (e.g. a Z2M device setting via `z2m-device-setting`) in the
role's docs (`k8s/roles/home-assistant/docs/lighting-and-presence.md` for Z2M device state) so they survive a re-pair.

## Watch-outs
- A renamed automation gets a **new** `entity_id` from its new alias — update any reference and
  re-verify by the new slug.
- Don't reintroduce duplicated ramp/curve math — extend the macro and its test instead.
- New/Z2M entities read `unknown` until first report; don't treat that as a broken deploy.
