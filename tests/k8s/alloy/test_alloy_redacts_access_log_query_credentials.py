"""The Alloy config must redact credential-bearing query parameters out of Traefik's access log.

Traefik's JSON access log carries the full request line in `RequestPath`, query string included,
and the `access-log-rotate` sidecar copies it to stdout, where Alloy ships it to `loki-homelab`.
The redaction has two ways to be wrong, and each has a test below:

- a credential survives, and anyone who can read the 744h store can read it;
- a parameter that is not a credential goes with it (`p=` is pagination outside `/rest/`), or the
  whole record does, and a count by parameter name stops working.

The stages are READ OUT of the rendered config by `_alloy_pods_pipeline`. `probe.py` redacts the
records already in Loki with the same names (`redact_log_secrets`), so two tests hold the
two implementations equal: a name added to one and not the other fails here. The sidecar replaces
the same values before they reach its stdout, and the last tests hold it to these stages.
"""

import json
import re
import shutil
from urllib.parse import quote

import pytest

from _alloy_pods_pipeline import expressions_for, ship
from _k8s_render import pod_spec, rendered_role_docs
from diagnostics.probe_lib import core
from lib.proc_testing import run

SCOPED_CONTAINER = "access-log-rotate"

# Obviously fake values: nothing here is entropy for gitleaks to read as a credential.
FAKE = "notasecret1"

# Names the redaction must cover, in the case an application writes them.
GENERIC_NAMES = (
    "api_key",
    "ApiKey",
    "apikey",
    "APIKEY",
    "access_token",
    "token",
    "code",
    "jwt",
    "authSig",
)


def _access_line(request_path: str) -> str:
    """A Traefik JSON access line, fields in the order Traefik emits them (alphabetical)."""
    return (
        '{"ClientHost":"10.42.1.92","DownstreamStatus":200,"Duration":1200000000,'
        f'"RequestHost":"app.local.example.com","RequestMethod":"GET","RequestPath":"{request_path}",'
        '"RequestProtocol":"HTTP/2.0","StartUTC":"2026-11-12T10:00:00Z"}'
    )


def _ship(line: str) -> str:
    return ship(SCOPED_CONTAINER, line)


@pytest.mark.parametrize("name", GENERIC_NAMES)
def test_a_credential_parameter_value_is_redacted(name: str) -> None:
    out = _ship(_access_line(f"/api/items?{name}={FAKE}"))
    assert FAKE not in out
    assert f"{name}=<redacted>" in out


def test_every_credential_on_one_path_is_redacted() -> None:
    out = _ship(_access_line(f"/cb?code={FAKE}&state=s1&token={FAKE}2"))
    assert FAKE not in out
    assert "?code=<redacted>&state=s1&token=<redacted>" in out


def test_a_json_escaped_ampersand_ends_the_value() -> None:
    out = _ship(_access_line(f"/cb?x=1\\u0026code={FAKE}\\u0026y=2"))
    assert out.count("<redacted>") == 1
    assert "\\u0026code=<redacted>\\u0026y=2" in out


@pytest.mark.parametrize(
    "request_path",
    [
        "/api/items",
        "/api/items?page=2&sortKey=name",
        "/api/items?encode=1&barcode=2&tokens=3",
        "/api/items?refresh_token_hint=1",
        "/api/items?api_key=",
        "/search?q=api_key=1",
    ],
)
def test_a_path_with_no_credential_parameter_is_unchanged(request_path: str) -> None:
    line = _access_line(request_path)
    assert _ship(line) == line


WHOLE_QUERY_PATHS = ("/rest/ping", "/share/img/abc")
_QUERY = rf"size=300\u0026u={FAKE}\u0026t={FAKE}\u0026f=json"


@pytest.mark.parametrize("path", WHOLE_QUERY_PATHS)
def test_the_whole_query_goes_under_a_media_path(path: str) -> None:
    line = _access_line(f"{path}?{_QUERY}")
    out = _ship(line)
    assert out == line.replace(_QUERY, "<redacted>")
    assert core.redact_log_secrets(line) == out


def test_an_escaped_quote_in_the_query_keeps_the_record_valid_json() -> None:
    out = _ship(_access_line(rf"/rest/ping?a=\"{FAKE}\"\u0026t={FAKE}"))
    assert json.loads(out)["RequestPath"] == "/rest/ping?<redacted>"


