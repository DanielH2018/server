"""Home Assistant: live state, automations, and the read-only WebSocket trace client.

Backs the `ha` and `ha-state` subcommands, and declares both. The alias-slug-vs-id trap lives
here (`match_automation`), as does `ha_trace`, which reads automation traces through the
minimal stdlib WebSocket client in `ha_ws.py`.
"""

import argparse
import glob
import json
import os
import re
import socket
import ssl
from collections.abc import Collection, Iterable, Sequence


from diagnostics.probe_lib.cli_parser import Subcommand, flag, verdict_help
from diagnostics.probe_lib import core, ha_ws
from lib import estate
from lib import observability
from lib.observability import DEFAULT_TIMEOUT
from diagnostics.probe_lib.core import (
    config_get,
    ha_base,
    ha_curl_argv,
    ha_host,
    ha_resolve,
)

from lib.json_types import JsonObject, JsonValue, as_object, as_object_list, text_or
from lib.repo_paths import REPO

# Under `k8s`, not `containers`: HA runs on the cluster.
AUTOMATIONS_DIR = os.path.join(
    REPO,
    "k8s",
    "roles",
    "home-assistant",
    "files",
    "automations",
)


def automations_source_text(directory: str = AUTOMATIONS_DIR) -> str:
    """Every *.yaml under the automations directory, concatenated.

    An empty directory is an error rather than an empty expected set: a gate that expects nothing
    passes on anything.
    """
    paths = sorted(glob.glob(os.path.join(directory, "*.yaml")))
    if not paths:
        raise FileNotFoundError(f"no *.yaml under {directory}")
    parts = []
    for path in paths:
        with open(path, encoding="utf-8") as f:
            parts.append(f.read())
    return "\n".join(parts)


# Anchored at column 0: a trigger or condition `id:` is always indented.
_AUTOMATION_ID_RE = re.compile(r"^- id:\s*(\S+)", re.MULTILINE)

EXTERNAL_ENTITIES_YAML = os.path.join(
    REPO,
    "k8s",
    "roles",
    "home-assistant",
    "state",
    "external_entities.yml",
)

# Regex, not a YAML parse, to keep probe.py dependency-free.
_SNAPSHOT_ENTITY_RE = re.compile(r"^\s*-\s+([a-z_]+\.[A-Za-z0-9_]+)\s*$", re.MULTILINE)


# Home Assistant (pure)


def ha_state_url(base: str, entity_id: str) -> str:
    return f"{base}/api/states/{entity_id}"


def ha_get_url(base: str, path: str) -> str:
    """URL for an arbitrary HA REST path under `base` (scheme://host, no trailing slash).

    Normalizes a leading `/` and an `api/` prefix so `error_log`, `/error_log`, and `/api/error_log`
    all work.
    """
    path = path.lstrip("/")
    if path.startswith("api/"):
        path = path[len("api/") :]
    return f"{base}/api/{path}"


def ha_curl_config(token: str) -> str:
    """The `curl --config -` body carrying the auth header (consumed via stdin)."""
    return f'header = "Authorization: Bearer {token}"\n'


def format_trace(trace: JsonObject | None) -> str:
    """Human timeline from a trace/get result.

    Reads trigger -> each step path -> error, with PASS/FAIL on a condition step (whose result
    is {"result": bool}).

    HA's trace/get payload has `trigger` as a plain string description (e.g. "state of
    binary_sensor.aqara_fp300_presence"); older/nested shapes may be a dict with a `description` key
    — both are handled.
    """
    if not trace:
        return (
            "no stored trace (the automation hasn't run since the last HA restart/deploy; "
            "an automation whose trigger never matched leaves no trace — check `ha get "
            "logbook/<entity>` and the automation's last_triggered for that case; the "
            "logbook is empty for an automation configuration.yaml's recorder excludes)"
        )
    lines = []
    trig = trace.get("trigger") or {}
    if isinstance(trig, dict):
        trig_desc = trig.get("description", trig)
    else:
        trig_desc = trig
    lines.append(f"trigger: {trig_desc}")
    for path, steps in as_object(trace.get("trace") or {}, "trace").items():
        for step in as_object_list(steps, f"trace[{path}]"):
            res = step.get("result")
            verdict = ""
            if isinstance(res, dict) and isinstance(res.get("result"), bool):
                verdict = "  -> PASS" if res["result"] else "  -> FAIL (blocked here)"
            lines.append(f"  {path}{verdict}")
    if trace.get("error"):
        lines.append(f"error: {trace['error']}")
    return "\n".join(lines)


