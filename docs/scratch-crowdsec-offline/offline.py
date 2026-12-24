"""Throwaway: the roles' own rendered pods in kind, with the internet cut."""

import datetime
import json
import pathlib
import re
import subprocess
import sys
import threading
import time

import yaml

HERE = pathlib.Path(__file__).parent
BUNDLE = pathlib.Path(sys.argv[1])
NS = "homelab"
NODE = "scratch-control-plane"
UPSTREAM = (HERE / "upstream-image").read_text().strip()
T0 = time.monotonic()
RESULTS = []
STATE = {"python": "", "corefile": ""}
SERVE = (
    "import signal,os,http.server as h;signal.signal(15,lambda *a:os._exit(0));"
    "h.ThreadingHTTPServer(('',8080),h.SimpleHTTPRequestHandler).serve_forever()"
)
FETCH = """
import http.client,ssl,sys
c=ssl._create_unverified_context()
def go(host,path,vhost,tls):
    try:
        k=http.client.HTTPSConnection(host,443,timeout=8,context=c) if tls else http.client.HTTPConnection(host,timeout=8)
        k.request('GET',path,headers={'Host':vhost,'User-Agent':'Mozilla/5.0'})
        r=k.getresponse(); b=r.read().decode(errors='replace'); return r.status,b
    except Exception as e: return 0,type(e).__name__
s,b=go(sys.argv[1],sys.argv[2],sys.argv[3],sys.argv[4]=='1')
print(s); print(b)
"""
# The virtual-patching collection's first rule refuses a request for this file.
WAF_PATH = "/.env"


def say(text):
    print(f"[{time.monotonic() - T0:6.0f}s] {text}", flush=True)


def sh(*args, stdin=None, check=True, timeout=900):
    done = subprocess.run(
        args, input=stdin, text=True, capture_output=True, timeout=timeout
    )
    if check and done.returncode:
        raise SystemExit(f"{args[:8]} rc={done.returncode}: {done.stderr[-1500:]}")
    return done.stdout if check else done.stdout + done.stderr


def k(*args, **more):
    return sh("kubectl", "-n", NS, *args, **more)


def pod(app):
    items = json.loads(k("get", "pods", "-l", f"app={app}", "-o", "json"))["items"]
    live = [p for p in items if not p["metadata"].get("deletionTimestamp")]
    return live[-1] if live else None


def ex(app, container, *command):
    found = pod(app)
    if not found:
        return ""
    name = found["metadata"]["name"]
    return k("exec", name, "-c", container, "--", *command, check=False)


def fetch(client, host, path, vhost="x", tls=False):
    out = ex(
        client, "web", "python3", "-c", FETCH, host, path, vhost, "1" if tls else "0"
    )
    first, _, body = out.partition("\n")
    return (int(first) if first.isdigit() else -1), body


def documents(tag):
    for path in sorted((BUNDLE / "cluster" / tag).rglob("*.y*ml")):
        if path.name == "kustomization.yaml":
            continue
        for doc in yaml.safe_load_all(path.read_text()):
            if doc:
                yield doc


def built_ref():
    """The rendered name of the built image."""
    text = (BUNDLE / "cluster/crowdsec/deployment.yaml").read_text()
    return re.search(r"ghcr\.io/danielh2018/crowdsec:\S+", text)[0]


def web(name):
    return {
        "name": name,
        "image": "PYTHON",
        "command": ["python3", "-c", SERVE],
        "volumeMounts": [],
    }


def tailored(tag, doc):
    kind, name = doc["kind"], doc["metadata"]["name"]
    if kind in ("CronJob", "Job", "NetworkPolicy"):
        return None
    if kind == "Service":
        doc["spec"].pop("externalIPs", None)
        doc["metadata"].pop("annotations", None)
    if kind == "IngressRoute":
        # No certResolver: the edge must not ask Let's Encrypt for anything here.
        options = (doc["spec"].get("tls") or {}).get("options")
        doc["spec"]["tls"] = {"options": options} if options else {}
    if tag == "crowdsec" and kind == "Deployment":
        for init in doc["spec"]["template"]["spec"]["initContainers"]:
            if init["name"] == "lapi-register":
                init["command"][-1] = init["command"][-1].replace(
                    "k8s-node-agent-daniel-box", f"k8s-node-agent-{NODE}"
                )
    if tag == "authelia":
        if name == "authelia" and kind == "Deployment":
            spec = doc["spec"]["template"]["spec"]
            agent = next(c for c in spec["containers"] if c["name"] == "crowdsec-agent")
            stand_in = web("web")
            stand_in["volumeMounts"] = [
                {"name": "authelia-logs", "mountPath": "/var/log/authelia"}
            ]
            spec["containers"] = [stand_in, agent]
            spec["initContainers"] = [
                c for c in spec["initContainers"] if c["name"].startswith("crowdsec-")
            ]
            spec["volumes"] = [
                v
                for v in spec["volumes"]
                if v["name"].startswith("crowdsec-") or v["name"] == "authelia-logs"
            ]
        elif not (kind == "Secret" and name == "authelia-crowdsec"):
            return None
    return doc


