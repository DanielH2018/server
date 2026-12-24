"""Loads a page in a real headless Chrome, for the guards over layout and CSS selectors.

GitHub's x64 runners have Chrome and its arm64 ones, which run CI's pytest legs, have none. A host
may have only Playwright's headless shell, or neither. A guard built on this therefore carries
`needs_chrome`, and CI's `hooks` job runs every module that imports it.
"""

import html
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

CHROME = next(
    (
        found
        for name in ("google-chrome", "chromium", "chromium-browser")
        if (found := shutil.which(name))
    ),
    None,
) or next(
    (
        str(shell)
        for shell in sorted(
            Path.home().glob(
                ".cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell"
            )
        )
    ),
    None,
)

needs_chrome = pytest.mark.skipif(CHROME is None, reason="no Chrome is installed")


def page_result(page: Path) -> dict:
    """The JSON object `page`'s script writes into its `<pre>`, parsed.

    Chrome's profile goes in a `profile` directory beside `page`.
    """
    assert CHROME
    out = subprocess.run(
        [CHROME, "--headless", "--no-sandbox", "--disable-gpu", "--dump-dom"]
        + [f"--user-data-dir={page.parent / 'profile'}", "--virtual-time-budget=2000"]
        + [page.as_uri()],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    found = re.search(r"<pre>(\{.*?\})</pre>", out.stdout, re.S)
    assert found, out.stderr[-2000:]
    return json.loads(html.unescape(found.group(1)))
