"""The stub commands of reconcile's users and lines arms: getent, usermod, sysusers.

`_reconcile_stub.py` merges `HANDLERS` into its own and documents the rest of the state. These
keys are the ones the two arms read:

    users: {name: uid}. The accounts `getent passwd` knows.
    gids: {name: gid}. A primary gid `getent passwd` reports instead of the uid.
    group_gids: {name: gid}. The gid `getent group` reports for the user's own group, when it
        differs from the passwd gid.
    sysusers: {"creates": {name: uid}, "fail": bool}. What `systemd-sysusers` adds, when it does
        not fail. A name already in `users` keeps its uid, as sysusers leaves an existing user alone.
    expired: names `usermod --expiredate 1` was run for and no `--expiredate ''` has cleared.
        "fail_usermod": true makes `usermod` exit 1.
    conffiles: {package: [path, ...]}. What `dpkg-query -W -f '${Conffiles}'` lists; a path also in
        `obsolete` carries dpkg's `obsolete` flag, and "dpkg-query -W" in `fail` makes the
        listing exit 2. `owned`
        in `_reconcile_stub.py` names the paths `dpkg -S` reports as owned by `some-package`.
"""

import sys

NOT_FOUND = 2


def getent(state: dict, args: list[str]) -> int:
    name = args[1]
    if name not in state.get("users", {}):
        return NOT_FOUND
    uid = state["users"][name]
    gid = state.get("gids", {}).get(name, uid)
    if args[0] == "group":
        print(f"{name}:x:{state.get('group_gids', {}).get(name, gid)}:")
    else:
        print(f"{name}:x:{uid}:{gid}::/home/{name}:/bin/sh")
    return 0


def usermod(state: dict, args: list[str]) -> int:
    if state.get("fail_usermod"):
        print("usermod: stub refuses", file=sys.stderr)
        return 1
    expired = state.setdefault("expired", [])
    if args[1]:
        expired.append(args[-1])
    else:
        expired.remove(args[-1])
    return 0


def systemd_sysusers(state: dict, args: list[str]) -> int:
    model = state.get("sysusers", {})
    if model.get("fail"):
        print("systemd-sysusers: stub fails", file=sys.stderr)
        return 1
    for name, uid in model.get("creates", {}).items():
        state.setdefault("users", {}).setdefault(name, uid)
    return 0


def conffiles(state: dict, package: str) -> int:
    if "dpkg-query -W" in state["fail"]:
        print("dpkg-query: error: the database is locked", file=sys.stderr)
        return 2
    for path in state.get("conffiles", {}).get(package, []):
        flag = " obsolete" if path in state.get("obsolete", []) else ""
        print(f" {path} 0123456789abcdef0123456789abcdef{flag}")
    return 0


HANDLERS = {
    "getent": getent,
    "usermod": usermod,
    "systemd-sysusers": systemd_sysusers,
}
