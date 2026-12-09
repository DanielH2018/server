"""Type-check a ValidatingAdmissionPolicy's `object` comparisons against the vendored schemas.

The API server compiles a policy at create time with `object` and `oldObject` typed `dyn`, so a
`--dry-run=server` create accepts `object.spec.replicas == "3"`. Its schema type check runs later,
in a controller that only writes `status.typeChecking` warnings. With `failurePolicy: Fail`, the
mistake then surfaces as a refused request at admission time. `policy_type_errors` makes that
check offline, from the Kubernetes OpenAPI v3 schemas under `CORE_SCHEMA_DIR`.

The rule is deliberately narrower than the API server's checker. It reports a comparison (`==`,
`!=`, `<`, `<=`, `>`, `>=`, `in`) whose two sides both resolve to concrete scalar types that
differ, other than two numeric types. Everything it cannot resolve is `dyn` and passes: a field
the schema does not define, an int-or-string, a `date-time` string, a preserve-unknown-fields
object, `request`, and every kind with no vendored core schema, such as a CRD. One policy often
matches several kinds whose fields differ, and the API server's undefined-field warnings would
make such a policy fail here for fields its own guards keep apart.

The parser covers CEL's expression grammar and its optional syntax (`.?f`, `[?i]`, `{?k: v}`,
whose results are `dyn`), except message construction (`Type{field: v}`). An expression it
cannot parse is reported as an error, so a policy is never passed unchecked.
"""

import functools
import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

from validate.validate_lib.k8s_schema import core_schema_file

__all__ = ["CelParseError", "policy_type_errors"]

POLICY_KIND = ("admissionregistration.k8s.io", "ValidatingAdmissionPolicy")

NUMERIC = frozenset({"int", "uint", "double"})
SCALARS = NUMERIC | frozenset({"string", "bool", "bytes"})
COMPARISONS = frozenset({"==", "!=", "<", "<=", ">", ">="})


@dataclass(frozen=True)
class ListOf:
    elem: object


@dataclass(frozen=True)
class MapOf:
    value: object


@dataclass(frozen=True, eq=False)
class Obj:
    """An OpenAPI object schema with `properties`; `components` resolves its `$ref`s."""

    schema: Mapping
    components: Mapping = field(repr=False)


DYN = "dyn"


class CelParseError(ValueError):
    """The expression is not CEL this module can parse."""


_TOKEN = re.compile(
    r"""
    (?P<ws>\s+|//[^\n]*)
  | (?P<str>[rRbB]{0,2}(?:'''[\s\S]*?'''|\"\"\"[\s\S]*?\"\"\"|'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"))
  | (?P<num>0[xX][0-9a-fA-F]+[uU]?|(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?[uU]?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>==|!=|<=|>=|&&|\|\||[<>!?:.,\[\](){}+\-*/%])
    """,
    re.VERBOSE,
)


