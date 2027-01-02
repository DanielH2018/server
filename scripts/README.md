# scripts/

The Python and shell tools that render, check, deploy and report on the homelab. Run a Python
tool with `uv run python scripts/<folder>/<name>.py`. Each one prints its flags, and what its
exit codes mean, with `--help`.

| Folder | What is in it | Start with |
|---|---|---|
| `docs/` | The generators of the docs site's reference pages and fragments | `build_docs.py` |
| `dev/` | The issue register, the fan-out of agents, CI reports and the checks to run before a pull request | `findings.py`, `fanout.py`, `repo_guards.py` |
| `backup/` | Retention, reaping and restore tools for the backup buckets | `volume_revert.py` |
| `home_assistant/` | The Home Assistant config check | `validate_ha_config.py` |
| `grafana/` | The export of a dashboard from Grafana into the repo | `export_grafana_dashboards.py` |
| `freshrss/` | Feeds for sites that publish none | `scrape_feed.py` |
| `z2m/` | One shell script that sets a Zigbee2MQTT device option | `set_device_option.sh` |
| `diagnostics/` | Reads of the live cluster: health, alerts, logs, routes | `probe.py --list` |
| `validate/` | Checks over templates, alert rules, pins and host packages | `render_templates.py` |
| `deploy_tools/` | Landing a pull request, and the promotion that follows it | `land.sh`, `promote.py` |
| `secrets_mgmt/` | Creating, rotating and tracking secrets, never printing one | `secret.py`, `secret_rotation.py` |
| `renderer/` | The renderer of every k8s role | `homelab_render.py` |
| `lib/` | What two or more folders share | |
| `tests/` | Tests over `scripts/` as a whole. Each folder keeps its own in `<folder>/tests/` | |

A folder imports only the folders below it. `.claude/rules/python-layout.md` has the order and
where a module goes, and `[tool.importlinter]` in `pyproject.toml` enforces it.

Imports are dotted from this folder (`from lib.git import git`), and no folder has an
`__init__.py`. ADR-0039 (`docs/adr/0039-scripts-is-installed-in-place.md`) says why.
