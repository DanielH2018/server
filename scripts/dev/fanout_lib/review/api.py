"""The review pipeline's public surface: what code outside `fanout_lib/review/` may import.

The package runs a `launch --review` batch: the implementer, the review, the fix round and
the landing (`review.py` has the phases and why). Everything else under this
directory serves `Pipeline` and is private to the package.
The `protected` import-linter contract in `pyproject.toml` refuses a production module outside
it that imports any other module here.
"""

from dev.fanout_lib.review.batch_run import STATE_DIR
from dev.fanout_lib.review.held_hooks import (
    GLOB_PARSER,
    HOOKS_DIR,
    RULES_DIR,
    read_rules,
    rules_text,
)
from dev.fanout_lib.review.review import Pipeline
from dev.fanout_lib.review.review_land import (
    LAND_SH,
    MERGE_CONFLICT,
    PR_CI_RED,
    VERDICT_LINE,
    login,
)
from dev.fanout_lib.review.review_prompts import (
    FINDINGS_SCHEMA,
    anti_patterns,
    review_prompt,
    system_prompt,
)
from dev.fanout_lib.review.review_record import (
    CONFIDENCE_FLOOR,
    RECORD_NAME,
    SAVED_FORMAT,
    actionable,
)

__all__ = [
    "CONFIDENCE_FLOOR",
    "FINDINGS_SCHEMA",
    "GLOB_PARSER",
    "HOOKS_DIR",
    "LAND_SH",
    "MERGE_CONFLICT",
    "PR_CI_RED",
    "RECORD_NAME",
    "RULES_DIR",
    "SAVED_FORMAT",
    "STATE_DIR",
    "VERDICT_LINE",
    "Pipeline",
    "actionable",
    "anti_patterns",
    "login",
    "read_rules",
    "review_prompt",
    "rules_text",
    "system_prompt",
]