def apply(docs):
    text = "\n---\n".join(json.dumps(d) for d in docs)
    sh("kubectl", "apply", "--server-side", "--force-conflicts", "-f", "-", stdin=text)


def helper(name):
    labels = {"app": name}
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": name, "namespace": NS},
        "spec": {
            "selector": {"matchLabels": labels},
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "containers": [web("web")],
                    "terminationGracePeriodSeconds": 1,
                },
            },
        },
    }


def full_name(image):
    if "/" not in image:
        return f"docker.io/library/{image}"
    return image if "." in image.split("/")[0] else f"docker.io/{image}"


def setup():
    ref = built_ref()
    context = BUNDLE / "images/crowdsec"
    old = pathlib.Path("/tmp/old-context")
    sh("cp", "-r", str(context), str(old))
    text = (old / "Dockerfile").read_text()
    config = "/staging/etc/crowdsec/config.yaml"
    pin = f"RUN yq -i '.cscli.hub_branch = \"v1.8.2\"' {config}\n"
    text = re.sub(r"^RUN", lambda m: pin + "RUN", text, count=1, flags=re.M)
    text += f"RUN yq -i 'del(.cscli.hub_branch)' {config}\n"
    # cscli checks a data file again once it is a week old.
    text += "RUN find /staging -type f -exec touch -d '2026-10-25 00:00:00' {} +\n"
    (old / "Dockerfile").write_text(text)
    say(f"building {context} as it is, then with the older hub branch as {ref}")
    sh("docker", "build", "-t", "fresh", str(context))
    sh("docker", "build", "-t", ref, str(old))
    print(sh("docker", "images", check=False))
    sh("kind", "load", "docker-image", ref, "--name", "scratch")
    say("image loaded")

    label = "kubernetes.io/hostname=daniel-box"
    sh("kubectl", "label", "node", NODE, label, "--overwrite")
    for ns in (NS, "observability"):
        sh("kubectl", "create", "namespace", ns)
    storage = {
        "apiVersion": "storage.k8s.io/v1",
        "kind": "StorageClass",
        "metadata": {"name": "longhorn"},
        "provisioner": "rancher.io/local-path",
        "volumeBindingMode": "WaitForFirstConsumer",
    }
    apply([storage])
    apply([d for d in documents("cluster-base") if d["kind"] == "PriorityClass"])
    apply(documents("traefik-crds"))
    time.sleep(5)

    docs = []
    for tag in ("crowdsec", "traefik", "authelia"):
        kept = [tailored(tag, doc) for doc in documents(tag)]
        docs += [doc for doc in kept if doc]
    docs += [helper(n) for n in ("good", "bad", "backend")]
    text = json.dumps(docs)
    images = set(re.findall(r'"image": "([^"]+)"', text)) - {ref, "PYTHON"}
    python = next(i for i in images if i.startswith("python:"))
    docs = json.loads(text.replace('"image": "PYTHON"', f'"image": "{python}"'))
    for image in sorted(images):
        sh("docker", "exec", NODE, "crictl", "pull", full_name(image))
    say(f"node holds {sorted(images)}")
    sh("docker", "exec", NODE, "sh", "-c", "touch /var/log/auth.log")
    backend = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "backend", "namespace": NS},
        "spec": {"selector": {"app": "backend"}, "ports": [{"port": 8080}]},
    }
    rule = {
        "kind": "Rule",
        "match": "Host(`app.scratch`)",
        "services": [{"name": "backend", "port": 8080}],
    }
    route = {
        "apiVersion": "traefik.io/v1alpha1",
        "kind": "IngressRoute",
        "metadata": {"name": "scratch", "namespace": NS},
        "spec": {"entryPoints": ["https"], "tls": {}, "routes": [rule]},
    }
    apply([*docs, backend, route])


