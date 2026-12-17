"""One stub for every command `homelab-reconcile` runs, dispatched on the name it is called as.

`_reconcile_host.py` puts a wrapper per command on reconcile's `PATH`. Each wrapper imports
this module and calls `main(<command>, <args>)`. The stub reads the host it fakes from
`$STUB_STATE/state.marshal`, writes back what a call changed, and appends one record per call
to `$STUB_STATE/calls.marshal`: the argv, and whether dpkg's frontend lock was free at that
moment. `Node` in `_reconcile_host.py` owns both files' format.

A reconcile run makes about 800 calls, so the module's top-level imports skip `json` and
`fnmatch`, which pull in `re`, and `pathlib`. A handler that needs one imports it itself.
`hosts/lib/tests/reconcile/test_reconcile_stub_imports.py` holds this.

State keys:
    host: what `hostname` prints.
    installed: package -> [three-letter dpkg status, version].
    units: unit -> {"load": loaded|masked|not-found, "active": active|inactive|failed,
        "enabled": enabled|disabled|static}. A unit missing here is not loaded.
    fail: "<verb> <unit>" strings, each a systemctl call that exits 1, "daemon-reload", which
        makes `systemctl daemon-reload` exit 1, "udevadm <subcommand>" strings, each a udevadm
        call that exits 1, and "dpkg -S", which makes every `dpkg -S` exit 2. `systemctl show` refuses a whole call that names a template's own name, or a
        unit with a "show <unit>" string here.
    owned: paths `dpkg -S` reports a package owns.
    crontabs: user -> crontab text. A user missing here has no crontab.
    effects: "<verb> <unit>" -> {"write": {absolute path: text}, "queue": [unit, ...],
        "pulls": [unit, ...]}, what a successful call of that verb leaves behind: the files it
        writes under HOMELAB_ROOT, the units it adds to /run/homelab-secrets/pending.json, and
        the units it starts as dependencies.
    A unit's "limit": true makes `start` and `restart` fail until `reset-failed` clears it. A
    unit's "invocation" is what `systemctl show -p InvocationID` prints, and a start, restart or
    try-restart changes it.
    commands: command -> stderr. `sysctl`, `systemd-tmpfiles`, `locale-gen`, `sshd`,
        `fail2ban-client`, `squid` and `rsyslogd` exit 1 with that text.
    ufw: {"active": bool, "rules": [[spec, comment], ...], "fail": ["<argv joined>", ...]}. The
        stub replays what `ufw` 0.36.2-6 did when measured (docs/deploy/host-packages.md, *The ufw
        arm*): appending a spec that exists relabels it in place, `insert` of one skips, a delete
        with no comment matches any comment, and a delete with another comment matches none.
        "reorder_on_enable" reverses the rules when ufw is enabled. `ufw status` prints only
        `Status: inactive` while inactive, which is why the arm reads
        `ufw show added`. "policy" maps a direction to its default, and defaults to one the arm
        must change. `ufw default` sets it and logs itself to "defaults". `ufw status verbose`
        prints the policies only while active, as ufw does. "before_input" is what
        `iptables -S ufw-before-input` prints, and defaults to the chain before.rules loads.
    users, sysusers, expired, libvirt, conffiles: the users, libvirt and lines arms' state,
        documented in `_reconcile_arms_stub.py`, which also holds those arms' commands.
"""

import _reconcile_arms_stub as arms
import fcntl
import marshal
import os
import sys

STATE = os.path.join(os.environ["STUB_STATE"], "state.marshal")
CALLS = os.path.join(os.environ["STUB_STATE"], "calls.marshal")
LOCK = os.path.join(os.environ["HOMELAB_ROOT"], "var/lib/dpkg/lock-frontend")


def main(command: str, args: list[str]) -> int:
    with open(STATE, "rb") as handle:
        state = marshal.load(handle)
    with open(CALLS, "ab") as calls:
        marshal.dump({"argv": [command, *args], "lock_free": _lock_free()}, calls)
    code = HANDLERS[command](state, args)
    with open(STATE, "wb") as handle:
        marshal.dump(state, handle)
    return code


def _lock_free() -> bool:
    if not os.path.exists(LOCK):
        return True
    with open(LOCK, "r+") as handle:
        try:
            fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
    return True


def hostname(state: dict, args: list[str]) -> int:
    print(state["host"])
    return 0


def dpkg_query(state: dict, args: list[str]) -> int:
    if args[2].startswith("${Conffiles}"):
        return arms.conffiles(state, args[3])
    code = 0
    for package in args[3:]:
        if package in state["installed"]:
            status, version = state["installed"][package]
            print(f"{package} {status}{version}")
        else:
            print(f"dpkg-query: no packages found matching {package}", file=sys.stderr)
            code = 1
    return code


def dpkg(state: dict, args: list[str]) -> int:
    """`dpkg -S <path>...`: exit 1 when any path is unowned, as dpkg does."""
    if args[0] != "-S" or len(args) < 2:
        raise SystemExit(f"stub dpkg: unexpected {args}")
    if "dpkg -S" in state["fail"]:
        print("dpkg-query: error: the database is locked", file=sys.stderr)
        return 2
    code = 0
    for path in args[1:]:
        if path in state["owned"]:
            print(f"some-package: {path}")
        else:
            print(f"dpkg-query: no path found matching pattern {path}", file=sys.stderr)
            code = 1
    return code


