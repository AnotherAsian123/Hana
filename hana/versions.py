"""Canonical ID extraction, normalization and variant-suffix handling.

A JAV release number turns up in filenames in many surface forms. All of
these must resolve to the same canonical work ``SSNI-672``:

    SSNI-672            ssni672           SSNI.672          SSNI_672
    SSNI-672-4K         SSNI-6724K        SSNI-672 4K       SSNI-672_4K
    SSNI-672-U          SSNI-672U         SSNI-672-UC       SSNI-672-C
    SSNI-672-LTX        SSNI-672LTX       SSNI-672U4K       SSNI-672-LTX-4K
    ssni00672           (FANZA content-id style, zero padded)
    hhd800.com@SSNI-672-U.mp4             [Thz.la]ssni-672.mp4
    SSNI-672-cd1.mp4    SSNI-672-pt2.mkv  (multi-part files)

Other families that are supported:

    FC2-PPV-1234567     FC2PPV-1234567    FC2-1234567
    HEYZO-1234
    123456-789          (Caribbeancom style)   123456_789 (1pondo style)
    300MIUM-123         259LUXU-1234      (digit-prefixed amateur labels)

Variant suffixes (``U``, ``LTX``, ``4K``, ``C`` ...) are *not* part of the
identity. They are returned separately so every version of a title links to a
single metadata record, and are stored in the ``variants`` table.

The parser is regex-based with explicit backtracking, so ``SSNI-6724K`` is
read as ``SSNI-672`` + ``4K`` rather than ``SSNI-6724`` + ``K``.
"""
from __future__ import annotations

import re
from typing import Optional

from .models import CanonicalId

# Variant suffix tokens -> human label. Order matters inside the regex
# alternation (longest first), so it is built from this list explicitly.
SUFFIX_LABELS: dict[str, str] = {
    "UNCENSORED": "Uncensored",
    "LEAKED": "Uncensored (leaked)",
    "LEAK": "Uncensored (leaked)",
    "LTX": "AI-enhanced (LTX)",
    "UNC": "Uncensored",
    "UHD": "4K",
    "FHD": "Full HD",
    "4K": "4K",
    "8K": "8K",
    "UC": "Uncensored + Chinese subtitles",
    "CH": "Chinese subtitles",
    "HD": "HD",
    "U": "Uncensored",
    "C": "Chinese subtitles",
}
# kept for backwards compatibility with older imports
KNOWN_SUFFIXES: tuple[str, ...] = tuple(SUFFIX_LABELS)

_SUFFIX_ALT = "|".join(sorted(SUFFIX_LABELS, key=len, reverse=True))
_SEP = r"[-_ .]"

# Tokens that look like ids but are media/codec/site noise.
_JUNK_STUDIOS = {
    "MP", "AVC", "HEVC", "AAC", "DTS", "DDP", "FPS", "BD", "WEB", "HDR",
    "CD", "PART", "PT", "DISC", "X", "H", "CHS", "CHT", "SUB", "SUBS",
    "VOL", "EP", "S", "E", "BIT", "HZ", "KBPS", "MBPS", "AV",
}

# Remove domain names (hhd800.com, thz.la ...) and the "site@" prefix that
# release groups stick on the front of filenames. ``{2,}`` keeps single-char
# junk out but still catches two-letter TLDs.
_DOMAIN = re.compile(
    r"[A-Z0-9][A-Z0-9-]*\.(?:COM|NET|ORG|CC|TV|ME|LA|XYZ|VIP|CLUB|IO|INFO|TOP|"
    r"CN|JP|TO|SU|IN|WS|LIVE|FUN|SITE|ONLINE|LINK|APP|ONE|BEST)(?![A-Z0-9])")
_AT_PREFIX = re.compile(r"^[^@\s/\\]*@")
# Resolution / codec tokens that would otherwise parse as LETTERS-NUMBER.
_NOISE = re.compile(
    r"(?<![A-Z0-9])(?:\d{3,4}P|[HX]\.?26[45]|HEVC|AVC|AAC\d?(?:\.\d)?|"
    r"DDP?\d(?:\.\d)?|\d{2,3}FPS|10BIT|8BIT|HDR10\+?|DTS(?:-HD)?)(?![A-Z0-9])")
# trailing media extension
_EXT = re.compile(r"\.(?:MP4|MKV|AVI|WMV|MOV|TS|M2TS|M4V|RMVB|FLV|ISO|STRM|NFO|JPG|PNG)$")

_ID_RE = re.compile(
    r"(?<![A-Z0-9])"
    r"(?:"
    # FC2 family: FC2-PPV-1234567, FC2PPV1234567, FC2-1234567
    r"(?P<fc2>FC2)" + _SEP + r"?(?:PPV" + _SEP + r"?)?(?P<fc2num>\d{5,8})"
    r"|(?P<heyzo>HEYZO)" + _SEP + r"?(?P<heyzonum>\d{3,5})"
    # Caribbeancom / 1pondo / 10musume / Pacopacomama: 123456-789 / 123456_789
    r"|(?P<d6>\d{6})(?P<d6sep>[-_])(?P<d6b>\d{2,4})"
    # standard: SSNI-672, optional digit-prefixed amateur label: 300MIUM-123
    r"|(?P<studio>\d{0,3}[A-Z]{2,8})(?P<sep>" + _SEP + r"?)(?P<num>\d{2,6})"
    r")"
    r"(?P<tail>(?:" + _SEP + r"?(?:" + _SUFFIX_ALT + r"))*)"
    r"(?P<parttail>" + _SEP + r"?(?:CD|PT|PART|DISC)" + _SEP + r"?\d{1,2})?"
    r"(?![A-Z0-9])"
)
_TAIL_TOKEN = re.compile(_SUFFIX_ALT)