def expected_automation_ids(text: str) -> set[str]:
    """The `id:` of every top-level automation in the automations/ source text.

    Regex over the raw text (no YAML parse) — robust to the HA Jinja inside the file; ids are simple
    slugs.
    """
    return set(_AUTOMATION_ID_RE.findall(text))


def snapshot_entity_ids(text: str) -> set[str]:
    """Every `domain.object_id` listed in external_entities.yml text."""
    return set(_SNAPSHOT_ENTITY_RE.findall(text))


def provided_entity_ids(states: Iterable[JsonObject]) -> set[str]:
    """The ids in an `/api/states` list that something still provides.

    After an entity is removed, Home Assistant keeps listing it as `unavailable` with
    `restored: true`. An entity whose integration only reports it unavailable has no such
    attribute.
    """
    return {
        str(s["entity_id"])
        for s in states
        if _attributes(s).get("restored") is not True
    }


def vanished_snapshot_entities(
    snapshot_ids: Iterable[str], live_entity_ids: Iterable[str]
) -> list[str]:
    """Ids present in state/external_entities.yml that nothing provides live, sorted.

    `live_entity_ids` is `provided_entity_ids`'s answer.

    The snapshot is what validate_ha_config.py resolves config references against, and it is
    only rewritten by an explicit `ha_state_model.py refresh`. That makes the resolution guard
    good at catching a TYPO and structurally blind to a DISAPPEARANCE: an integration entity
    that goes away stays in the snapshot, so every reference to it keeps validating clean while
    `states()` quietly returns 'unknown' at runtime. A renamed entity, such as
    sensor.pixel_9_pro_do_not_disturb_sensor, can disable features without any check going red.
    This turns that class into a live gate.
    """
    live = set(live_entity_ids)
    return sorted(e for e in set(snapshot_ids) if e not in live)


def format_vanished(gone: Sequence[str], listed: Collection[str], total: int) -> str:
    """The `verify-entities` report on the ids `vanished_snapshot_entities` found.

    Args:
        gone: the snapshot ids nothing provides.
        listed: every id Home Assistant lists, a restored one included.
        total: how many ids the snapshot holds.
    """
    restored = [e for e in gone if e in listed]
    absent = [e for e in gone if e not in listed]
    lines = [
        f"{len(gone)} of {total} snapshot entities have no provider: "
        f"{len(absent)} absent, {len(restored)} restored"
    ]
    if absent:
        lines += ["Absent, so Home Assistant does not list them:"]
        lines += [f"  {e}" for e in absent]
        lines += [
            "  Re-point the config that reads them, then run `ha_state_model.py refresh` + "
            "`generate`."
        ]
    if restored:
        lines += ["Restored, so Home Assistant lists them but nothing provides them:"]
        lines += [f"  {e}" for e in restored]
        lines += [
            "  If an integration or the MQTT broker is down, or Home Assistant has just "
            "started: fix it or wait, run this again, and do not refresh.",
            "  If the entity was removed on purpose: drop its line from "
            "external_entities.yml.",
        ]
    return "\n".join(lines)


