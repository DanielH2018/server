"""The app-facing half of monitor-bridge's configuration.

n8n, the dotfiles Mac test, the two exporters and the weekly reboot's schedule.

Field justifications sit beside the declarations, env var names beside the reads, and the values
in `templates/config/env.yaml.j2`.
Composed into `Config` by `bridge/config.py`; imports nothing from it.
"""

from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ServiceConfig:
    """n8n, the dotfiles Mac test, the exporters and the weekly reboot."""

    N8N_URL: str
    N8N_API_KEY: str = field(repr=False)
    N8N_FAIL_WINDOW: str
    N8N_CONSECUTIVE_MAX: int
    N8N_SYSTEMIC_STREAK: int
    N8N_SYSTEMIC_MAX: int
    DEPLOY_PIPELINE_GITHUB_TOKEN: str = field(repr=False)
    DEPLOY_PIPELINE_PORT: int
    DOTFILES_MAC_TEST_MAX_WAIT_S: float
    CHECK_EXPORTER_PORT: int
    WEEKLY_REBOOT_MINUTE: int
    WEEKLY_REBOOT_HOUR: int
    WEEKLY_REBOOT_WEEKDAY: int
    WEEKLY_REBOOT_SHUTDOWN_DELAY_MIN: int
    WEEKLY_REBOOT_MUTE_RECOVERY_MIN: int


def service_config(
    _env: Callable[..., str],
    _int: Callable[..., int],
    _num: Callable[..., float],
) -> ServiceConfig:
    """The app fields, read through the parsers `load_config` built over its environment."""
    return ServiceConfig(
        N8N_URL=_env("N8N_URL").rstrip("/"),
        N8N_API_KEY=_env("N8N_API_KEY"),
        # n8n hides successful executions, so the per-workflow failure streak accumulates across
        # cycles in src.state.n8n_streaks: it advances once per new error and resets when the latest
        # error ages past N8N_FAIL_WINDOW.
        N8N_FAIL_WINDOW=_env("N8N_FAIL_WINDOW"),
        N8N_CONSECUTIVE_MAX=_int("N8N_CONSECUTIVE_MAX"),
        # If N8N_SYSTEMIC_MAX or more workflows each fail N8N_SYSTEMIC_STREAK times, page once for
        # n8n itself instead of per workflow.
        N8N_SYSTEMIC_STREAK=_int("N8N_SYSTEMIC_STREAK"),
        N8N_SYSTEMIC_MAX=_int("N8N_SYSTEMIC_MAX"),
        # The token is read-only, so the env-secret carries it. Empty disables reads: the listener
        # still serves with no series, and DeployPipelineExporterAbsent pages.
        DEPLOY_PIPELINE_GITHUB_TOKEN=_env("DEPLOY_PIPELINE_GITHUB_TOKEN"),
        DEPLOY_PIPELINE_PORT=_int("DEPLOY_PIPELINE_PORT"),
        DOTFILES_MAC_TEST_MAX_WAIT_S=_num("DOTFILES_MAC_TEST_MAX_WAIT_S"),
        CHECK_EXPORTER_PORT=_int("CHECK_EXPORTER_PORT"),
        # Weekday 0 = Sunday, in UTC; the exporter derives homelab_deploy_reboot_window_active from
        # these.
        WEEKLY_REBOOT_MINUTE=_int("WEEKLY_REBOOT_MINUTE"),
        WEEKLY_REBOOT_HOUR=_int("WEEKLY_REBOOT_HOUR"),
        WEEKLY_REBOOT_WEEKDAY=_int("WEEKLY_REBOOT_WEEKDAY"),
        WEEKLY_REBOOT_SHUTDOWN_DELAY_MIN=_int("WEEKLY_REBOOT_SHUTDOWN_DELAY_MIN"),
        WEEKLY_REBOOT_MUTE_RECOVERY_MIN=_int("WEEKLY_REBOOT_MUTE_RECOVERY_MIN"),
    )
