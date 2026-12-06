"""Kana -> Hepburn romaji, used to sanity-check LLM name romanizations.

Kanji have many readings and need a dictionary, but the hiragana in a stage
name (小野坂ゆいか, 天馬ゆい, 楓ふうあ) can only be read one way. If a model's
"romanization" does not contain that reading, it translated the meaning
instead (ゆいか read as かゆい -> "Is Itchy") and must be rejected.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Optional

_BASE = {
    "あ": "a", "い": "i", "う": "u", "え": "e", "お": "o",
    "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko",
    "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go",
    "さ": "sa", "し": "shi", "す": "su", "せ": "se", "そ": "so",
    "ざ": "za", "じ": "ji", "ず": "zu", "ぜ": "ze", "ぞ": "zo",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "だ": "da", "ぢ": "ji", "づ": "zu", "で": "de", "ど": "do",
    "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi", "ふ": "fu", "へ": "he", "ほ": "ho",
    "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po",
    "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu", "よ": "yo",
    "ら": "ra", "り": "ri", "る": "ru", "れ": "re", "ろ": "ro",
    "わ": "wa", "ゐ": "i", "ゑ": "e", "を": "o", "ん": "n", "ゔ": "vu",
    "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o",
    "ゃ": "ya", "ゅ": "yu", "ょ": "yo", "ゎ": "wa",
}
_SMALL_Y = {"ゃ": "a", "ゅ": "u", "ょ": "o"}
_SMALL_V = {"ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o"}

_HIRA_RUN = re.compile(r"[ぁ-ゖー]+")
_KANJI = r"[㐀-䶿一-鿿豈-﫿々]"
_KANJI_THEN_HIRA = re.compile(rf"^({_KANJI}+)([ぁ-ゖー]+)$")


def kana_to_romaji(kana: str) -> str:
    """Hepburn romaji of a hiragana (or katakana) string."""
    s = "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in kana)
    out: list[str] = []
    i = 0
    double = False
    while i < len(s):
        c = s[i]
        nxt = s[i + 1] if i + 1 < len(s) else ""
        if c == "っ":
            double = True
            i += 1
            continue
        if c == "ー":
            i += 1
            continue
        syl = _BASE.get(c, "")
        if nxt in _SMALL_Y and syl.endswith("i") and len(syl) > 1:
            stem = syl[:-1]                       # き -> k, し -> sh, ち -> ch, じ -> j
            syl = (stem if stem in ("sh", "ch", "j") else stem + "y") + _SMALL_Y[nxt]
            i += 1
        elif nxt in _SMALL_V and len(syl) > 1:
            syl = syl[:-1] + _SMALL_V[nxt]        # ふぁ -> fa, てぃ -> ti
            if syl.startswith("ts") and len(syl) == 3:
                syl = "ts" + _SMALL_V[nxt]
            i += 1
        if double and syl:
            syl = ("t" if syl.startswith("ch") else syl[0]) + syl
        double = False
        out.append(syl)
        i += 1
    return "".join(out)


def _fold(s: str) -> str:
    """Spelling-insensitive form: macrons, long vowels, m/n before labials."""
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if "a" <= c <= "z")
    s = re.sub(r"(?<=o)[uoh](?![aeiou])", "", s)        # ou / oo / oh -> o
    s = re.sub(r"([aeiu])\1", r"\1", s)                 # aa ii uu ee -> single
    s = re.sub(r"m(?=[bpm])", "n", s)
    return s


def matches_reading(name_ja: Optional[str], en: Optional[str]) -> bool:
    """False when ``en`` cannot be a romanization of ``name_ja``: some
    hiragana part of the Japanese name is missing from it. Names without
    hiragana (kanji / katakana only) cannot be checked and pass."""
    if not name_ja or not en:
        return bool(en)
    have = _fold(en)
    for run in _HIRA_RUN.findall(name_ja):
        r = _fold(kana_to_romaji(run))
        if len(r) >= 2 and r not in have:
            return False
    return True


def reading_hint(name_ja: str) -> Optional[str]:
    """``ゆいか = Yuika`` for every hiragana part, to steer a retry."""
    parts = [f"{run} = {display(kana_to_romaji(run))}" for run in _HIRA_RUN.findall(name_ja or "")
             if len(run) >= 2]
    return "; ".join(parts) or None


def display(romaji: str) -> str:
    """Romaji as JAV databases print names: no doubled long vowels."""
    s = re.sub(r"ou(?![aeiou])", "o", romaji)
    s = re.sub(r"uu", "u", s)
    return s[:1].upper() + s[1:]


def split_kanji_kana(name_ja: str) -> Optional[tuple[str, str]]:
    """小野坂ゆいか -> (小野坂, ゆいか): kanji family name + hiragana given
    name, the commonest stage-name shape."""
    m = _KANJI_THEN_HIRA.match(name_ja or "")
    return (m.group(1), m.group(2)) if m else None


_ROMAJI_WORD = re.compile(
    r"^(?:(?:[kgsztdnhbpmr]?y?|sh|ch|ts|j|f|w|v)?[aeiou]|n|[kstpcg](?=[kstpc]))+$")


def looks_like_romaji(word: str) -> bool:
    """Is ``word`` a plausible Hepburn spelling (``Onosaka`` yes, ``Itchy`` no)?"""
    w = _fold(word)
    return bool(w) and bool(_ROMAJI_WORD.match(w))


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _close(a: str, b: str) -> bool:
    a, b = _fold(a), _fold(b)
    if a == b:
        return True
    return _lev(a, b) <= (1 if min(len(a), len(b)) <= 5 else 2)


_WORD_PAIR = re.compile(r"\b([A-Z][A-Za-zÀ-ɏ']+)\s+([A-Z][A-Za-zÀ-ɏ']+)\b")


def fix_cast_names(text: Optional[str], names: list[str]) -> Optional[str]:
    """Spell cast names in English text the way Hana names the actress.

    Titles from providers or the LLM often garble a name ("Yuka Onosaka" for
    Onosaka Yuika) or flip its order. A two-word name is rewritten when one
    word matches exactly and the other is a near-miss, in either order."""
    if not text:
        return text
    for name in names:
        parts = (name or "").split()
        if len(parts) != 2 or not all(len(p) >= 3 for p in parts):
            continue
        a, b = parts

        def repl(m: re.Match) -> str:
            x, y = m.group(1), m.group(2)
            for p, q in ((a, b), (b, a)):
                if (_fold(x) == _fold(p) and _close(y, q)) or (_fold(y) == _fold(q) and _close(x, p)):
                    return name
            return m.group(0)
        text = _WORD_PAIR.sub(repl, text)
    return text