def _tokens(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if match is None:
            raise CelParseError(f"unexpected {text[pos]!r} at offset {pos}")
        pos = match.end()
        kind = match.lastgroup or ""
        if kind != "ws":
            out.append((kind, match.group()))
    out.append(("end", ""))
    return out


def _literal_type(kind: str, text: str) -> str:
    if kind == "str":
        prefix = text[: len(text) - len(text.lstrip("rRbB"))]
        return "bytes" if "b" in prefix.lower() else "string"
    if text[-1] in "uU":
        return "uint"
    if not text.lower().startswith("0x") and any(c in text for c in ".eE"):
        return "double"
    return "int"


def _schema_type(schema: Mapping, components: Mapping) -> object:
    """The CEL type the API server binds to a value of `schema`, or DYN when it is not concrete."""
    while True:
        ref = schema.get("$ref")
        if ref is None and len(schema.get("allOf", [])) == 1:
            ref = schema["allOf"][0].get("$ref")
        if ref is None:
            break
        schema = components[ref.rpartition("/")[2]]
    if schema.get("x-kubernetes-int-or-string") or schema.get(
        "x-kubernetes-preserve-unknown-fields"
    ):
        return DYN
    kind = schema.get("type")
    if kind == "string":
        return "string" if schema.get("format") in (None, "") else DYN
    if kind in ("integer", "number", "boolean"):
        return {"integer": "int", "number": "double", "boolean": "bool"}[kind]
    if kind == "array" and "items" in schema:
        return ListOf(_schema_type(schema["items"], components))
    if kind == "object" and "properties" in schema:
        return Obj(schema, components)
    if kind == "object" and isinstance(schema.get("additionalProperties"), Mapping):
        return MapOf(_schema_type(schema["additionalProperties"], components))
    return DYN


def _guess_resource(kind: str) -> str:
    """A kind's plural resource name, guessed as Kubernetes' `UnsafeGuessKindToResource` does."""
    lower = kind.lower()
    if lower.endswith("s"):
        return f"{lower}es"
    if lower.endswith("y"):
        return f"{lower[:-1]}ies"
    return f"{lower}s"


@functools.cache
def _kinds_in(api_version: str) -> dict[str, Obj]:
    """Each resource of a vendored core group/version mapped to its kind's object type."""
    path = core_schema_file(api_version)
    if not path.is_file():
        return {}
    components = json.loads(path.read_text())["components"]["schemas"]
    group, _, version = api_version.rpartition("/")
    kinds: dict[str, Obj] = {}
    for schema in components.values():
        for gvk in schema.get("x-kubernetes-group-version-kind", []):
            if (gvk["group"], gvk["version"]) == (group, version):
                kinds[_guess_resource(gvk["kind"])] = Obj(schema, components)
    return kinds


def _matched_kinds(policy: Mapping) -> Iterator[tuple[str, Obj]]:
    """Each kind the policy's `resourceRules` name that has a vendored core schema."""
    rules = policy.get("spec", {}).get("matchConstraints", {}).get("resourceRules", [])
    for rule in rules:
        for group in rule.get("apiGroups", []):
            for version in rule.get("apiVersions", []):
                api_version = f"{group}/{version}" if group else version
                for resource in rule.get("resources", []):
                    kind = _kinds_in(api_version).get(resource)
                    if kind is not None:
                        yield f"{api_version}/{resource}", kind


@dataclass
class _Checker:
    """Parses one expression by recursive descent and types each node as it goes."""

    tokens: list[tuple[str, str]]
    scope: dict[str, object]
    errors: list[str]
    pos: int = 0

    def peek(self) -> str:
        return self.tokens[self.pos][1] if self.tokens[self.pos][0] != "str" else ""

    def take(self, expected: str | None = None) -> tuple[str, str]:
        token = self.tokens[self.pos]
        if expected is not None and token[1] != expected:
            raise CelParseError(f"expected {expected!r}, found {token[1]!r}")
        self.pos += 1
        return token

    def done(self) -> object:
        result = self.expr()
        if self.tokens[self.pos][0] != "end":
            raise CelParseError(f"unexpected {self.tokens[self.pos][1]!r}")
        return result

    def expr(self) -> object:
        cond = self.binary(0)
        if self.peek() != "?":
            return cond
        self.take("?")
        then = self.binary(0)
        self.take(":")
        other = self.expr()
        return then if then == other else DYN

    LEVELS = (
        ("||",),
        ("&&",),
        ("==", "!=", "<", "<=", ">", ">=", "in"),
        ("+", "-"),
        ("*", "/", "%"),
    )

    def binary(self, level: int) -> object:
        if level == len(self.LEVELS):
            return self.unary()
        left = self.binary(level + 1)
        while (
            self.tokens[self.pos][0] in ("op", "ident")
            and self.peek() in self.LEVELS[level]
        ):
            op = self.take()[1]
            right = self.binary(level + 1)
            left = self.combine(op, left, right)
        return left

    def combine(self, op: str, left: object, right: object) -> object:
        if op in ("||", "&&"):
            return "bool"
        if op in COMPARISONS:
            self.compare(op, left, right)
            return "bool"
        if op == "in":
            container = (
                right.elem
                if isinstance(right, ListOf)
                else "string"
                if isinstance(right, MapOf)
                else DYN
            )
            self.compare("in", left, container)
            return "bool"
        if isinstance(left, ListOf) and isinstance(right, ListOf):
            return ListOf(left.elem if left.elem == right.elem else DYN)
        return left if left == right and left in SCALARS else DYN

    def compare(self, op: str, left: object, right: object) -> None:
        if left in SCALARS and right in SCALARS and left != right:
            if not (left in NUMERIC and right in NUMERIC):
                self.errors.append(f"`{op}` compares {left} with {right}")

    def unary(self) -> object:
        if self.peek() == "!":
            self.take()
            self.unary()
            return "bool"
        if self.peek() == "-":
            self.take()
            return self.unary()
        return self.member()

    def member(self) -> object:
        value = self.primary()
        while self.peek() in (".", "["):
            if self.take()[1] == "[":
                optional = self.optional()
                self.expr()
                self.take("]")
                value = (
                    DYN
                    if optional
                    else value.elem
                    if isinstance(value, ListOf)
                    else value.value
                    if isinstance(value, MapOf)
                    else DYN
                )
                continue
            optional = self.optional()
            name = self.take()[1]
            if self.peek() == "(":
                value = self.method(value, name)
            else:
                value = DYN if optional else self.select(value, name)
        return value

    def optional(self) -> bool:
        """Consume the `?` of an optional select, index or literal entry; True when one was there."""
        if self.peek() != "?":
            return False
        self.take("?")
        return True

    def select(self, value: object, name: str) -> object:
        if isinstance(value, Obj):
            prop = value.schema.get("properties", {}).get(name)
            return DYN if prop is None else _schema_type(prop, value.components)
        if isinstance(value, MapOf):
            return value.value
        if isinstance(value, Mapping):
            return value.get(name, DYN)
        return DYN

    def method(self, receiver: object, name: str) -> object:
        self.take("(")
        if name in ("all", "exists", "exists_one", "map", "filter"):
            var = self.take()[1]
            self.take(",")
            bound = (
                receiver.elem
                if isinstance(receiver, ListOf)
                else "string"
                if isinstance(receiver, MapOf)
                else DYN
            )
            outer = self.scope.get(var)
            self.scope[var] = bound
            body = self.expr()
            if name == "map" and self.peek() == ",":
                self.take(",")
                body = self.expr()
            if outer is None:
                del self.scope[var]
            else:
                self.scope[var] = outer
            self.take(")")
            if name == "map":
                return ListOf(body)
            return receiver if name == "filter" else "bool"
        self.args()
        if name in ("startsWith", "endsWith", "contains", "matches"):
            return "bool"
        return "int" if name == "size" else DYN

    def args(self) -> list[object]:
        found: list[object] = []
        while self.peek() != ")":
            found.append(self.expr())
            if self.peek() == ",":
                self.take(",")
        self.take(")")
        return found

    def primary(self) -> object:
        kind, text = self.take()
        if kind in ("str", "num"):
            return _literal_type(kind, text)
        if text == "(":
            inner = self.expr()
            self.take(")")
            return inner
        if text == "[":
            elems: list[object] = []
            while self.peek() != "]":
                elems.append(DYN if self.optional() else self.expr())
                if self.peek() == ",":
                    self.take(",")
            self.take("]")
            return ListOf(
                elems[0] if elems and all(e == elems[0] for e in elems) else DYN
            )
        if text == "{":
            while self.peek() != "}":
                self.optional()
                self.expr()
                self.take(":")
                self.expr()
                if self.peek() == ",":
                    self.take(",")
            self.take("}")
            return MapOf(DYN)
        if text == ".":
            kind, text = self.take()
        if kind != "ident":
            raise CelParseError(f"unexpected {text!r}")
        if self.peek() == "(":
            if text == "has":
                self.take("(")
                self.expr()
                self.take(")")
                return "bool"
            self.args()
            if text in ("int", "uint", "double", "string", "bool", "bytes"):
                return text
            return "int" if text == "size" else DYN
        if self.peek() == "{":
            raise CelParseError(f"message construction `{text}{{…}}` is not supported")
        constants = {"true": "bool", "false": "bool", "null": "null"}
        return constants.get(text, self.scope.get(text, DYN))


def _check(expression: str, scope: dict[str, object]) -> tuple[object, list[str]]:
    errors: list[str] = []
    result = _Checker(_tokens(expression), dict(scope), errors).done()
    return result, errors


def policy_type_errors(policy: Mapping) -> list[str]:
    """Every wrong-typed `object`/`oldObject` comparison in `policy`, one line each.

    Each expression in `matchConditions`, `variables`, `validations` and `auditAnnotations` is
    checked once for each kind the policy matches, with `variables` typed by their expressions
    for that kind. A line names the expression's place, the kind, and the two types compared. An
    expression that does not parse is reported too. Returns an empty list for any other
    document, and for a policy whose kinds have no vendored core schema.
    """
    group = str(policy.get("apiVersion", "")).rpartition("/")[0]
    if (group, policy.get("kind")) != POLICY_KIND:
        return []
    spec = policy.get("spec", {})
    errors: list[str] = []
    for kind_name, kind in _matched_kinds(policy):
        variables: dict[str, object] = {}
        scope: dict[str, object] = {
            "object": kind,
            "oldObject": kind,
            "variables": variables,
        }
        places = [
            *(
                f"matchConditions[{i}]"
                for i in range(len(spec.get("matchConditions", [])))
            ),
            *(f"variables[{i}]" for i in range(len(spec.get("variables", [])))),
            *(f"validations[{i}]" for i in range(len(spec.get("validations", [])))),
            *(
                f"auditAnnotations[{i}]"
                for i in range(len(spec.get("auditAnnotations", [])))
            ),
        ]
        entries = [
            *spec.get("matchConditions", []),
            *spec.get("variables", []),
            *spec.get("validations", []),
            *(
                {"expression": a.get("valueExpression", "")}
                for a in spec.get("auditAnnotations", [])
            ),
        ]
        for place, entry in zip(places, entries, strict=True):
            expression = str(entry.get("expression", ""))
            try:
                result, found = _check(expression, scope)
            except CelParseError as exc:
                errors.append(f"{place} on {kind_name}: cannot parse — {exc}")
                continue
            if place.startswith("variables["):
                variables[str(entry.get("name", ""))] = result
            errors.extend(
                f"{place} on {kind_name}: {line} in `{' '.join(expression.split())}`"
                for line in found
            )
    return errors
