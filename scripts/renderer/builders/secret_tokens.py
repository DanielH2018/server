"""The tokens that stand in for secrets in a builder's two builds, and the check on the results.

`isolation.run_builder` makes every token and does every swap in the parent, and a builder
reads only the tokens its child is handed. Build A gives each secret a token of 24 lowercase
letters. Build B gives each a token of 70 characters: digits, uppercase letters, `-` and
`_`, with a double quote, a backslash, a single quote and a space at fixed inner positions.
The parent puts each secret's value in place of each whole token in both results and
compares them. A token a builder transformed is no whole token, so the two results differ.

The two sets are built so that a swap is exact:

- Each token starts with its set's mark, a character no other position of a token uses, and
  every token of a set has one length. So a token is never a prefix or a substring of another
  token or of two joined tokens, and one scan finds each whole token.
- The sets share no character and differ in length, so a slice that keeps a character of a
  token, or a read of its length, tells the two builds apart.
- A token of build B holds a double quote, a backslash, a single quote and a space. JSON,
  YAML, a shell and HTML each escape or quote at least one of them, so a secret that passes
  through an escaping step is no whole token and the two builds differ.
- Each of those characters sits between body characters, never at the start or the end. A
  character at an end changes how a template pads or trims the text around it.
- Build B's tokens are longer than build A's, so a slice of any length under 70 keeps no
  whole token of build B. A slice of 24 characters or more keeps the whole token of build A,
  which is why the two builds are compared.
- A token is a hash of its set and its key, so a render stays reproducible.

Typical usage example:

    tokens = TOKENS_A.tokens(["db_pass"])
    swap = TOKENS_A.swapper(tokens, {"db_pass": "s3cret"})
    replaced({"pw": tokens["db_pass"]}, swap)  # {"pw": "s3cret"}
"""

import hashlib
import re
import string
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field

type Swap = Callable[[str], str]


