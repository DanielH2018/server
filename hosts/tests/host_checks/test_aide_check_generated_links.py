"""Guards on the package links aide-check explains by GENERATED_LINKS.

openssl's cert.pem links to the CA bundle update-ca-certificates writes, which no package lists.
Only that exact link and target pair is explained.

Run: uv run pytest hosts/tests/host_checks/test_aide_check_generated_links.py
"""

import pytest
from _aide_check_run import LINK_CHANGED, _report, _run_check

CERT_LINK = "/usr/lib/ssl/cert.pem"
NOT_INSTALLED = "a package owns it, but it is not the link the package installed"


def test_openssls_link_to_the_generated_ca_bundle_is_clean(tmp_path):
    code, pushed, _, _ = _run_check(
        tmp_path, _report(f"{LINK_CHANGED}: {CERT_LINK}"), rc=4
    )
    assert pushed[0] == "up", pushed
    assert code == 0


@pytest.mark.parametrize(
    ("path", "target"),
    [
        (CERT_LINK, "/etc/ssl/certs/extra.crt"),
        ("/usr/bin/tool-link", "/etc/ssl/certs/ca-certificates.crt"),
    ],
    ids=[
        "the cert link pointed elsewhere",
        "another package link pointed at the bundle",
    ],
)
def test_a_link_outside_the_exact_pair_is_flagged(tmp_path, path, target):
    _, pushed, _, _ = _run_check(
        tmp_path, _report(f"{LINK_CHANGED}: {path}"), rc=4, relink={path: target}
    )
    assert pushed[0] == "down", pushed
    assert f"{path} ({NOT_INSTALLED})" in pushed[1], pushed[1]