def crontab(state: dict, args: list[str]) -> int:
    user = args[args.index("-u") + 1]
    if "-l" in args:
        if user not in state["crontabs"]:
            print(f"no crontab for {user}", file=sys.stderr)
            return 1
        print(state["crontabs"][user], end="")
        return 0
    state["crontabs"][user] = sys.stdin.read()
    return 0


def systemctl(state: dict, args: list[str]) -> int:
    verb, rest = args[0], args[1:]
    units = state["units"]
    if verb == "show":
        return _show(units, rest, state["fail"])
    if verb == "list-units":
        return _list_units(units, rest)
    if verb == "reset-failed":
        return _reset_failed(units, rest)
    if verb == "daemon-reload":
        return 1 if "daemon-reload" in state["fail"] else 0
    (unit,) = rest
    if "@." in unit and verb in ("start", "stop", "restart"):
        print(f"Unit name {unit} is missing the instance name.", file=sys.stderr)
        return 1
    if f"{verb} {unit}" in state["fail"]:
        print(f"Job for {unit} failed.", file=sys.stderr)
        return 1
    known = units.get(unit)
    if verb == "is-active":
        print(known["active"] if known else "inactive")
        return 0 if known and known["active"] == "active" else 3
    if verb == "is-enabled":
        print(known["enabled"] if known else "not-found")
        return 0 if known and known["enabled"] == "enabled" else 1
    if known is None:
        print(f"Unit {unit} not loaded.", file=sys.stderr)
        return 5
    if verb == "stop":
        known["active"] = "inactive"
    elif verb in ("start", "restart"):
        if known["load"] != "loaded":
            print(f"Unit {unit} is {known['load']}.", file=sys.stderr)
            return 1
        if known.get("limit"):
            print(f"{unit}: start request repeated too quickly", file=sys.stderr)
            return 1
        known["active"] = "active"
        known["invocation"] = known.get("invocation", "inv0") + "+"
        _effects(state, f"{verb} {unit}")
    elif verb in ("try-restart", "reload"):
        known["invocation"] = known.get("invocation", "inv0") + "+"
    else:
        raise SystemExit(f"stub systemctl: unexpected {args}")
    return 0


def _reset_failed(units: dict, names: list[str]) -> int:
    """Clear each name's start limit, as systemd 255 does.

    It carries on past a name that is not loaded and exits 1 at the end. With no name it would
    clear every failed unit on the host, which reconcile must never ask for.
    """
    if not names:
        raise SystemExit(
            "stub systemctl: reset-failed with no unit clears every failed unit"
        )
    code = 0
    for unit in names:
        if unit in units:
            units[unit].pop("limit", None)
        else:
            print(f"Unit {unit} not loaded.", file=sys.stderr)
            code = 1
    return code


def _list_units(units: dict, args: list[str]) -> int:
    """The loaded units matching the glob whose active state is in `--state=`, one per line."""
    (states,) = [
        a.removeprefix("--state=").split(",") for a in args if a.startswith("--state=")
    ]
    import fnmatch

    (pattern,) = [a for a in args if not a.startswith("--")]
    for name, known in sorted(units.items()):
        if fnmatch.fnmatch(name, pattern) and known["active"] in states:
            print(f"{name} loaded {known['active']} running")
    return 0


def _effects(state: dict, call: str) -> None:
    import json
    from pathlib import Path

    root = Path(os.environ["HOMELAB_ROOT"])
    effect = state.get("effects", {}).get(call, {})
    for unit in effect.get("pulls", []):
        state["units"][unit]["active"] = "active"
    for path, text in effect.get("write", {}).items():
        target = root / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    if effect.get("queue"):
        pending = root / "run/homelab-secrets/pending.json"
        pending.parent.mkdir(parents=True, exist_ok=True)
        queue = json.loads(pending.read_text()) if pending.exists() else []
        pending.write_text(json.dumps(sorted(set(queue) | set(effect["queue"]))))


def _show(units: dict, args: list[str], fail: list[str]) -> int:
    names = [arg for i, arg in enumerate(args) if arg != "-p" and args[i - 1] != "-p"]
    if "--value" in names:
        (unit,) = [name for name in names if name != "--value"]
        known = units.get(unit)
        if "InvocationID" in args:
            print(known.get("invocation", "inv0") if known else "")
        else:
            print(known["load"] if known else "not-found")
        return 0
    import fnmatch

    if any("@." in name or f"show {name}" in fail for name in names):
        print(
            "Failed to get properties: a template's name is not a unit", file=sys.stderr
        )
        return 1
    matched = []
    for name in names:
        if "*" in name:
            matched += [unit for unit in sorted(units) if fnmatch.fnmatch(unit, name)]
        else:
            matched.append(name)
    blocks = []
    for unit in matched:
        known = units.get(unit, {"load": "not-found", "active": "inactive"})
        blocks.append(
            f"Id={unit}\nLoadState={known['load']}\nActiveState={known['active']}\n"
        )
    print("\n".join(blocks), end="")
    return 0


