"""The n8n check for monitor-bridge.

Reads config as `cfg.X`, queries through its `src` argument
(`bridge.sources.Sources`, which a test replaces with a fake) and keeps the n8n streaks on
`src.state` (`bridge.streaks.State`), which every fake carries zeroed.
"""

from datetime import datetime, timezone

from bridge.config import Config
from bridge.sources import Sources
from bridge.parsing import parse_duration
from bridge.types import as_object
from verdicts.service import (
    n8n_update_streaks,
    n8n_verdict,
)


# checks: each returns (ok, msg)


def check_n8n(
    cfg: Config, src: Sources, now: datetime | None = None
) -> tuple[bool, str]:
    """Consecutive failures of active ("Prod") n8n workflows (streak accumulated across cycles).

    Polls the n8n public API on the internal network (X-N8N-API-KEY header, no Authelia). n8n
    doesn't save successful executions, so the per-workflow failure streak lives in
    src.state.n8n_streaks and is advanced by n8n_update_streaks each cycle; n8n_verdict
    turns it into the page decision. Empty N8N_API_KEY -> disabled (stays up) so it never
    false-pages before the operator sets the key. An unreachable/erroring API raises -> the loop
    renders it down with the error (a dead API surfaces, not silent-green).
    """
    if not cfg.N8N_API_KEY:
        return True, "n8n monitoring disabled (no API key)"
    headers = {"X-N8N-API-KEY": cfg.N8N_API_KEY}
    workflows = as_object(
        src.get_json(
            cfg.N8N_URL + "/api/v1/workflows?active=true&limit=250", headers=headers
        ),
        "n8n workflows",
    )
    executions = as_object(
        src.get_json(
            cfg.N8N_URL + "/api/v1/executions?status=error&limit=100", headers=headers
        ),
        "n8n executions",
    )
    streaks = n8n_update_streaks(
        workflows,
        executions,
        src.state.n8n_streaks,
        now if now is not None else datetime.now(timezone.utc),
        parse_duration(cfg.N8N_FAIL_WINDOW),
    )
    return n8n_verdict(
        streaks, cfg.N8N_CONSECUTIVE_MAX, cfg.N8N_SYSTEMIC_STREAK, cfg.N8N_SYSTEMIC_MAX
    )
