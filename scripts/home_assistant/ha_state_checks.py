#!/usr/bin/env python3
"""Guardrail checks over the HA state model built by `ha_state_model.py`.

A "check" here is a pure function of an already-loaded config (plus, for a few, the derived
`writes` map or a live/committed snapshot) that returns a list of human-readable error strings —
never raises, never touches the filesystem beyond a small `state/*.yml` declaration file, and
never renders anything. Each one catches a different silent-failure mode the raw YAML would pass
through uncaught: an unresolved entity or service (a typo), a mediator called with an
out-of-vocabulary reason, an override cell or actuator with an undeclared writer, a half-wired
threshold category, a duplicate automation alias, a `system_log_event` trigger with no
`fire_event: true`, or a committed `derived_state.yml`/`STATE.md` gone stale. `check_errors`
aggregates all of them into the one list `validate_ha_config.py` fails CI on.

They sit apart from extraction (`ha_state_model.py`) because extraction answers "what does this
config do" — writers, cells, actuators — while a check answers "is that model internally
consistent, and does it match the outside world (the live entity/service snapshot, the declared
writer lists)". Extraction has one shape (config -> model) and stays correct by construction;
each check instead encodes one specific invariant someone added after it broke silently once, so
they grow independently of each other and of the model they check.
"""

import re
import sys
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path


from lib import yaml_fast
from lib.json_types import as_object, JsonObject, as_list

# DECIDED: module-level and one-way in practice, not deferred — checks are a pure function of
# the model, so this edge is the real dependency, not an artifact of split order. The reverse
# edge (ha_state_model.py:520, `main()`'s `check` subcommand calling check_errors) is the
# deferred one; see the DECIDED marker there for why it isn't worth a third module.
from home_assistant.ha_state_model import (
    DERIVED_YAML,
    EXTERNAL_SERVICES_YAML,
    EXTERNAL_YAML,
    ROLE_DIR,
    STATE_DIR,
    STATE_MD,
    _all_service_calls,
    _is_templated,
    _template_sensor_entities,
    automation_writer,
    build_model,
    call_service,
    config_entities,
    config_services,
    extract_thresholds,
    load_role,
    override_consistency_report,
    render_derived_yaml,
    render_state_md,
)

# Domains the check is responsible for; others come from integrations and are checked only if
# present in `known`.
_MANAGED_DOMAINS = (
    "input_boolean",
    "input_number",
    "input_datetime",
    "input_text",
    "timer",
    "switch",
    "light",
    "fan",
    "scene",
    "binary_sensor",
    "automation",
)

# An automation's entity id is its alias slug, not its `id:`, so its literals are also read out of
# template bodies.
_TEMPLATE_AUTOMATION_REF = re.compile(
    r"\b(?:states|is_state|is_state_attr|state_attr)\(\s*['\"](automation\.[a-z0-9_]+)['\"]"
)