def cut(on):
    config = json.loads(sh("docker", "network", "inspect", "kind"))[0]["IPAM"]["Config"]
    net = next(c["Subnet"] for c in config if "." in c["Subnet"])
    rule = ["DOCKER-USER", "-s", net, "!", "-d", net, "-j", "DROP"]
    sh("sudo", "iptables", "-I" if on else "-D", *rule)


def dns(on):
    config = json.loads(
        sh("kubectl", "-n", "kube-system", "get", "cm", "coredns", "-o", "json")
    )
    text = config["data"]["Corefile"]
    if on:
        text = STATE["corefile"]
    else:
        STATE["corefile"] = text
        # A closed port: an outside name answers SERVFAIL and a cluster name still resolves.
        dead = "    forward . 127.0.0.1:9"
        text = re.sub(r"    forward \. [^{]*\{[^}]*\}", dead, text)
        assert dead in text, text
    meta = {"name": "coredns", "namespace": "kube-system"}
    apply(
        [
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": meta,
                "data": {"Corefile": text},
            }
        ]
    )
    sh("kubectl", "-n", "kube-system", "rollout", "restart", "deploy/coredns")
    sh("kubectl", "-n", "kube-system", "rollout", "status", "deploy/coredns")


def reach():
    code = (
        "for u in https://version.crowdsec.net/latest https://api.crowdsec.net/"
        " https://hub-data.crowdsec.net/ https://cdn-hub.crowdsec.net/"
        " https://plugins.traefik.io/; do s=$(date +%s);"
        " o=$(wget -T 8 -q -O /dev/null $u 2>&1 | head -n1);"
        ' echo "$u [$o] $(( $(date +%s)-s ))s"; done'
    )
    print(ex("good", "web", "sh", "-c", code))
    print(
        "crowdsec resolves to",
        ex("good", "web", "nslookup", "crowdsec.homelab.svc.cluster.local")[-90:],
    )


APPS = {
    "crowdsec": "engine",
    "traefik": "traefik reader",
    "authelia": "authelia reader",
    "crowdsec-node-agent": "node reader",
}


def agent_of(app):
    return "crowdsec" if app == "crowdsec" else "crowdsec-agent"


def metrics(app):
    found = pod(app)
    ip = found and found["status"].get("podIP")
    return fetch("good", f"{ip}:6060", "/metrics") if ip else (0, "")


def hits(app):
    rows = re.findall(
        r"^cs_parser_hits_ok_total\{[^\n]*\} (\S+)$", metrics(app)[1], re.M
    )
    return sum(float(row) for row in rows)