@dataclass(frozen=True)
class TokenSet:
    """The alphabet, length and fixed characters that one build's secret tokens have.

    A token is its set's mark, then a character of `body` for each position that no `fixed`
    character holds. No body or fixed character is the mark, so the mark occurs once in a
    token. So a token is never a prefix or a substring of another token or of two joined
    tokens, and one scan finds each whole token.

    Attributes:
        name: The set's name, part of what each token hashes.
        mark: The first character of each token, and of no other position.
        body: The characters the hash picks from at each position that is neither the mark
            nor fixed.
        length: The length of each token, mark included.
        fixed: Each `(position, character)` that every token holds. A position is neither
            the first nor the last of a token, and a fixed character is no body character.
    """

    name: str
    mark: str
    body: str
    length: int
    fixed: tuple[tuple[int, str], ...] = ()
    pattern: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if len(self.mark) != 1 or self.mark in self.body:
            raise ValueError("the mark is one character that the body never uses")
        places = [place for place, _ in self.fixed]
        if len(set(places)) != len(places) or not all(
            0 < place < self.length - 1 for place in places
        ):
            raise ValueError("each fixed character has its own inner position")
        for _, char in self.fixed:
            if len(char) != 1 or char == self.mark or char in self.body:
                raise ValueError("a fixed character is one the mark and body never use")
        object.__setattr__(self, "pattern", re.compile(self._regex()))

    def _regex(self) -> str:
        """The pattern of one whole token: the mark, then each position's own character."""
        fixed = dict(self.fixed)
        free = "[" + "".join(re.escape(char) for char in self.body) + "]"
        parts = [re.escape(self.mark)]
        run = 0
        for place in range(1, self.length):
            if place not in fixed:
                run += 1
                continue
            parts += [f"{free}{{{run}}}" if run else "", re.escape(fixed[place])]
            run = 0
        parts.append(f"{free}{{{run}}}" if run else "")
        return "".join(parts)

    def tokens(self, keys: Collection[str]) -> dict[str, str]:
        """The token of each of `keys`, the same on every run.

        Raises:
            ValueError: Two keys hash to one token.
        """
        found = {key: self._token(key) for key in keys}
        if len(set(found.values())) != len(found):
            raise ValueError(f"two secret keys share a token in set {self.name}")
        return found

    def _token(self, key: str) -> str:
        fixed = dict(self.fixed)
        free = self.length - 1 - len(fixed)
        size = max(32, (len(self.body) ** free).bit_length() // 8 + 1)
        digest = hashlib.shake_256(f"{self.name}:{key}".encode()).digest(size)
        number = int.from_bytes(digest, "big")
        chars = [self.mark]
        for place in range(1, self.length):
            if place in fixed:
                chars.append(fixed[place])
                continue
            number, index = divmod(number, len(self.body))
            chars.append(self.body[index])
        return "".join(chars)

    def swapper(self, tokens: Mapping[str, str], fills: Mapping[str, str]) -> Swap:
        """A function that puts `fills[key]` where text holds the token `tokens[key]`.

        It replaces only a whole token. Any other text, part of a token included, is kept.
        """
        by_token = {token: fills[key] for key, token in tokens.items()}

        def swap(text: str) -> str:
            if self.mark not in text:
                return text
            return self.pattern.sub(lambda m: by_token.get(m[0], m[0]), text)

        return swap


# Letters only, so a payload's `| upper` or a slice changes it.
TOKENS_A = TokenSet("a", "q", string.ascii_lowercase.replace("q", ""), 24)
# Shares no character with build A and starts with a digit. Its quote, backslash, single
# quote and space make `to_json`, `json.dumps` and a shell or YAML quoting step change a
# token. Each sits between body characters, so no padding or trimming reaches one.
TOKENS_B = TokenSet(
    "b",
    "7",
    "012345689" + string.ascii_uppercase + "-_",
    70,
    ((14, '"'), (28, "\\"), (42, " "), (56, "'")),
)
# The place of a whole-result difference, named as a path from the file.
_WHOLE = "the file list"


def replaced(value: object, swap: Swap) -> object:
    """`value` with `swap` applied to each text in it, dict keys included."""
    if type(value) is str:
        return swap(value)
    if type(value) is dict:
        return {swap(str(key)): replaced(item, swap) for key, item in value.items()}
    if type(value) is list:
        return [replaced(item, swap) for item in value]
    return value


def first_difference(
    a: object, b: object, swap_a: Swap, swap_b: Swap, show: Swap
) -> str | None:
    """Where `a` and `b` first differ once each has its own swap, or None if they match.

    The place is a path such as `secret.yaml[0].stringData.pw`, written from `a`'s keys
    through `show`, so a key that holds a secret shows its name and never its value.
    """
    path = _difference(a, b, swap_a, swap_b, show, "")
    return None if path is None else path or _WHOLE


def _difference(
    a: object, b: object, swap_a: Swap, swap_b: Swap, show: Swap, path: str
) -> str | None:
    if type(a) is not type(b):
        return path
    if type(a) is dict and type(b) is dict:
        if len(a) != len(b):
            return path
        for (key_a, item_a), (key_b, item_b) in zip(a.items(), b.items(), strict=True):
            name_a = str(key_a)
            here = f"{path}.{show(name_a)}" if path else show(name_a)
            if swap_a(name_a) != swap_b(str(key_b)):
                return here
            found = _difference(item_a, item_b, swap_a, swap_b, show, here)
            if found is not None:
                return found
        return None
    if type(a) is list and type(b) is list:
        if len(a) != len(b):
            return path
        for index, (item_a, item_b) in enumerate(zip(a, b, strict=True)):
            there = f"{path}[{index}]"
            found = _difference(item_a, item_b, swap_a, swap_b, show, there)
            if found is not None:
                return found
        return None
    if type(a) is str and type(b) is str:
        return path if swap_a(a) != swap_b(b) else None
    return path if a != b else None
