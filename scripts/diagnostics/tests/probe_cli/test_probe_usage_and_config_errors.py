"""Only a failed read exits TEMP_FAIL (75); a bad argument or a repo config error does not.

75 tells a caller such as land.sh to retry. A bad `--since` can never succeed on retry, so it
exits a usage code, and a key missing from group_vars stays a failure. The raises that really are
failed reads -- the HA websocket refusing the token, a server answering with a non-JSON body --
carry 75 themselves rather than relying on a blanket catch in `probe.main`. Each test drives the
real code and stubs only the transport under it.

Run: uv run pytest scripts/diagnostics/tests/probe_cli/test_probe_usage_and_config_errors.py
"""

from diagnostics import probe
from lib.exit_codes import FAILED, USAGE_ERROR


def _exit_code(call):
    """The code the process would exit with: a returned int, or a raised SystemExit's code.

    A SystemExit carrying a message exits 1, which is what the interpreter does with it.
    """
    try:
        return call()
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else FAILED


def test_bad_since_exits_usage_error(capsys):
    rc = _exit_code(lambda: probe.main(["builder", "--since", "3x"]))
    assert rc == USAGE_ERROR
