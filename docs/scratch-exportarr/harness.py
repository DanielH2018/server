"""Scratch: run the rendered exportarr sidecar on kind beside a stand-in for its *arr app."""

import base64
import copy
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "scripts")]
from _k8s_render import rendered_role_docs  # noqa: E402
from lib.estate import shared_vars  # noqa: E402

NS = "homelab"
WEB = """
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{}' if 'queue' in self.path or 'status' in self.path or 'wanted' in self.path or 'history' in self.path else b'[]'
        self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(('', 8989), H).serve_forever()
"""


def kubectl(*args, stdin=None, check=True):
    done = subprocess.run(
        ["kubectl", *args], input=stdin, capture_output=True, text=True
    )
    if check and done.returncode:
        sys.exit(f"kubectl {args}: {done.stderr}")
    return done.stdout


[deployment] = [
    d
    for _, _, d in rendered_role_docs("sonarr")
    if d["kind"] == "Deployment" and d["metadata"]["name"] == "sonarr"
]
spec = deployment["spec"]["template"]["spec"]
[rendered] = [c for c in spec["containers"] if c["name"] == "exportarr"]
volumes = [v for v in spec["volumes"] if "image" in v]
image = shared_vars()["k8s_exportarr_image"]


def upstream(sidecar):
    """The same sidecar as the kubelet restarted it: exportarr's own image, no shell loop."""
    old = copy.deepcopy(sidecar)
    old["image"] = image
    for key in ("command", "volumeMounts"):
        old.pop(key)
    return old


# (pod, API key, sidecar)
CASES = [
    ("good-key-loop", "a" * 32, rendered),
    ("bad-key-loop", "a" * 32 + "\n", rendered),
    ("bad-key-kubelet", "a" * 32 + "\n", upstream(rendered)),
]
kubectl("create", "namespace", NS)
for name, key, sidecar in CASES:
    sidecar = copy.deepcopy(sidecar)
    for env in sidecar["env"]:
        if "valueFrom" in env:
            env["valueFrom"]["secretKeyRef"]["name"] = name
    docs = [
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": name, "namespace": NS},
            "data": {"api_key": base64.b64encode(key.encode()).decode()},
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": name, "namespace": NS},
            "spec": {"selector": {"app": name}, "ports": [{"port": 8989}]},
        },
        {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {"name": name, "namespace": NS, "labels": {"app": name}},
            "spec": {
                "terminationGracePeriodSeconds": 30,
                "containers": [
                    {
                        "name": "web",
                        "image": shared_vars()["k8s_python_image"],
                        "command": ["python3", "-c", WEB],
                        "readinessProbe": {
                            "httpGet": {"path": "/", "port": 8989},
                            "periodSeconds": 2,
                        },
                    },
                    sidecar,
                ],
                "volumes": volumes,
            },
        },
    ]
    for doc in docs:
        kubectl("apply", "-f", "-", stdin=json.dumps(doc))

time.sleep(45)
samples = {name: [] for name, _, _ in CASES}
for _ in range(120):
    pods = json.loads(kubectl("get", "pods", "-n", NS, "-o", "json"))["items"]
    slices = json.loads(kubectl("get", "endpointslices", "-n", NS, "-o", "json"))[
        "items"
    ]
    for pod in pods:
        name = pod["metadata"]["name"]
        ready = any(
            c["type"] == "Ready" and c["status"] == "True"
            for c in pod["status"]["conditions"]
        )
        served = any(
            e["conditions"].get("ready")
            for s in slices
            if s["metadata"]["labels"]["kubernetes.io/service-name"] == name
            for e in s.get("endpoints") or []
        )
        samples[name].append((ready, served))
    time.sleep(2)
for name, rows in samples.items():
    pod = json.loads(kubectl("get", "pod", name, "-n", NS, "-o", "json"))
    [status] = [
        c for c in pod["status"]["containerStatuses"] if c["name"] == "exportarr"
    ]
    print(
        f"RESULT {name}: ready {sum(r for r, _ in rows)}/{len(rows)}, "
        f"endpoint {sum(s for _, s in rows)}/{len(rows)}, restarts {status['restartCount']}, "
        f"imageID {status['imageID']}"
    )
    print(kubectl("logs", name, "-c", "exportarr", "-n", NS, "--tail=8", check=False))
    if name == "good-key-loop":
        fetch = (
            "import urllib.request as u; "
            "b=lambda p: u.urlopen(f'http://localhost:9707/{p}').read().decode(); "
            "print(b('healthz'))\n"
            "try: print(b('metrics')[:400])\n"
            "except Exception as e: print('SCRAPE', repr(e))"
        )
        print(
            "RESULT healthz, then a scrape against a queue answer with no pageSize:",
            kubectl(
                "exec",
                name,
                "-c",
                "web",
                "-n",
                NS,
                "--",
                "python3",
                "-c",
                fetch,
                check=False,
            ),
        )
        time.sleep(3)
        print(
            kubectl("logs", name, "-c", "exportarr", "-n", NS, "--tail=14", check=False)
        )
        time.sleep(35)
        after = json.loads(kubectl("get", "pod", name, "-n", NS, "-o", "json"))
        print(
            "RESULT after the panic:",
            [
                (c["name"], c["ready"], c["restartCount"])
                for c in after["status"]["containerStatuses"]
            ],
        )
        print(
            "RESULT healthz again:",
            kubectl(
                "exec",
                name,
                "-c",
                "web",
                "-n",
                NS,
                "--",
                "python3",
                "-c",
                "import urllib.request as u; print(u.urlopen('http://localhost:9707/healthz').read())",
                check=False,
            ),
        )
    begin = time.monotonic()
    kubectl("delete", "pod", name, "-n", NS, "--wait=true")
    print(f"RESULT {name}: gone in {time.monotonic() - begin:.1f}s")