@pytest.mark.parametrize("path", ["/api/rest/ping?p=2", "/share/imgs?p=2"])
def test_another_path_keeps_its_query(path: str) -> None:
    line = _access_line(path)
    assert _ship(line) == line == core.redact_log_secrets(line)


def _authelia_line(path: str) -> str:
    """Authelia's refusal: the address, then the login redirect that carries it encoded."""
    encoded = quote(f"https://app.example.com{path}?u={FAKE}&t={FAKE}", safe="")
    return (
        f'{{"level":"info","method":"GET","msg":"Access to https://app.example.com{path}?'
        rf"u={FAKE}\u0026t={FAKE} (method GET) is not authorized to user "
        r"\u003canonymous\u003e, responding with status code 401 with location redirect to "
        rf'https://auth.example.com/?rd={encoded}\u0026rm=GET","path":"/api/authz/forward-auth"}}'
    )


@pytest.mark.parametrize("path", [*WHOLE_QUERY_PATHS, "/any/other"])
def test_authelia_ships_no_query_of_a_refused_address(path: str) -> None:
    out = ship("authelia", _authelia_line(path))
    assert FAKE not in out
    message = json.loads(out)["msg"]
    assert f"Access to https://app.example.com{path}?<redacted> (method GET)" in message
    assert message.endswith("https://auth.example.com/?<redacted>")


@pytest.mark.parametrize("path", WHOLE_QUERY_PATHS)
def test_probe_prints_no_query_of_a_stored_refusal(path: str) -> None:
    out = core.redact_log_secrets(_authelia_line(path))
    assert FAKE not in out
    assert "is not authorized to user" in out


def test_probe_redacts_every_generic_name_alloy_does() -> None:
    expression = next(e for e in expressions_for(SCOPED_CONTAINER) if "api_key" in e)
    alternation = re.search(r"\(\?:((?:\w+\|)+\w+)\)=", expression)
    assert alternation, f"no name alternation in {expression!r}"
    names = alternation.group(1).split("|")
    assert set(names) >= {n.lower() for n in GENERIC_NAMES}
    for name in names:
        out = core.redact_log_secrets(f"/api/items?{name}={FAKE}")
        assert FAKE not in out, f"probe prints a {name}= value Alloy redacts"


def _sidecar(lines: list[str]) -> list[str]:
    """The lines as the sidecar prints them: its filter program, run by busybox's awk."""
    script = next(
        container["command"][-1]
        for _role, _tpl, doc in rendered_role_docs("traefik")
        if doc["kind"] == "Deployment"
        for container in pod_spec(doc)["containers"]
        if container["name"] == SCOPED_CONTAINER
    )
    program = re.search(r"^REDACT='(.*?)'$", script, re.MULTILINE | re.DOTALL)
    assert program, "the sidecar's script defines no REDACT program"
    busybox = shutil.which("busybox")
    assert busybox is not None, "this test needs busybox, for its awk"
    return run(
        [busybox, "awk", program.group(1)],
        input="\n".join(lines) + "\n",
        check=True,
    ).stdout.splitlines()


def test_the_sidecar_replaces_every_value_alloy_does() -> None:
    value = "f" * 64
    lines = [
        _access_line(path)
        for path in (
            f"/api/webhook/{value}",
            f"/api/webhook/{value}/x?a=1",
            *(f"/x?{name}={value}" for name in GENERIC_NAMES),
            rf"/x?a=1\u0026Token={value}/+=.\u0026b=2\u0026code={value}",
            *(
                rf"{path}?size=3\u0026u={value}\u0026t={value}"
                for path in WHOLE_QUERY_PATHS
            ),
            rf"/rest/ping?a=\"{value}\"\u0026token={value}",
        )
    ]
    shipped = [_ship(line) for line in lines]
    assert value not in "".join(shipped)
    assert _sidecar(lines) == shipped


def test_the_sidecar_leaves_a_line_with_no_credential_as_it_is() -> None:
    lines = [
        _access_line(path)
        for path in (
            "/api/webhooks?page=2",
            "/api/items?encode=1&barcode=2&tokens=3",
            "/api/items?api_key=",
            "/search?q=api_key=1",
            "/api/rest/ping?p=2",
            "/rest/ping",
        )
    ]
    assert _sidecar(lines) == lines