def _clean(text: str) -> str:
    t = str(text).strip().upper()
    t = _EXT.sub("", t)
    t = _AT_PREFIX.sub("", t)
    t = _DOMAIN.sub(" ", t)
    t = _NOISE.sub(" ", t)
    return t


def _split_tail(tail: str) -> tuple[str, ...]:
    if not tail:
        return ()
    out: list[str] = []
    for tok in re.split(_SEP, tail):
        if not tok:
            continue
        # a token may hold several glued suffixes, e.g. "U4K" or "LTX4K"
        pos = 0
        while pos < len(tok):
            m = _TAIL_TOKEN.match(tok, pos)
            if not m:
                break
            out.append(m.group(0))
            pos = m.end()
    # normalise synonyms
    canon = {"UNCENSORED": "U", "UNC": "U", "UHD": "4K", "CH": "C", "LEAKED": "LEAK"}
    seen: list[str] = []
    for s in out:
        s = canon.get(s, s)
        if s not in seen:
            seen.append(s)
    return tuple(seen)


def _pad(num: str) -> str:
    """``00672`` -> ``672``; ``012`` stays ``012``; ``1234`` stays."""
    if len(num) > 3 and num.startswith("0"):
        return str(int(num)).zfill(3)
    return num


def _candidate(m: re.Match) -> tuple[int, CanonicalId]:
    """Turn a regex match into (score, CanonicalId)."""
    suffixes = _split_tail(m.group("tail") or "")
    part = None
    if m.group("parttail"):
        part = re.sub(r"\D", "", m.group("parttail")) or None
    if m.group("fc2"):
        return 50, CanonicalId(f"FC2-PPV-{m.group('fc2num')}", suffixes, part)
    if m.group("heyzo"):
        return 50, CanonicalId(f"HEYZO-{m.group('heyzonum')}", suffixes, part)
    if m.group("d6"):
        return 30, CanonicalId(
            f"{m.group('d6')}{m.group('d6sep')}{m.group('d6b')}", suffixes, part)
    studio = m.group("studio")
    letters = re.sub(r"^\d+", "", studio)
    if letters in _JUNK_STUDIOS:
        return -100, CanonicalId("", ())
    score = 10
    if m.group("sep"):
        score += 10          # explicit separator: much more likely a real id
    if 3 <= len(m.group("num")) <= 5:
        score += 5
    if 3 <= len(letters) <= 5:
        score += 3
    return score, CanonicalId(f"{studio}-{_pad(m.group('num'))}", suffixes, part)


def extract(text: str) -> Optional[CanonicalId]:
    """Find the best release id in free text (filename, path, title).

    Paths are searched from the file name outwards, so a generic file name
    (``movie.mp4``) inside a ``SSNI-672`` folder still resolves.
    """
    if not text or not str(text).strip():
        return None
    parts = [p for p in re.split(r"[\\/]", str(text)) if p.strip()]
    for part in reversed(parts or [str(text)]):
        cid = _extract_one(part)
        if cid is not None:
            return cid
    return None


def _extract_one(text: str) -> Optional[CanonicalId]:
    cleaned = _clean(text)
    best: Optional[tuple[int, int, CanonicalId]] = None
    for i, m in enumerate(_ID_RE.finditer(cleaned)):
        score, cid = _candidate(m)
        if score < 0 or not cid.base_id:
            continue
        # earlier matches win ties (filenames lead with the id)
        key = (score, -i)
        if best is None or key > best[:2]:
            best = (score, -i, cid)
    return best[2] if best else None


def normalize(raw: str) -> CanonicalId:
    """Parse a raw id (or a filename containing one) into a CanonicalId.

    Raises ``ValueError`` if no id can be found.
    """
    if raw is None or not str(raw).strip():
        raise ValueError("empty id")
    cid = extract(str(raw))
    if cid is None:
        raise ValueError(f"no release id in {raw!r}")
    return cid


def matches(raw: str) -> bool:
    """True if ``raw`` contains a parseable JAV id."""
    try:
        normalize(raw)
        return True
    except ValueError:
        return False


def find_in_text(text: str) -> Optional[str]:
    """Return the id (base + suffixes, e.g. ``SSNI-672U``) found in free
    text, or ``None``. Kept for API compatibility; prefer :func:`extract`."""
    cid = extract(text)
    return cid.full() if cid else None


def suffix_label(suffix: str) -> str:
    return SUFFIX_LABELS.get(suffix.upper(), suffix.upper())