def _walk_entity_id_fields(node: object) -> Iterator[str]:
    """Yield every value of an `entity_id:` key anywhere in `node` (scalar or list)."""
    if isinstance(node, dict):
        ent = node.get("entity_id")
        if isinstance(ent, str):
            yield ent
        elif isinstance(ent, list):
            yield from (e for e in ent if isinstance(e, str))
        for value in node.values():
            yield from _walk_entity_id_fields(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_entity_id_fields(value)


def _template_automation_refs(node: object) -> Iterator[str]:
    """Yield each `automation.<x>` literal passed first to a state-reading call in any string."""
    if isinstance(node, str):
        yield from _TEMPLATE_AUTOMATION_REF.findall(node)
    elif isinstance(node, dict):
        for value in node.values():
            yield from _template_automation_refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from _template_automation_refs(value)


def referenced_entities(config: dict) -> set[str]:
    """Write targets and every structural `entity_id:` field across automations and scripts.

    Covers triggers/conditions/actions. Templated values are dropped (can't be resolved
    statically). NON-GOAL (deliberate): entity ids inside `{{ }}` template bodies
    (states('sensor.x')) are NOT extracted — that is regex-fragile and would make this
    the flaky part of the gate. The one exception is an `automation.<x>` literal passed first
    to `states`, `is_state`, `is_state_attr` or `state_attr`.
    """
    refs: set[str] = set()
    for body in [
        *(config.get("automation") or []),
        *(config.get("script") or {}).values(),
    ]:
        refs |= set(_walk_entity_id_fields(body))
        refs |= set(_template_automation_refs(body))
    return {r for r in refs if not _is_templated(r)}


def resolution_errors(config: dict, known: set[str]) -> list[str]:
    """List errors for each managed-domain entity referenced but absent from `known`.

    Absence means a typo or a stale external snapshot — run `refresh`. Each automation in
    `config` also resolves by its alias slug, so one added since the last `refresh` passes.
    """
    known = known | {automation_writer(a) for a in config.get("automation") or []}
    errs = []
    for ref in sorted(referenced_entities(config)):
        if ref.split(".")[0] in _MANAGED_DOMAINS and ref not in known:
            errs.append(
                f"unresolved entity reference: {ref} "
                f"(typo, or run `ha_state_model.py refresh` if it is a new device)"
            )
    return errs


def referenced_services(config: dict) -> set[str]:
    """Every literal service id called in automations + scripts.

    Skips templated names (no dot -> call_service already returns None; a `domain.{{ }}` form is
    caught by the _is_templated guard).
    """
    return {
        svc
        for call in _all_service_calls(config)
        if (svc := call_service(call)) and not _is_templated(svc)
    }


def service_resolution_errors(config: dict, known_services: set[str]) -> list[str]:
    """A called service absent from `known_services` (= a typo or a stale snapshot — run `refresh`).

    Unlike resolution_errors (entities), this checks EVERY domain unconditionally — there is no
    _MANAGED_DOMAINS gate. The live /api/services snapshot is complete, so no domain such as
    `notify` needs an exemption; that is how `notify.<typo>` is caught.
    """
    errs = []
    for svc in sorted(referenced_services(config)):
        if svc not in known_services:
            errs.append(
                f"unresolved service call: {svc} "
                f"(typo, or run `ha_state_model.py refresh` if it is a new integration)"
            )
    return errs


# Declared, not regex-derived: a drifted constant fails SAFE (a newly valid reason false-fails
# loudly). Mirror changes to lighting.jinja's light_decision and fan.yaml's bedroom_fan_set.
MEDIATOR_REASONS = {
    "script.bedroom_lights_set": {
        "presence",
        "natural",
        "wake",
        "off",
    },
    "script.bedroom_fan_set": {"auto", "boost", "off"},
}


def mediator_reason_errors(config: dict) -> list[str]:
    """HARD: every actuator-mediator call passes a `reason` in that mediator's vocabulary.

    The `reason` must be a STRING. Catches a missing data:/reason, a typo, and the unquoted
    `reason: off` -> YAML `false` -> silent no-op trap (the config is loaded YAML-1.1, so `off`
    is already a bool here).
    """
    errs = []
    for call in _all_service_calls(config):
        svc = call_service(call)
        if svc not in MEDIATOR_REASONS:
            continue
        reason = (call.get("data") or {}).get("reason")
        if not isinstance(reason, str) or reason not in MEDIATOR_REASONS[svc]:
            errs.append(
                f"{svc}: invalid reason {reason!r} — must be a quoted string in "
                f"{sorted(MEDIATOR_REASONS[svc])} (unquoted off/on becomes a YAML bool)"
            )
    return errs


def load_external_entities() -> set[str]:
    if not EXTERNAL_YAML.is_file():
        return set()
    doc = as_object(
        yaml_fast.safe_load(EXTERNAL_YAML.read_text()) or {}, str(EXTERNAL_YAML)
    )
    return {str(entity) for entity in as_list(doc.get("entities", []), "entities")}


def load_external_services() -> set[str]:
    if not EXTERNAL_SERVICES_YAML.is_file():
        return set()
    doc = as_object(
        yaml_fast.safe_load(EXTERNAL_SERVICES_YAML.read_text()) or {},
        str(EXTERNAL_SERVICES_YAML),
    )
    return {str(service) for service in as_list(doc.get("services", []), "services")}


EXPECTED_OVERRIDE_WRITERS = STATE_DIR / "expected_override_writers.yml"
OVERRIDE_CELLS = (
    "input_boolean.bedroom_manual_off",
    "input_boolean.bedroom_fan_manual",
    "input_boolean.bedroom_sleep_mode",
)
SANCTIONED_YAML = STATE_DIR / "sanctioned_writers.yml"


def load_expected_override_writers() -> JsonObject:
    if not EXPECTED_OVERRIDE_WRITERS.is_file():
        return {}
    return as_object(
        yaml_fast.safe_load(EXPECTED_OVERRIDE_WRITERS.read_text()) or {},
        str(EXPECTED_OVERRIDE_WRITERS),
    )


def override_writer_errors(writes: dict, expected: dict) -> list[str]:
    """HARD: the derived writer set of each override boolean must equal the declared list."""
    errs = []
    for cell in OVERRIDE_CELLS:
        got = set(writes.get(cell, []))
        want = set(expected.get(cell, []))
        for extra in sorted(got - want):
            errs.append(
                f"{cell}: undeclared writer {extra} — add it to "
                f"state/expected_override_writers.yml (shared coordination state)"
            )
        for missing in sorted(want - got):
            errs.append(
                f"{cell}: declared writer {missing} no longer writes it — remove it"
            )
    return errs


def _threshold_automation(config: dict) -> dict | None:
    for auto in config.get("automation") or []:
        if auto.get("id") == "bedroom_threshold_alert":
            return auto
    return None


def _trigger_entity_directions(trig: dict) -> Iterator[tuple[str, object]]:
    """Yield (entity_id, to_value) for a state trigger.

    The real bedroom_threshold_alert groups each category's sensors into ONE bad + ONE ok trigger
    with a LIST entity_id, so this must handle both list and scalar forms (a scalar-only collector
    leaves trig_entities empty and false-flags every held sensor as unwired).
    """
    ent = trig.get("entity_id")
    to_val = trig.get("to")
    ids = [ent] if isinstance(ent, str) else (ent if isinstance(ent, list) else [])
    for e in ids:
        if isinstance(e, str):
            yield e, to_val


# Held sensors that send no alert on purpose; other automations read them. The DECIDED marker on
# bedroom_threshold_alert's triggers has the reason.
_HELD_WITHOUT_ALERT = frozenset({"binary_sensor.bedroom_voc_high_held"})


def threshold_pairing_errors(config: dict) -> list[str]:
    """HARD: every threshold sensor has a held sensor, wired into the alert in both directions.

    Four parts: every `<cat>_bad` trigger id has a `<cat>_ok`; every declared threshold has a
    `<threshold>_held` template sensor; each held sensor outside `_HELD_WITHOUT_ALERT` is wired into
    the automation in BOTH directions (on via a _bad list, off via a _ok list); and every triggered
    binary sensor is the held sensor of a declared threshold. Catches a half-added metric and a
    half-added category.
    """
    auto = _threshold_automation(config)
    if not auto:
        return []
    errs = []
    cats = defaultdict(set)
    trig_entities: set[str] = set()
    entity_directions: dict[str, set] = defaultdict(set)
    for trig in auto.get("trigger", []) or []:
        tid = trig.get("id", "")
        if tid.endswith("_bad"):
            cats[tid[:-4]].add("bad")
        elif tid.endswith("_ok"):
            cats[tid[:-3]].add("ok")
        for ent, to_val in _trigger_entity_directions(trig):
            trig_entities.add(ent)
            if to_val is not None:
                entity_directions[ent].add(to_val)
    for cat, sides in sorted(cats.items()):
        if sides != {"bad", "ok"}:
            missing = ({"bad", "ok"} - sides).pop()
            errs.append(f"threshold category '{cat}' is missing its _{missing} trigger")
    held = {f"{t['entity']}_held" for t in extract_thresholds(config)}
    for ent in sorted(held - _template_sensor_entities(config)):
        errs.append(
            f"threshold {ent.removesuffix('_held')} has no {ent} template sensor"
        )
    for ent in sorted(held - trig_entities - _HELD_WITHOUT_ALERT):
        errs.append(f"{ent} is not wired into bedroom_threshold_alert triggers")
    for ent in sorted(held & trig_entities):
        missing = {"on", "off"} - entity_directions.get(ent, set())
        if missing:
            errs.append(
                f"{ent} is wired but missing the "
                f"{'/'.join(sorted(missing))} trigger direction"
            )
    for ent in sorted(trig_entities - held):
        if ent.startswith("binary_sensor."):
            errs.append(
                f"threshold trigger {ent} is not the held sensor of a declared threshold"
            )
    return errs


def _threshold_cfg_text(auto: dict) -> str:
    """Raw text of bedroom_threshold_alert's inline Jinja `cfg` routing map, or '' if absent.

    Used only for a literal key-presence check — never parsed as a dict.
    """
    for step in auto.get("action", []) or []:
        if isinstance(step, dict):
            cfg = (step.get("variables") or {}).get("cfg")
            if isinstance(cfg, str):
                return cfg
    return ""


def threshold_cfg_coverage_errors(config: dict) -> list[str]:
    """HARD: every category with _bad/_ok triggers has a key in the inline `cfg` routing map.

    A category wired into triggers but missing from cfg KeyErrors at runtime on its first crossing
    (the pairing check can't see it — it only checks trigger pairing, not the cfg map). Non-brittle:
    checks the category name appears as a quoted key literal ('cat' or "cat") — no dict parse, and a
    prefix like 'airquality' can't satisfy 'airqualitysevere' because the closing quote anchors it.
    Skipped when there's no cfg block (a structurally different automation).
    """
    auto = _threshold_automation(config)
    if not auto:
        return []
    cfg_text = _threshold_cfg_text(auto)
    if not cfg_text:
        return []
    cats = set()
    for trig in auto.get("trigger", []) or []:
        tid = trig.get("id", "")
        if tid.endswith("_bad"):
            cats.add(tid[:-4])
        elif tid.endswith("_ok"):
            cats.add(tid[:-3])
    errs = []
    for cat in sorted(cats):
        if f"'{cat}'" not in cfg_text and f'"{cat}"' not in cfg_text:
            errs.append(
                f"threshold category '{cat}' has triggers but no key in the inline cfg map "
                f"of bedroom_threshold_alert — it would KeyError at runtime on the first "
                f"crossing; add a '{cat}' entry to the cfg dict"
            )
    return errs


def alias_collision_errors(config: dict) -> list[str]:
    """List errors for automations whose alias-derived entity_id slug collides.

    Two automations with different `id`s can still generate the same `automation.*`
    entity_id when their aliases slug to the same value, silently shadowing one of them.
    """
    seen: dict[str, str] = {}
    errs = []
    for auto in config.get("automation") or []:
        name = automation_writer(auto)
        alias = auto.get("alias") or auto.get("id")
        if name in seen:
            errs.append(
                f"alias-slug collision: {name!r} from {seen[name]!r} and {alias!r}"
            )
        seen[name] = alias
    return errs


def load_sanctioned_writers() -> JsonObject:
    if not SANCTIONED_YAML.is_file():
        return {}
    return as_object(
        yaml_fast.safe_load(SANCTIONED_YAML.read_text()) or {}, str(SANCTIONED_YAML)
    )


def single_writer_errors(writes: dict, sanctioned: dict) -> list[str]:
    """HARD and symmetric: each sanctioned actuator's writer set equals module ∪ exemptions.

    Derived from the config, and checked both ways. An unsanctioned writer fails. A
    sanctioned entry that writes nothing fails too, because a stale entry silently widens the
    allowed set. Mirrors override_writer_errors.
    """
    errs = []
    for actuator, spec in sorted(sanctioned.items()):
        allowed = set(spec.get("module", [])) | set(spec.get("exemptions", []))
        got = set(writes.get(actuator, []))
        for writer in sorted(got - allowed):
            errs.append(
                f"{actuator}: unsanctioned writer {writer} — route it through the mediator "
                f"(script.bedroom_lights_set / bedroom_fan_set) or declare it in "
                f"state/sanctioned_writers.yml"
            )
        for stale in sorted(allowed - got):
            errs.append(
                f"{actuator}: sanctioned writer {stale} no longer writes it — "
                f"remove it from state/sanctioned_writers.yml"
            )
    return errs


def system_log_fire_event_errors(config: dict) -> list[str]:
    """HARD: an automation triggering on `system_log_event` needs `system_log: fire_event: true`.

    That setting goes in configuration.yaml. HA always loads system_log WITHOUT it, so
    the event never fires by default and the trigger never matches — the automation is silently
    dead. A structured-data check, no Jinja or string parsing. (Found the hard way via the
    ha_runtime_error_alert live-fire; this turns it into a pre-deploy gate.)
    """
    offenders = []
    for auto in config.get("automation") or []:
        trig = auto.get("trigger") or auto.get("triggers") or []
        if isinstance(trig, dict):
            trig = [trig]
        for t in trig:
            if not isinstance(t, dict):
                continue
            et = t.get("event_type")
            ets = [et] if isinstance(et, str) else (et if isinstance(et, list) else [])
            if "system_log_event" in ets:
                offenders.append(auto.get("id") or auto.get("alias") or "<unknown>")
                break
    if not offenders:
        return []
    if ((config.get("system_log") or {}).get("fire_event")) is True:
        return []
    return [
        f"automation(s) {sorted(set(offenders))} trigger on system_log_event but "
        f"configuration.yaml does not set `system_log: fire_event: true` — system_log does not "
        f"fire that event by default, so the trigger never matches (silently dead). Add a "
        f"top-level `system_log:` block with `fire_event: true`."
    ]


def freshness_errors(role_dir: Path = ROLE_DIR) -> list[str]:
    """List errors for any generated file that no longer matches the derived model.

    Rebuilds the model from `role_dir` and compares it against the committed
    `DERIVED_YAML` and `STATE_MD`, both of which only `ha_state_model.py generate`
    should update.
    """
    model = build_model(load_role(role_dir))
    errs = []
    for path, want in (
        (DERIVED_YAML, render_derived_yaml(model)),
        (STATE_MD, render_state_md(model)),
    ):
        have = path.read_text() if path.is_file() else ""
        if have != want:
            errs.append(
                f"{path.name} is stale — run `ha_state_model.py generate` and commit"
            )
    return errs


def check_errors(role_dir: Path = ROLE_DIR) -> list[str]:
    """All HARD checks, aggregated. Report-mode invariants are printed (stderr), not failed on."""
    config = load_role(role_dir)
    model = build_model(config)
    known = (
        config_entities(config, config.get("scene") or []) | load_external_entities()
    )
    known_services = config_services(config) | load_external_services()
    errs: list[str] = []
    errs += freshness_errors(role_dir)
    errs += resolution_errors(config, known)
    errs += service_resolution_errors(config, known_services)
    errs += mediator_reason_errors(config)
    errs += override_writer_errors(model["writes"], load_expected_override_writers())
    errs += threshold_pairing_errors(config)
    errs += threshold_cfg_coverage_errors(config)
    errs += alias_collision_errors(config)
    errs += single_writer_errors(model["writes"], load_sanctioned_writers())
    errs += system_log_fire_event_errors(config)
    for line in override_consistency_report(model["writes"]):
        print(f"[state-model report] {line}", file=sys.stderr)
    return errs
