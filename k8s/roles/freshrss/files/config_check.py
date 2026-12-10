"""Compare FreshRSS's settings on the freshrss-config volume with the snapshot git records.

FreshRSS keeps its system settings in `data/config.php` and each user's in
`data/users/<user>/config.php`, written by `var_export`. Neither reaches the pod from the
role. This script runs as the freshrss Deployment's `config-check` init container, reads both
files read-only, and prints one `freshrss-config-check:` line per file to the init container's
log. It never writes, and it always exits 0, so a parse failure cannot hold the pod down.

The snapshot (`defaults/main.yml:freshrss_k8s_app_config`) names each key by a dotted path.
A key pinned to a value reads `drift` when the live value differs. A key pinned to null is
recorded but not yet known, so the line prints its live value under `unpinned`. Only keys the
snapshot names are printed, and a snapshot naming a credential is refused before any file is
read.

The scrape rules of each XPath feed live in the `feed` table of `data/users/<user>/db.sqlite`,
under the `xpath` key of the feed's `attributes` JSON. The snapshot's `xpath` map records them
by feed name, and a feed the map does not name prints its live rules under `unpinned`. Only
the `xpath` key is read: the rest of `attributes` can hold curl options with HTTP credentials.
"""

import argparse
import json
import re
import sys
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

DATA_DIR = Path("/config/www/freshrss/data")
SNAPSHOT = Path("/snapshot/app-config.json")
PREFIX = "freshrss-config-check:"

# Settings that hold a credential, a hash or a mail login. A snapshot path through any of them
# is refused, so no value under them can reach the log.
SECRET_SEGMENTS = frozenset(
    {
        "salt",
        "db",
        "smtp",
        "curl_options",
        "extensions",
        "token",
        "passwordHash",
        "apiPasswordHash",
        "feverKey",
        "mail_login",
        "email_validation_token",
    }
)

ABSENT = object()

_TOKEN = re.compile(
    r"""\s*(?:
        (?P<string>'(?:[^'\\]|\\.)*')
      | (?P<number>-?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?|-?INF|NAN)
      | (?P<object>\\?\(object\))
      | (?P<word>[A-Za-z_]+)
      | (?P<punct>=>|[(),;])
    )""",
    re.VERBOSE,
)


class ParseError(ValueError):
    """The file is not the `return <var_export>;` FreshRSS writes."""


class SecretPath(ValueError):
    """The snapshot names a key under a credential."""


def _tokens(text: str) -> list[tuple[str, str]]:
    body = text.strip()
    if body.startswith("<?php"):
        body = body[len("<?php") :]
    out: list[tuple[str, str]] = []
    pos = 0
    while pos < len(body):
        if body[pos:].strip() == "":
            break
        match = _TOKEN.match(body, pos)
        if match is None:
            raise ParseError(f"unexpected text at offset {pos}")
        kind = match.lastgroup or ""
        out.append((kind, match.group(kind)))
        pos = match.end()
    return out


def _described(token: tuple[str, str]) -> str:
    """A token as an error names it: a string or number by its kind, since it may be a secret."""
    kind, text = token
    return f"a {kind}" if kind in ("string", "number") else repr(text)


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self) -> tuple[str, str]:
        if self.pos >= len(self.tokens):
            raise ParseError("unexpected end of file")
        return self.tokens[self.pos]

    def take(self, value: str | None = None) -> tuple[str, str]:
        token = self.peek()
        if value is not None and token[1].lower() != value:
            raise ParseError(f"expected {value!r}, found {_described(token)}")
        self.pos += 1
        return token

    def value(self) -> object:
        kind, text = self.take()
        if kind == "string":
            return re.sub(r"\\([\\'])", r"\1", text[1:-1])
        if kind == "number":
            if re.fullmatch(r"-?\d+", text):
                return int(text)
            return float(text.replace("INF", "inf").replace("NAN", "nan"))
        if kind == "object":
            self.take("array")
            return self.array()
        if kind == "word":
            word = text.lower()
            if word == "array":
                return self.array()
            if word in ("true", "false"):
                return word == "true"
            if word == "null":
                return None
        raise ParseError(f"unexpected {_described((kind, text))}")

    def array(self) -> object:
        self.take("(")
        items: dict[object, object] = {}
        while self.peek()[1] != ")":
            key = self.value()
            if not isinstance(key, (str, int)) or isinstance(key, bool):
                raise ParseError(f"an array key is a {type(key).__name__}")
            self.take("=>")
            items[key] = self.value()
            if self.peek()[1] == ",":
                self.take(",")
        self.take(")")
        if list(items) == list(range(len(items))):
            return list(items.values())
        return {str(key): value for key, value in items.items()}


def parse_var_export(text: str) -> object:
    """The value of a `<?php return <var_export output>;` file."""
    parser = _Parser(_tokens(text))
    parser.take("return")
    value = parser.value()
    parser.take(";")
    if parser.pos != len(parser.tokens):
        raise ParseError("text after the closing semicolon")
    return value


