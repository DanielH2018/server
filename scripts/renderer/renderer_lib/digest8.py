"""8-hex-digit digests of JSON values, of a Job's spec and of a ConfigMap's content.

A digest of text that holds a secret differs between the two builds of
`renderer.builders.isolation.run_builder`, so the render refuses a role that hands one.
"""

import hashlib
import json
from collections.abc import Mapping


def digest8(value: object) -> str:
    """The first 8 hex digits of the SHA-256 of `value` as sorted-key compact JSON.

    A Job that must run again whenever a workload changes puts this digest of the workload's
    documents in its spec. The digest reads the objects, so the layout of the text they are
    written as renames no Job.

    Raises:
        TypeError: `value` holds a `SecretRef`, which a digest must not reveal.
    """
    text = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def job_spec_digest8(job: Mapping) -> str:
    """The `digest8` of a Job's `spec`.

    Every Job Flux applies ends its name in `-<this>`
    (`docs/deploy/flux-deploy-plane.md`, *The Job census*). A Job's pod template is immutable, so a spec change must also change the name,
    and the name is left out of what is hashed. The Job census in
    `scripts/renderer/tests/manifests/test_renderer_job_census.py` checks each name against it, so the
    first renderer kind that names a Job (D5.2a's snapshot) names it with this too.
    """
    return digest8(job.get("spec"))


def configmap_digest8(configmap: Mapping) -> str:
    """The `digest8` of a ConfigMap's `data` and `binaryData`.

    A Job's script ConfigMap ends its name in `-<this>`, and the Job's spec names the
    ConfigMap, so `job_spec_digest8` covers the script and a script fix renames the Job (D5,
    *Script delivery*).
    """
    return digest8({k: configmap.get(k) or {} for k in ("data", "binaryData")})
