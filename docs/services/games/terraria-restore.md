# Restoring Terraria

The Terraria server is retired, since 2026-12-03 (commit `0b7f2098d`). This page is the checklist
to bring it back. The one hard condition is a test: the server image must not crash when a
connection opens and drops.

Do not use `VANILLA_VERSION 1458+` as that condition, although an older checklist on
[issue #822](https://github.com/DanielH2018/server/issues/822) does. The pinned
`beardedio/terraria:vanilla-latest` image sets no `VANILLA_VERSION`, and 1.4.5.8 still crashes.

## Why a restore is gated

Terraria 1.4.5.7 and 1.4.5.8 crash when a TCP connection opens and drops without a handshake.
On 2026-11-28, 1.4.5.8 crashed 32 times in 300 connects, against 21 in 200 on the 1.4.5.7 control
([issue #10694](https://github.com/DanielH2018/server/issues/10694)). Each crash is the same unhandled
exception on the server loop thread:

```text
System.ObjectDisposedException: Cannot access a disposed object.
Object name: 'System.Net.Sockets.NetworkStream'.
  at System.Net.Sockets.NetworkStream.get_DataAvailable ()
  at Terraria.Net.Sockets.DebugNetworkStream.get_HasBufferedData ()
  at Terraria.Net.Sockets.TcpSocket.Terraria.Net.Sockets.ISocket.IsConnected ()
  at Terraria.RemoteClient.IsConnected ()
  at Terraria.Netplay.UpdateConnectedClients ()
  at Terraria.Netplay.ServerLoop ()
```

A TCP port monitor, a `tcp_connect` probe and netpol-baseline's `expect: open` leg each
open and drop a connection, so each one starts the crash loop on the live world. The Deployment's
liveness probe reads `/proc/net/tcp` and opens no connection, so it is safe.

## The candidate condition

An image is a candidate when the repro below, run against that image, produces zero crashes in
200 connects. Nothing else makes an image a candidate:

- A version number is not the condition. 1.4.5.8 is "past 1.4.5.7" and crashes at the same rate.
- An image label is not the condition. The image sets no `VANILLA_VERSION`.
- An issue's state is not the condition. Issue #10694 closed while 1.4.5.8 still crashed, and
  issue #822 is closed too.

## The checklist

1. **Run the repro against the image the restore pins.** Do this first, because it is the only
   step with a wrong answer that brings back the crash loop.
2. **Revert the retirement**, `git revert 0b7f2098d`, in its own branch. Expect conflicts in many
   files, not only documents. The roles render from Python builders, so the restored Jinja
   manifest templates of `terraria` render nothing. Write the role a `builder.py`, as
   `k8s/roles/valheim/builder.py` does, and port its other changes the same way.
3. **Point every gate the revert brings back at this page.** The revert restores gate texts
   that cite issue #10694's repro or #822's checklist. Rewrite each to cite this page before
   the revert merges:
   - the `terraria` entry's `start_refused` reason and its TODO in `estate/vars.yml`;
   - the header of `k8s/roles/observability/files/rules/extra-probes.yaml`;
   - the comment above `FROM` in `k8s/roles/terraria/templates/Dockerfile.j2`;
   - the `DECIDED:` comment on the terraria row in `k8s/roles/netpol-baseline/defaults/main.yml`;
   - the `start_refused` bullet in `k8s/roles/terraria/CLAUDE.md`;
   - the line on terraria's `start_refused` under *Starting and stopping a game* in
     `docs/deploy/landing/deploy-page.md`;
   - the docstring of `test_terraria_is_absent_while_its_start_is_refused` in
     `tests/k8s/edge/test_netpol_probe_targets.py`.

   This grep lists every such text on the revert branch. The deploy-ui tests' synthetic
   `"issue #822"` reason is test data and stays. One conflict is the Terraria bullet in
   [Game Servers Are Started from the Deploy Page](../../adr/0033-game-server-replicas-are-runtime-state.md).
   Keep the bullet that links this page:

   ```bash
   git grep -n -E '#822\b|10694|restore checklist' -- '*.md' '*.yml' '*.yaml' '*.j2' '*.py' \
       ':!docs/archive' ':!docs/reference' ':!docs/services/games/terraria-restore.md'
   ```
4. **If step 1 produced zero crashes,** drop `start_refused`. Only then add a probe that dials
   :7777, such as the netpol-baseline row or a `tcp_connect` target.
5. **If step 1 produced any crash,** keep `start_refused` and keep every TCP prober off :7777.
   The other route is a pin back to `vanilla-1.4.5.6`, whose world-format caveat is in #822:
   1.4.5.7 saved this world nine times, and an older server may refuse or damage it. Test that
   pin against a restored backup, never the live volume.

The world lived on the `terraria-config` claim. The retirement left that claim and
`terraria-stats-data` behind for the operator to delete with their backups
(`docs/deploy/flux-deploy-plane.md`, *Retiring a flux-owned service*). Check that the claim or a
backup of it still exists before step 2.

## The repro

The repro runs off-cluster, with the server bound to 127.0.0.1 and a throwaway world. It touches
neither the cluster nor `terraria-config`.

1. Pull the image's linux/amd64 layers anonymously from Docker Hub's registry API, and extract them
   into a directory.
2. Make a throwaway world: run the script with `-` as the world and `1` as the connect count. It
   creates a small world in `<workdir>/repro.wld` and exits.
3. Run the script against a copy of that world with 200 connects. From `<rootfs>/vanilla` it runs
   `./TerrariaServer -x64 -port <p> -maxplayers 8 -world <copy>.wld`, with `HOME` set to a scratch
   directory because the image's `run.sh` hardcodes `/root`.
4. Read `crashes` in the summary line it prints last. Zero means the image is a candidate.

Run the script as
`uv run --no-project python -I repro.py <vanilla_dir> <world.wld|-> <workdir> <port> <connects> <interval_s>`:

```python
"""Connect-and-drop repro for DanielH2018/server#822.

Runs an extracted beardedio/terraria server on 127.0.0.1:<port> against a throwaway world,
opens N raw TCP connections that close immediately (what Uptime Kuma's port monitor did),
and counts server exits. A dead server is restarted on the same world copy and the loop
continues, so the result is crashes per N connects.

usage: repro.py <vanilla_dir> <world_template.wld|-> <workdir> <port> <connects> <interval_s>
A world template of "-" makes the server autocreate a small world (used once, to make the
template).
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import time

vanilla, template, work, port, connects, interval = sys.argv[1:7]
port, connects, interval = int(port), int(connects), float(interval)
os.makedirs(work, exist_ok=True)
home = os.path.join(work, "home")
os.makedirs(home, exist_ok=True)
world = os.path.join(work, "repro.wld")
if template != "-":
    shutil.copyfile(template, world)
log_path = os.path.join(work, "server.log")
log = open(log_path, "ab")


def start():
    args = ["./TerrariaServer", "-x64", "-port", str(port), "-maxplayers", "8", "-world", world]
    if template == "-":
        args += ["-autocreate", "1", "-worldname", "repro"]
    env = dict(os.environ, HOME=home)
    p = subprocess.Popen(args, cwd=vanilla, env=env, stdin=subprocess.PIPE, stdout=log,
                         stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.time() + 600
    while time.time() < deadline:
        if p.poll() is not None:
            raise SystemExit(f"server exited during startup rc={p.returncode}")
        try:
            with open("/proc/net/tcp") as f:
                if any(f":{port:04X} 00000000:0000 0A" in line for line in f):
                    return p
        except OSError:
            pass
        time.sleep(1)
    os.killpg(p.pid, 9)
    raise SystemExit("server never listened")


def text():
    with open(log_path, "rb") as f:
        return f.read().decode("utf-8", "replace")


p = start()
print(f"listening pid={p.pid}", flush=True)
if template == "-":
    p.stdin.write(b"exit\n")
    p.stdin.flush()
    p.wait(timeout=300)
    print(f"world created at {world}")
    raise SystemExit(0)

crashes = 0
t0 = time.time()
for i in range(1, connects + 1):
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        s.close()
    except OSError as e:
        print(f"connect {i}: {e}", flush=True)
    time.sleep(interval)
    if p.poll() is not None:
        crashes += 1
        print(f"connect {i}: server exited rc={p.returncode} (crash {crashes})", flush=True)
        p = start()

survived_probe = False
try:
    s = socket.create_connection(("127.0.0.1", port), timeout=5)
    s.close()
    time.sleep(3)
    survived_probe = p.poll() is None
except OSError:
    pass

body = text()
summary = {
    "connects": connects,
    "interval_s": interval,
    "elapsed_s": round(time.time() - t0),
    "crashes": crashes,
    "ObjectDisposedException": body.count("ObjectDisposedException"),
    "HasBufferedData_frames": body.count("get_HasBufferedData"),
    "is_connecting_lines": len(re.findall(r"is connecting", body)),
    "still_accepting_after": survived_probe,
}
print(summary, flush=True)
if p.poll() is None:
    os.killpg(p.pid, 9)
```