def lookup(config: object, path: str) -> object:
    """The value at a dotted `path` in `config`, or ABSENT."""
    node = config
    for segment in path.split("."):
        if not isinstance(node, dict) or segment not in node:
            return ABSENT
        node = node[segment]
    return node


@dataclass(frozen=True)
class Snapshot:
    """The recorded keys: system ones for `data/config.php`, user ones for each user's file."""

    system: dict[str, object]
    user: dict[str, object]
    xpath: dict[str, object]


def load_snapshot(text: str) -> Snapshot:
    """Parse the snapshot JSON, refusing any path through a credential."""
    raw = json.loads(text)
    snapshot = Snapshot(
        system=dict(raw["system"]), user=dict(raw["user"]), xpath=dict(raw["xpath"])
    )
    for path in [*snapshot.system, *snapshot.user]:
        if SECRET_SEGMENTS.intersection(path.split(".")):
            raise SecretPath(f"the snapshot names {path}, which is under a credential")
    return snapshot


def _shown(value: object) -> str:
    return "absent" if value is ABSENT else json.dumps(value, sort_keys=True)


def verdict(
    scope: str, pins: Mapping[str, object], live_values: Mapping[str, object]
) -> str:
    """One log line comparing each pin with its value in `live_values`, ABSENT when missing."""
    drift: list[str] = []
    unpinned: list[str] = []
    for path, want in pins.items():
        live = live_values.get(path, ABSENT)
        if want is None:
            unpinned.append(f"{path}={_shown(live)}")
        elif _shown(live) != _shown(want):  # by JSON form, so true and 1 differ
            drift.append(f"{path}={_shown(live)} (git: {_shown(want)})")
    line = f"{PREFIX} {scope} {'drift' if drift else 'ok'}"
    if drift:
        line += "; drift: " + ", ".join(drift)
    if unpinned:
        line += "; unpinned: " + ", ".join(unpinned)
    return line


def check_file(scope: str, pins: dict[str, object], path: Path) -> str:
    """The verdict line for one config file, or why it could not be read."""
    try:
        config = parse_var_export(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return f"{PREFIX} {scope} missing ({path})"
    except (OSError, UnicodeDecodeError, ParseError) as exc:
        return f"{PREFIX} {scope} unreadable: {exc}"
    return verdict(scope, pins, {path: lookup(config, path) for path in pins})


def xpath_rules(db: Path) -> dict[str, object]:
    """Each XPath feed's name and the `xpath` object of its attributes, read-only.

    A name two feeds share is keyed `<name> #<id>` for the later one. A feed whose attributes
    are not JSON is skipped, since reporting their text could print a credential.
    """
    import sqlite3  # inside the guard: a missing module must not stop the pod

    uri = f"{db.resolve().as_uri()}?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        rows = conn.execute(
            "SELECT id, name, attributes FROM feed ORDER BY id"
        ).fetchall()
    rules: dict[str, object] = {}
    for feed_id, name, attributes in rows:
        try:
            parsed = json.loads(attributes or "{}")
        except ValueError:
            continue
        xpath = parsed.get("xpath") if isinstance(parsed, dict) else None
        if isinstance(xpath, dict) and xpath:
            rules[f"{name} #{feed_id}" if name in rules else name] = xpath
    return rules


def check_xpath(scope: str, pins: Mapping[str, object], db: Path) -> str:
    """The verdict line for one user's XPath feeds, or why the database could not be read."""
    if not db.is_file():
        return f"{PREFIX} {scope} xpath missing ({db})"
    try:
        live = xpath_rules(db)
    except Exception as exc:  # a non-zero exit would hold FreshRSS down
        return f"{PREFIX} {scope} xpath unreadable: {type(exc).__name__}"
    return verdict(f"{scope} xpath", {**dict.fromkeys(live), **pins}, live)


def report(snapshot: Snapshot, data_dir: Path) -> list[str]:
    """A line for the system file, then one for each user that has a config file."""
    lines = [check_file("system", snapshot.system, data_dir / "config.php")]
    user_files = sorted((data_dir / "users").glob("*/config.php"))
    for path in user_files:
        scope = f"user {path.parent.name}"
        lines.append(check_file(scope, snapshot.user, path))
        lines.append(check_xpath(scope, snapshot.xpath, path.parent / "db.sqlite"))
    if not user_files:
        lines.append(f"{PREFIX} user missing (no users/*/config.php)")
    return lines


def main(snapshot_path: Path = SNAPSHOT, data_dir: Path = DATA_DIR) -> int:
    try:
        snapshot = load_snapshot(snapshot_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"{PREFIX} error: snapshot: {exc}")
        return 0
    try:
        lines = report(snapshot, data_dir)
    except Exception as exc:  # a non-zero exit would hold FreshRSS down
        lines = [f"{PREFIX} error: {type(exc).__name__}"]
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args()
    sys.exit(main())
