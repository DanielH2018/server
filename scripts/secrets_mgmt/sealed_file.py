"""What a sealed file shows a reader that holds no key: its names, ciphertext and recipients.

Every function reads text and returns names or problem lines. None opens a process or
decrypts, so CI runs them all. The text is the dotenv SOPS writes, or a binary-format file as
`secret_store.dotenv_form` spells it.
"""

import re


def dotenv_pairs(text: str) -> dict[str, str]:
    """Each `key=value` line of a dotenv; any other line is skipped.

    A skipped line is never named by its text, which could be a value: `ciphertext_problems`
    reports it by line number instead.
    """
    pairs = {}
    for line in text.splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, _, value = line.partition("=")
        pairs[key] = value
    return pairs


def dotenv_names(text: str) -> set[str]:
    """The value keys of a SOPS dotenv, less SOPS's own `sops_*` metadata lines."""
    return {k for k in dotenv_pairs(text) if not is_sops_metadata(k)}


# The metadata lines the pinned SOPS writes into a dotenv, each with its value's shape; any
# other `sops_` line is a value line in disguise.
_AGE_ARMOR = (
    r"-----BEGIN AGE ENCRYPTED FILE-----(\\n[A-Za-z0-9+/=_-]+(?: [A-Za-z0-9+/=_-]+)*)+"
    r"\\n-----END AGE ENCRYPTED FILE-----(\\n)?"
)
_SOPS_METADATA: dict[str, re.Pattern[str]] = {
    r"sops_mac": re.compile(r"ENC\[AES256_GCM,[^\]]*\]"),
    r"sops_lastmodified": re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"),
    r"sops_version": re.compile(r"\d+\.\d+\.\d+"),
    r"sops_unencrypted_suffix": re.compile(r"_unencrypted"),
    r"sops_age__list_\d+__map_recipient": re.compile(r"age1[a-z0-9]+"),
    r"sops_age__list_\d+__map_enc": re.compile(_AGE_ARMOR),
}


def is_sops_metadata(name: str, value: str | None = None) -> bool:
    """Whether `name` is a line SOPS writes into a dotenv, with `value` (if given) in its shape."""
    for pattern, shape in _SOPS_METADATA.items():
        if re.fullmatch(pattern, name):
            return value is None or shape.fullmatch(value) is not None
    return False


def _stray_lines(label: str, text: str) -> list[str]:
    """The lines SOPS does not write into a dotenv, by line number, never quoted.

    A comment is invisible to every parsed check, so a value pasted into one would otherwise
    pass them all.
    """
    out = []
    first: dict[str, int] = {}
    for number, line in enumerate(text.splitlines(), 1):
        key, sep, _ = line.partition("=")
        if line.strip().startswith("#"):
            out.append(f"{label}: line {number} is a comment, which sops never writes")
        elif not (sep and key.strip()):
            out.append(f"{label}: line {number} is not a `key=value` line")
        elif (earlier := first.setdefault(key, number)) != number:
            out.append(f"{label}: line {number} repeats the key of line {earlier}")
    return out


def ciphertext_problems(label: str, text: str) -> list[str]:
    """Each line of the sealed file `label` that is neither ciphertext nor SOPS's own metadata.

    A line is named by its key or its number, never by its value.
    """
    out = _stray_lines(label, text)
    for key, value in sorted(dotenv_pairs(text).items()):
        if key.startswith("sops_"):
            if not is_sops_metadata(key, value):
                out.append(f"{label}: {key} is a `sops_` line SOPS does not write")
        elif not (value.startswith("ENC[") and value.endswith("]")):
            out.append(f"{label}: {key} is not SOPS ciphertext")
    return out


def file_recipients(text: str) -> set[str]:
    """The age recipients a sealed file's metadata records."""
    return {
        value
        for key, value in dotenv_pairs(text).items()
        if re.fullmatch(r"sops_age__list_\d+__map_recipient", key)
    }