def write_lines(app):
    now = datetime.datetime.now(datetime.UTC)
    if app == "traefik":
        for _ in range(3):
            fetch("good", "traefik", "/", "app.scratch", tls=True)
    elif app == "authelia":
        line = {
            "level": "error",
            "method": "POST",
            "path": "/api/firstfactor",
            "msg": "Unsuccessful 1FA authentication attempt by user 'madeup'",
            "remote_ip": "203.0.113.7",
            "time": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        text = (json.dumps(line) + "\n") * 3
        code = f"open('/var/log/authelia/authelia.log','a').write({text!r})"
        ex("authelia", "web", "python3", "-c", code)
    else:
        line = (
            f"{now:%b %d %H:%M:%S} scratch sshd[1]: Failed password for root"
            " from 203.0.113.7 port 22 ssh2\n"
        )
        append = "cat >> /var/log/auth.log"
        sh("docker", "exec", "-i", NODE, "sh", "-c", append, stdin=line * 3)


def item_versions(text):
    try:
        data = json.JSONDecoder().raw_decode(text[text.index("{") :])[0]
    except ValueError:
        return {}
    return {
        f"{kind}/{i['name']}": i.get("local_version", "")
        for kind, items in data.items()
        for i in items or []
        if not i["name"].startswith("local/")
    }


def rules(app):
    return item_versions(ex(app, agent_of(app), "cscli", "hub", "list", "-o", "json"))


def restarts(app):
    return {
        c["name"]: c["restartCount"]
        for c in (pod(app)["status"].get("containerStatuses") or [])
        if c["restartCount"]
    }


def peak(app):
    out = ex(app, agent_of(app), "cat", "/sys/fs/cgroup/memory.peak").strip()
    return int(out) // 2**20 if out.isdigit() else out[:80]


def agent_log(app, tail="-1"):
    found = pod(app)
    if not found:
        return ""
    name = found["metadata"]["name"]
    return k("logs", name, "-c", agent_of(app), f"--tail={tail}", check=False)


def ready(app):
    found = pod(app)
    return bool(found) and any(
        c["type"] == "Ready" and c["status"] == "True"
        for c in found["status"].get("conditions", [])
    )


def wait_all(cap=420):
    begin = time.monotonic()
    took = {}
    while len(took) < len(APPS) and time.monotonic() - begin < cap:
        for app in APPS:
            if app not in took and metrics(app)[0] == 200 and ready(app):
                took[app] = round(time.monotonic() - begin)
        time.sleep(1)
    return took


def grade(phase, took):
    time.sleep(8)
    for app, name in APPS.items():
        row = {"phase": phase, "part": name, "up_s": took.get(app, "never")}
        if app not in took:
            print(f"--- {name} log\n{agent_log(app, '40')}")
            print(k("describe", "pod", "-l", f"app={app}", check=False)[-2500:])
            RESULTS.append(row)
            continue
        if app == "crowdsec":
            status = ex(app, "crowdsec", "cscli", "lapi", "status")
            size = "wc -c </etc/crowdsec/online_api_credentials.yaml"
            row["health"] = fetch("good", "crowdsec:8080", "/health")[0]
            row["lapi_status"] = "successfully" in status
            row["capi_joined"] = ex(app, "crowdsec", "sh", "-c", size).strip() != "0"
        else:
            before = hits(app)
            write_lines(app)
            for _ in range(15):
                time.sleep(2)
                if hits(app) > before:
                    break
            row["parsed"] = hits(app) - before
        log = agent_log(app)
        broken = re.findall(r'level=(?:error|fatal) msg="([^"]*)', log)
        row |= {
            "scenarios": re.findall(r"Loaded (\d+) scenarios", log)[-1:],
            "inband": re.findall(r"Loaded (\d+) inband", log)[-1:],
            "items": len(rules(app)),
            "restarts": restarts(app),
            "in_place_restarts": log.count("starting it again"),
            "peak_MiB": peak(app),
            "errors": sorted({m[:110] for m in broken})[:5],
        }
        RESULTS.append(row)
        say(json.dumps(row))


def edge(phase):
    check = "/.well-known/traefik-edge-selfcheck"
    row = {
        "phase": phase,
        "part": "edge",
        "good": fetch("good", "traefik", "/", "app.scratch", tls=True)[0],
        "banned": fetch("bad", "traefik", "/", "app.scratch", tls=True)[0],
        "appsec": fetch("good", "traefik", WAF_PATH, "app.scratch", tls=True)[0],
        "selfcheck": fetch("good", "traefik", check, "x", tls=True)[0],
        "traefik_ready": ready("traefik"),
        "restarts": restarts("traefik"),
    }
    RESULTS.append(row)
    say(json.dumps(row))


def ban():
    ip = pod("bad")["status"]["podIP"]
    add = ["decisions", "add", "--duration", "4h", "--ip", ip]
    print(ex("crowdsec", "crowdsec", "cscli", *add)[-200:])


def replace_pods(*, fresh_db=False):
    if fresh_db:
        k("scale", "deploy/crowdsec", "--replicas=0")
        k("wait", "--for=delete", "pod", "-l", "app=crowdsec", "--timeout=90s")
        claim = json.loads(k("get", "pvc", "crowdsec-db", "-o", "json"))["spec"]
        k("delete", "pvc", "crowdsec-db")
        keys = ("accessModes", "resources", "storageClassName")
        new = {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": {"name": "crowdsec-db", "namespace": NS},
            "spec": {key: claim[key] for key in keys},
        }
        apply([new])
        k("scale", "deploy/crowdsec", "--replicas=1")
    for app in APPS:
        if not (fresh_db and app == "crowdsec"):
            k("delete", "pod", "-l", f"app={app}", "--wait=false")
    time.sleep(3)


def restart_containers():
    for app in APPS:
        print(app, ex(app, agent_of(app), "sh", "-c", "kill $(pidof crowdsec)"))
    time.sleep(35)


class Watch(threading.Thread):
    """Samples the edge and the LAPI about once a second."""

    def __init__(self):
        super().__init__(daemon=True)
        self.rows, self.go = [], True

    def run(self):
        while self.go:
            route = fetch("good", "traefik", "/", "app.scratch", tls=True)[0]
            lapi = fetch("good", "crowdsec:8080", "/health")[0]
            self.rows.append((round(time.monotonic() - T0), route, lapi))
            time.sleep(0.3)

    def report(self):
        self.go = False
        self.join()
        changes = [
            row
            for i, row in enumerate(self.rows)
            if not i or row[1:] != self.rows[i - 1][1:]
        ]
        row = {
            "phase": "return of the internet",
            "part": "watch",
            "samples": len(self.rows),
            "changes [t, edge, lapi]": changes,
        }
        RESULTS.append(row)
        say(json.dumps(row))


def upstream_today():
    collections = "crowdsecurity/linux crowdsecurity/traefik LePresidente/authelia crowdsecurity/http-cve crowdsecurity/whitelist-good-actors crowdsecurity/appsec-virtual-patching crowdsecurity/appsec-generic-rules"
    script = (
        "cp -a /staging/etc/crowdsec /etc/crowdsec; mkdir -p /var/lib/crowdsec/data;"
        "(cscli hub update; cscli hub upgrade;"
        f" cscli collections install {collections};"
        " cscli parsers install crowdsecurity/docker-logs crowdsecurity/cri-logs)"
        " >/dev/null 2>&1; cscli hub list -o json"
    )
    return item_versions(
        sh("docker", "run", "--rm", "--entrypoint=/bin/sh", UPSTREAM, "-c", script)
    )


def compare(phase, today):
    mine = rules("crowdsec")
    differ = {
        n: (today.get(n), mine.get(n))
        for n in sorted(today | mine)
        if today.get(n) != mine.get(n)
    }
    row = {
        "phase": phase,
        "part": "engine's items against upstream today",
        "upstream": len(today),
        "differ": len(differ),
        "first": dict(list(differ.items())[:4]),
    }
    RESULTS.append(row)
    say(json.dumps(row))


def dropped(today):
    say("B. every packet out dropped, names still resolve; all pods replaced")
    reach()
    replace_pods()
    grade("dropped, new pods, kept volume", wait_all())
    compare("dropped, new pods, kept volume", today)
    ban()
    time.sleep(75)
    edge("dropped, ban added")
    begin = time.monotonic()
    while time.monotonic() - begin < 11 * 60:
        time.sleep(150)
        edge(f"dropped, {round((time.monotonic() - begin) / 60)} min after the ban")

    say("C. containers restarted, still dropped")
    restart_containers()
    grade("dropped, container restart", wait_all())
    edge("dropped, container restart")


def main():
    setup()
    today = upstream_today()
    say("A. online, first pods")
    grade("online, first start", wait_all())
    edge("online, first start")
    compare("online, first start", today)
    print(k("logs", "deploy/crowdsec", "-c", "lapi-register", check=False)[-600:])
    print(k("logs", "deploy/traefik", "-c", "traefik", check=False)[:1500])

    cut(True)
    say("A2. containers of the joined pods restarted, every packet out dropped")
    restart_containers()
    grade("dropped, joined pods, container restart", wait_all())
    edge("dropped, joined pods, container restart")
    if "--no-dns-only" not in sys.argv:
        dropped(today)

    say("D. no DNS either; pods replaced on an empty database")
    dns(False)
    reach()
    replace_pods(fresh_db=True)
    grade("no DNS, new pods, empty volume", wait_all())
    ban()
    time.sleep(75)
    edge("no DNS, ban added")
    restart_containers()
    grade("no DNS, container restart", wait_all())
    compare("no DNS", today)

    say("E. the internet returns, no pod touched")
    watch = Watch()
    watch.start()
    cut(False)
    dns(True)
    begin = time.monotonic()
    done = {}
    while len(done) < len(APPS) and time.monotonic() - begin < 420:
        for app in APPS:
            if app not in done and "Reload is finished" in agent_log(app):
                done[app] = round(time.monotonic() - begin)
        time.sleep(3)
    say(f"reloaded after {done}")
    time.sleep(20)
    watch.report()
    grade("back online", done)
    edge("back online")
    compare("back online", today)
    for app in APPS:
        print(f"--- {app}")
        for line in agent_log(app).splitlines():
            if re.search(r"crowdsec_start|CAPI|blocklist|Reload|SIGHUP|Error", line):
                print("  ", line[:260])


try:
    main()
finally:
    print("\nRESULTS")
    for result in RESULTS:
        print(json.dumps(result))