def refusing(state: dict, name: str) -> int:
    """Exit 1 with the text the test gave this command, else 0."""
    text = state.get("commands", {}).get(name)
    if text is not None:
        print(text, file=sys.stderr)
    return 0 if text is None else 1


def sysctl(state: dict, args: list[str]) -> int:
    return refusing(state, "sysctl")


def systemd_tmpfiles(state: dict, args: list[str]) -> int:
    return refusing(state, "systemd-tmpfiles")


def locale_gen(state: dict, args: list[str]) -> int:
    return refusing(state, "locale-gen")


def sshd(state: dict, args: list[str]) -> int:
    return refusing(state, "sshd")


def rsyslogd(state: dict, args: list[str]) -> int:
    return refusing(state, "rsyslogd")


def fail2ban_client(state: dict, args: list[str]) -> int:
    return refusing(state, "fail2ban-client")


def squid(state: dict, args: list[str]) -> int:
    return refusing(state, "squid")


def udevadm(state: dict, args: list[str]) -> int:
    if f"udevadm {args[0]}" in state["fail"]:
        print(f"udevadm {args[0]} failed.", file=sys.stderr)
        return 1
    return 0


def ufw(state: dict, args: list[str]) -> int:
    model = state["ufw"]
    rules = model["rules"]
    if " ".join(args) in model.get("fail", []):
        print(f"ERROR: stub ufw refuses {' '.join(args)}", file=sys.stderr)
        return 1
    if args[:2] == ["show", "added"]:
        print("Added user rules (see 'ufw status' for running firewall):")
        for spec, comment in rules:
            print(f"ufw {spec}" + (f" comment '{comment}'" if comment else ""))
        if not rules:
            print("(None)")
    elif args == ["status", "verbose"]:
        print(f"Status: {'active' if model['active'] else 'inactive'}")
        if model["active"]:
            policy = {**STOCK_POLICY, **model.get("policy", {})}
            print(
                f"Default: {policy['incoming']} (incoming), {policy['outgoing']} (outgoing), "
                f"{policy['routed']} (routed)"
            )
    elif args[0] == "status":
        if not model["active"]:
            print("Status: inactive")
        else:
            print(
                "Status: active\n\n     To    Action    From\n     --    ------    ----"
            )
            for number, (spec, comment) in enumerate(rules, 1):
                print(
                    f"[ {number}] {spec}    ALLOW IN    Anywhere"
                    + (f"    # {comment}" if comment else "")
                )
    elif args[0] == "default":
        model.setdefault("defaults", []).append(" ".join(args[1:]))
        model.setdefault("policy", {})[args[2]] = args[1]
    elif args == ["--force", "enable"]:
        model["active"] = True
        if model.get("reorder_on_enable"):
            rules.reverse()
    else:
        _ufw_edit(model, args)
    return 0


def iptables(state: dict, args: list[str]) -> int:
    print("\n".join(state["ufw"].get("before_input", BEFORE_INPUT)))
    return 0


def _ufw_edit(model: dict, args: list[str]) -> None:
    """Add, insert or delete a rule, as the measured ufw does."""
    rules = model["rules"]
    verb, words = args[0], args[1:]
    comment = ""
    if "comment" in words:
        at = words.index("comment")
        words, comment = words[:at], words[at + 1]
    if verb == "insert":
        words = words[1:]
    elif verb != "delete":
        words = [verb, *words]
    spec = " ".join(words)
    found = next((i for i, (s, _) in enumerate(rules) if s == spec), None)
    if verb == "delete":
        match = next(
            (
                i
                for i, (s, c) in enumerate(rules)
                if s == spec and (not comment or c == comment)
            ),
            None,
        )
        if match is not None:
            del rules[match]
    elif found is not None:
        if verb != "insert":
            rules[found][1] = comment
    elif verb == "insert":
        rules.insert(0, [spec, comment])
    else:
        rules.append([spec, comment])


# A policy the arm must change in both directions it manages, so a first run sets both.
STOCK_POLICY = {"incoming": "allow", "outgoing": "deny", "routed": "disabled"}
BEFORE_INPUT = [
    "-N ufw-before-input",
    "-A ufw-before-input -i lo -j ACCEPT",
    "-A ufw-before-input -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
    "-A ufw-before-input -j ufw-user-input",
]

HANDLERS = {
    "hostname": hostname,
    "dpkg-query": dpkg_query,
    "dpkg": dpkg,
    "crontab": crontab,
    "systemctl": systemctl,
    "sysctl": sysctl,
    "systemd-tmpfiles": systemd_tmpfiles,
    "locale-gen": locale_gen,
    "sshd": sshd,
    "fail2ban-client": fail2ban_client,
    "squid": squid,
    "rsyslogd": rsyslogd,
    "ufw": ufw,
    "iptables": iptables,
    "udevadm": udevadm,
    **arms.HANDLERS,
}
