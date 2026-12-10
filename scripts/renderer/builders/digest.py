"""The 8-hex digest a builder names a Job by or puts in a Job's spec.

`job.digest_job` names each Job by this digest of its spec, and a role's `verify(ctx)` puts
it, over the role's workload, in a Job's spec. It lives in its own module because
`secret_uses.refused_uses` checks a library module on its own and does not follow a value
into a library shape: a holder of text the caller wrote may be handed to `digest8`, and
`digest8` hashes only its own parameter.
"""

import hashlib
import json

from renderer.builders.secret import plain


def digest8(value: object) -> str:
    """The first 8 hex digits of the SHA-256 of `value` as sorted-key compact JSON.

    A Job that must run again whenever a workload changes puts this digest of the workload's
    documents in its spec. The digest reads the objects, so the layout of the text they are
    written as renames no Job. Of `{"spec": spec}`'s spec it equals
    `renderer.renderer_lib.digest8.job_spec_digest8`, the suffix every Job's name ends in.
    """
    text = json.dumps(plain(value), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:8]