def automation_load_errors(
    expected_ids: Iterable[str], live_automations: Iterable[JsonObject]
) -> list[str]:
    """Return one error string per automation id that is defined but did not load cleanly.

    `expected_ids` are ids from files/automations/*.yaml; `live_automations` are the
    automation.* entries from /api/states. A defined id with no live automation carrying
    that attributes.id did NOT load (dropped). A defined id whose live automation is
    `unavailable` errored at load. A disabled automation (state 'off') is fine. Live ids
    not in the file (UI/.storage cruft) are ignored — this gate is file-driven so cruft
    can't make it red.
    """
    by_id: dict[str, JsonObject] = {}
    for a in live_automations:
        aid = _attributes(a).get("id")
        if isinstance(aid, str):
            by_id[aid] = a
    errs = []
    for aid in sorted(expected_ids):
        live = by_id.get(aid)
        if live is None:
            errs.append(
                f"automation {aid} is defined in files/automations/ but did not load"
            )
        elif live.get("state") == "unavailable":
            errs.append(
                f"automation {aid} loaded but is unavailable (config error at load)"
            )
    return errs


def tls_context() -> ssl.SSLContext:
    """A client TLS context with the protocol floor stated rather than inherited.

    `ssl.create_default_context()` already refuses TLS below 1.2 on this Python, so the
    assignment changes no handshake.
    """
    # DECIDED: state the floor instead of leaving it to the platform default. CodeQL's
    # py/insecure-protocol reads a bare default context as permitting TLSv1 and TLSv1_1, and
    # a hand-dismissal of that alert does not survive the next file move. (ADR-0016)
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def ha_trace(
    host: str,
    token: str,
    automation_id: str,
    timeout: float = DEFAULT_TIMEOUT,
    connect_ip: str | None = None,
) -> JsonObject | None:
    """Fetch the latest execution trace for an automation via the HA WebSocket API.

    Read-only: sends ONLY auth + trace/list + trace/get. Returns the trace dict, or None if no
    stored trace.

    `host` is the unsuffixed .local hostname (TLS on 443, SNI/Host). `connect_ip` pins the TCP
    connection to the ingress VIP — since the bridge teardown (slice-7 BT4) the host shell's DNS
    answer for the name is not the cluster edge (see ha_host).
    """
    import base64
    import os

    raw = socket.create_connection((connect_ip or host, 443), timeout=timeout)
    sock = tls_context().wrap_socket(raw, server_hostname=host)
    try:
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall(
            (
                f"GET /api/websocket HTTP/1.1\r\nHost: {host}\r\n"
                f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        recv_exact = ha_ws.recv_exact_from(sock)
        # consume the HTTP 101 upgrade response (headers end with a blank line)
        header = b""
        while b"\r\n\r\n" not in header:
            header += recv_exact(1)
        ha_ws.recv_json(recv_exact)  # auth_required
        ha_ws.send_json(sock, {"type": "auth", "access_token": token})
        if ha_ws.recv_json(recv_exact).get("type") != "auth_ok":
            raise observability.Unreadable(
                "HA websocket auth failed (check claude_ha_token)"
            )
        ha_ws.send_json(
            sock,
            {
                "id": 1,
                "type": "trace/list",
                "domain": "automation",
                "item_id": automation_id,
            },
        )
        listed = as_object_list(ha_ws.recv_json(recv_exact).get("result"), "trace/list")
        if not listed:
            return None
        run_id = listed[-1]["run_id"]
        ha_ws.send_json(
            sock,
            {
                "id": 2,
                "type": "trace/get",
                "domain": "automation",
                "item_id": automation_id,
                "run_id": run_id,
            },
        )
        result = ha_ws.recv_json(recv_exact).get("result")
        return None if result is None else as_object(result, "trace/get")
    finally:
        sock.close()


def _slug(name: str) -> str:
    """HA-style slug: lowercase, non-alphanumerics collapsed to single `_`."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def _attributes(state: JsonObject) -> JsonObject:
    """The `attributes` object of one `/api/states` entry, empty when it has none."""
    return as_object(state.get("attributes") or {}, "attributes")


def match_automation(states: Iterable[JsonObject], query: str) -> JsonObject | None:
    """Find an automation in a `/api/states` list by entity_id, `attributes.id`, or slug.

    Resolves the alias-slug-vs-id trap: an automation's entity_id derives from its
    *alias*, not its `id`, so the two can differ (e.g. id `bedroom_fan_temperature` ->
    `automation.bedroom_fan_temperature_control`). Accepts a bare slug/id or a full
    `automation.<slug>` entity_id. Returns None if no match.
    """
    want_entity = query if query.startswith("automation.") else "automation." + query
    for s in states:
        eid = s.get("entity_id", "")
        if not isinstance(eid, str) or not eid.startswith("automation."):
            continue
        attrs = _attributes(s)
        if eid == want_entity:
            return s
        if attrs.get("id") == query:
            return s
        if _slug(text_or(attrs.get("friendly_name"))) == query:
            return s
    return None


def format_ha_state(obj: JsonObject) -> str:
    """One-to-two-line human summary of a single `/api/states/<entity>` object."""
    attrs = _attributes(obj)
    head = f"{obj.get('entity_id', '?')} = {obj.get('state')}"
    name = attrs.get("friendly_name")
    if name:
        head += f"  ({name})"
    lc, lu = obj.get("last_changed"), obj.get("last_updated")
    tail = []
    if lc:
        tail.append(f"last_changed={lc}")
    if lu and lu != lc:
        tail.append(f"last_updated={lu}")
    return head + ("\n  " + "  ".join(tail) if tail else "")


def format_ha_automation(obj: JsonObject) -> str:
    """Human summary of an automation state — on/off + id + last_triggered."""
    attrs = _attributes(obj)
    return (
        f"{obj.get('entity_id', '?')} = {obj.get('state')}  "
        f"({attrs.get('friendly_name', '?')})\n"
        f"  id={attrs.get('id')}  last_triggered={attrs.get('last_triggered')}"
    )


def ha_state_rows(states: Iterable[JsonObject], model: JsonObject) -> str:
    """Render the derived cells/automations annotated with live values from a /api/states list."""
    by_id = {s["entity_id"]: s for s in states}
    lines = ["Cells:"]
    for cell_value in as_object(model["cells"], "model cells").values():
        entity = str(as_object(cell_value, "model cell")["entity"])
        s = by_id.get(entity)
        val = s["state"] if s else "—(absent)"
        when = s.get("last_changed", "") if s else ""
        lines.append(f"  {entity:<52} = {val:<12} {when}")
    anomalies = []
    sleep = by_id.get("input_boolean.bedroom_sleep_mode", {}).get("state")
    if sleep == "on":
        anomalies.append("sleep_mode is on (verify expected at this hour)")
    moff = by_id.get("input_boolean.bedroom_manual_off", {}).get("state")
    if moff == "on":
        anomalies.append("manual_off is on (presence will NOT auto-light)")
    if anomalies:
        lines = [
            f"⚠ {len(anomalies)} anomaly(ies): " + "; ".join(anomalies),
            "",
        ] + lines
    return "\n".join(lines)


# low-level argv / parsing helpers (pure)


def ha_token() -> str:
    """Decrypt claude_ha_token from the SOPS secrets file.

    Requires the host's age key (present on daniel-server, where HA runs).
    """
    return core.sops_extract("claude_ha_token")


def ha_get(url: str, token: str, resolve: str | None = None) -> str:
    """Authenticated HA GET; returns the response body. Token is passed via stdin."""
    return config_get(url, ha_curl_config(token), resolve=resolve)


def ha_get_json(url: str, token: str, resolve: str | None = None) -> JsonValue:
    """`ha_get` parsed as JSON. curl has no `--fail` here, so a 401 arrives as the body."""
    return observability.parse_json(url, ha_get(url, token, resolve=resolve))


def ha_states(token: str) -> list[JsonObject]:
    """Every live entity's state, from HA's `/api/states`."""
    url = ha_get_url(ha_base(), "states")
    return as_object_list(ha_get_json(url, token, resolve=ha_resolve()), url)


def _ha_url(ip: str, ns: argparse.Namespace) -> str:
    if ns.ha_cmd == "state":
        return ha_state_url(ip, ns.entity_id)
    if ns.ha_cmd == "automation":
        return ha_get_url(ip, "states")  # fetch all, then match locally
    return ha_get_url(ip, ns.path)  # get


def run_ha(ns: argparse.Namespace) -> int:
    """Dispatch a parsed `ha` subcommand against the live HA API.

    Handles trace/why, verify-automations, verify-entities, get, state, and a bare
    automation lookup.

    Args:
        ns: The parsed argparse namespace for the `ha` subcommand.

    Returns:
        0 on success, 1 when the check itself found a problem (e.g. an automation not
        found, an entity nothing provides, an unparseable body).
    """
    if ns.ha_cmd in ("trace", "why"):
        if ns.dry_run:
            print(
                f"wss://<ha-bridge-host>/api/websocket  trace/list+trace/get for {ns.query!r} "
                f"# + auth Bearer <redacted>"
            )
            return 0
        token = ha_token()
        states = ha_states(token)
        m = match_automation(states, ns.query)
        if m is None:
            print(
                f"automation '{ns.query}' not found (by entity_id, id, or alias-slug)"
            )
            return 1
        automation_id = _attributes(m).get("id")
        if not automation_id or not isinstance(automation_id, str):
            print(f"{m['entity_id']}: no config id (cannot fetch trace)")
            return 1
        print(
            format_trace(
                ha_trace(
                    ha_host(), token, automation_id, connect_ip=estate.metallb_vip()
                )
            )
        )
        return 0
    if ns.ha_cmd == "verify-automations":
        if ns.dry_run:
            print(
                " ".join(ha_curl_argv(ha_get_url("<ha-ip>", "states")))
                + f"   # + Bearer; compare attributes.id against ids in {AUTOMATIONS_DIR}/*.yaml"
            )
            return 0
        states = ha_states(ha_token())
        live = [
            s for s in states if str(s.get("entity_id", "")).startswith("automation.")
        ]
        expected = expected_automation_ids(automations_source_text())
        errs = automation_load_errors(expected, live)
        if errs:
            for e in errs:
                print(e)
            return 1
        print(f"all {len(expected)} automations loaded")
        return 0
    if ns.ha_cmd == "verify-entities":
        if ns.dry_run:
            print(
                " ".join(ha_curl_argv(ha_get_url("<ha-ip>", "states")))
                + f"   # + Bearer; compare the entity_ids not marked restored against {EXTERNAL_ENTITIES_YAML}"
            )
            return 0
        states = ha_states(ha_token())
        with open(EXTERNAL_ENTITIES_YAML, encoding="utf-8") as f:
            snapshot = snapshot_entity_ids(f.read())
        gone = vanished_snapshot_entities(snapshot, provided_entity_ids(states))
        if gone:
            listed = {str(s["entity_id"]) for s in states}
            print(format_vanished(gone, listed, len(snapshot)))
            return 1
        print(f"all {len(snapshot)} snapshot entities have a provider")
        return 0
    if ns.dry_run:
        argv = ha_curl_argv(_ha_url("<ha-ip>", ns))
        print(
            " ".join(argv)
            + "   # + Authorization: Bearer <redacted> (via --config stdin)"
        )
        return 0
    url = _ha_url(ha_base(), ns)
    body = ha_get(url, ha_token(), resolve=ha_resolve())
    if ns.ha_cmd == "get":
        print(core.redact_log_secrets(body), end="")  # see redact_log_secrets
        return 0
    if ns.ha_cmd == "state":
        try:  # parsed even for --json, which would otherwise pass an error page as 0
            obj = json.loads(body)
        except json.JSONDecodeError:  # an error page: the entity was never read
            body = core.redact_log_secrets(body.strip())
            raise observability.Unreadable(
                f"HA answered {url} with non-JSON:\n{body}"
            ) from None
        if ns.json:
            print(body)
            return 0
        # A missing entity returns {"message": "Entity not found."}.
        if not isinstance(obj, dict) or "entity_id" not in obj:
            msg = obj.get("message") if isinstance(obj, dict) else body.strip()
            print(f"{ns.entity_id}: {msg or 'not found'}")
            return 1
        print(format_ha_state(obj))
        return 0
    # automation
    m = match_automation(
        as_object_list(observability.parse_json(url, body), url), ns.query
    )
    if m is None:
        print(f"automation '{ns.query}' not found (by entity_id, id, or alias-slug)")
        return 1
    print(json.dumps(m) if ns.json else format_ha_automation(m))
    return 0


def run_ha_state(ns: argparse.Namespace) -> int:
    """Print the derived state-model rows, and the full entity inventory if requested.

    Args:
        ns: The parsed argparse namespace for the `ha state` subcommand.
    """
    # DECIDED: deferred — `ha state` needs build_model(); ha_state_model.py:434 needs
    # this module's ha_get/ha_token for `refresh`. Pinned in ALLOWED_CYCLES.
    from home_assistant import ha_state_model

    if ns.dry_run:
        print(
            " ".join(ha_curl_argv(ha_get_url("<ha-ip>", "states")))
            + "   # + Bearer (stdin)"
        )
        return 0
    states = ha_states(ha_token())
    model = ha_state_model.build_model(ha_state_model.load_role())
    print(ha_state_rows(states, model))
    if ns.inventory:
        print("\nInventory:")
        for s in sorted(states, key=lambda x: str(x["entity_id"])):
            print(f"  {s['entity_id']:<55} {s['state']}")
    return 0


# The `ha` subcommands that end with a PROBE-VERDICT line; the rest only print state.
VERDICT_HA_SUBCOMMANDS = frozenset({"verify-automations", "verify-entities"})


def _ha_arguments(parser: argparse.ArgumentParser) -> None:
    hasub = parser.add_subparsers(dest="ha_cmd", required=True)
    hs = hasub.add_parser("state", help="GET /api/states/<entity_id>")
    hs.add_argument("entity_id", help="e.g. fan.tower_fan")
    flag(hs, "--json", "print raw JSON")
    hauto = hasub.add_parser(
        "automation", help="one automation by id, alias-slug, or entity_id"
    )
    hauto.add_argument(
        "query", help="automation id, alias-slug, or full automation.<slug>"
    )
    flag(hauto, "--json", "print raw JSON")
    hg = hasub.add_parser("get", help="raw GET /api/<path>, e.g. error_log")
    hg.add_argument("path")
    htr = hasub.add_parser(
        "trace",
        aliases=["why"],
        help="why an automation last ran/no-op'd (per-condition WS trace)",
    )
    htr.add_argument(
        "query", help="automation id, alias-slug, or full automation.<slug>"
    )
    hasub.add_parser(
        "verify-automations",
        **verdict_help(
            "assert every automation in files/automations/ loaded",
            "all loaded",
            "an automation failed to load",
        ),
    )
    hasub.add_parser(
        "verify-entities",
        **verdict_help(
            "assert something still provides every entity in state/external_entities.yml; an "
            "entity Home Assistant only restored has no provider",
            "every entity has a provider",
            "an entity is absent or only restored",
        ),
    )


def _ha_state_arguments(parser: argparse.ArgumentParser) -> None:
    flag(parser, "--inventory", "also dump every live entity grouped by domain")


HA = Subcommand(
    name="ha",
    summary="Home Assistant live state (read-only, GET)",
    help="Home Assistant live state (read-only, GET)",
    arguments=_ha_arguments,
    run=run_ha,
)
HA_STATE = Subcommand(
    name="ha-state",
    summary="live view of the derived HA state model",
    help="live view of the derived state model",
    arguments=_ha_state_arguments,
    run=run_ha_state,
)
