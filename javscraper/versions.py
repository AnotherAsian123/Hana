"""Canonical ID normalization and variant-suffix handling.

A JAV release number has several surface forms:

  standard : LETTERS-NUMBER        e.g. SSNI-672
  no-sep   : LETTERSNUMBER         e.g. SSNI672
  dotted   : LETTERS.NUMBER        e.g. SSNI.672
  mixed    : [A-Za-z0-9.-]+-NUMBER e.g. fc2ppv-1234567 (FC2-PPV)

Variant suffixes are *appended to the number*:

  SSNI-672U    -> uncensored
  SSNI-672LTX  -> AI-enhanced
  SSNI-6724K   -> 4K
  SSNI-672U4K  -> both

Because ``4K`` begins with a digit, a naive "take the trailing digit run"
would swallow it (``6724`` + ``K``). We resolve that by first peeling *known*
suffix tokens off the end (longest first) while a digit still remains, and
only then taking the trailing digit run as the number.

The studio is everything before the number, cleaned of trailing separators.
This keeps ``fc2-ppv-1234567`` -> studio ``FC2-PPV``, number ``1234567``.
"""
from __future__ import annotations

import re

from .models import CanonicalId

# Known variant suffixes, longest first so "LTX"/"4K" are tried before "U".
KNOWN_SUFFIXES: tuple[str, ...] = ("LTX", "4K", "UNC", "U")

# a trailing run of digits is the release number
_TRAILING_NUM = re.compile(r"(\d+)$")


def _has_digit(s: str) -> bool:
    return any(ch.isdigit() for ch in s)


def _peel_suffixes(text: str) -> tuple[str, list[str]]:
    """Peel known suffix tokens off the end of ``text`` (longest first).

    Stops as soon as no known suffix matches, or peeling would remove the last
    digit (i.e. there is no number left). Returns ``(remainder, [suffixes])``
    with suffixes in left-to-right (i.e. reading) order.
    """
    number = text
    suffixes: list[str] = []
    while True:
        best: str | None = None
        for suffix in KNOWN_SUFFIXES:
            if number.endswith(suffix) and _has_digit(number[: -len(suffix)]):
                best = suffix
                break
        if best is None:
            break
        number = number[: -len(best)]
        suffixes.insert(0, best)
    return number, suffixes


def normalize(raw: str) -> CanonicalId:
    """Parse a raw string into a :class:`CanonicalId`.

    Raises ``ValueError`` if no studio + number can be found.
    """
    if raw is None:
        raise ValueError("empty id")
    text = str(raw).strip().upper()
    if not text:
        raise ValueError("empty id")

    text, suffixes = _peel_suffixes(text)

    m = _TRAILING_NUM.search(text)
    if m is None:
        raise ValueError(f"no release number in {raw!r}")
    number = m.group(1)
    studio = text[: m.start()].strip(" .-_")

    if not studio or not any(c.isalpha() for c in studio):
        raise ValueError(f"no studio code in {raw!r}")

    return CanonicalId(base_id=f"{studio}-{number}", suffixes=tuple(suffixes))


def matches(raw: str) -> bool:
    """True if ``raw`` is a parseable JAV id."""
    try:
        normalize(raw)
        return True
    except ValueError:
        return False


def find_in_text(text: str) -> str | None:
    """Return the first parseable JAV id found in free text, else ``None``.

    Useful for scanning filenames / paths for a release id. Splits on
    characters other than word chars and ``-`` so that hyphenated ids such as
    ``SSNI-672U4K`` stay intact.
    """
    if not text:
        return None
    tokens = [t for t in (s.strip() for s in re.split(r"[^\w\-]+", text)) if t]
    for i, token in enumerate(tokens):
        if matches(token):
            return token.upper()
        # "SSNI 672" -> "SSNI-672" (id split by a space in the filename)
        if i + 1 < len(tokens) and token.isalpha() and tokens[i + 1][0].isdigit():
            joined = f"{token}-{tokens[i + 1]}"
            if matches(joined):
                return joined.upper()
    return None
