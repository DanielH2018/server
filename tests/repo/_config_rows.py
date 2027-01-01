"""The census rows over the repo's own config, gathered into `CONFIG_ROWS`.

The prek and gitleaks rows and the alert-rule rows are in the two modules imported below.

Each row replaces a test file of its own. A row's `reason` keeps what that file's docstring
said a reader needs before changing the rule. `test_census_rows_text.py` collects `CONFIG_ROWS`.
"""

from _alert_rule_rows import (
    EXPORTER_ABSENT_PAGES_A_MISSING_WINDOW_GAUGE,
    FLUX_NOT_READY_COMMENT_NAMES_THE_SCRAPE_PAGER,
    PROMOTION_STALLED_WAITS_OUT_THE_REBOOT_WINDOW,
)
from _prek_gitleaks_rows import (
    GITLEAKS_MANIFEST_DIGEST_ALLOWLIST,
    GITLEAKS_SECRET_KEY_NAME_ALLOWLIST,
    PREK_REMOTE_HOOKS_PIN_THE_COMMIT_STAGE,
    PREK_REWRITES_BEFORE_IT_READS,
    PREK_UV_ENTRIES_ARE_FROZEN,
)


CONFIG_ROWS = (
    PREK_REMOTE_HOOKS_PIN_THE_COMMIT_STAGE,
    PREK_REWRITES_BEFORE_IT_READS,
    PREK_UV_ENTRIES_ARE_FROZEN,
    GITLEAKS_MANIFEST_DIGEST_ALLOWLIST,
    GITLEAKS_SECRET_KEY_NAME_ALLOWLIST,
    PROMOTION_STALLED_WAITS_OUT_THE_REBOOT_WINDOW,
    EXPORTER_ABSENT_PAGES_A_MISSING_WINDOW_GAUGE,
    FLUX_NOT_READY_COMMENT_NAMES_THE_SCRAPE_PAGER,
)
