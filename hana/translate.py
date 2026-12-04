"""JP/CN -> EN translation via LocalAI (OpenAI-compatible), with caching.

Order of preference for every field:

1. English supplied by a provider (JavBus /en/ genre + star names, ThePornDB
   tags, performers and descriptions) — exact and free.
2. The closed-set genre dictionary (``genre_dict.json``) for genres.
3. The DB cache (keyed by source-text hash + kind) — anything translated
   once is never sent to the model again.
4. LocalAI. Genres are sent as one batched JSON request per release; titles,
   overviews and studio/label/series names one call each; actress names are
   romanized with the kana reading as a hint when FANZA provides it.

Notes for Gemma-family models on LocalAI:
- Gemma chat templates have no ``system`` role, so instructions are sent in
  the user turn (works with every template).
- Any ``<think>...</think>`` / reasoning preamble is stripped.
- Requests are serialized (``llm_concurrency``, default 1) so a single GPU
  is not thrashed during batch scrapes.
- If the configured model name is not loaded, the closest model reported by
  ``/v1/models`` is used and a warning is logged.

Outputs that still contain Japanese/Chinese characters are retried once with
a stricter prompt and otherwise discarded (left for the backfill pass) rather
than stored as a bad "translation".
"""
from __future__ import annotations

import asyncio
import json
import os
import logging
import re
from typing import Any, Optional

import httpx

from . import romaji
from .config import Config, TranslateConfig, resolve_path
from .db import Database
from .models import has_cjk, text_hash

log = logging.getLogger("hana.translate")

# English tag names some providers use for the same genre -> the name the
# rest of the library uses (JavDB's English UI in particular). Applied to
# English names too, so the same genre is not listed twice in Jellyfin.
GENRE_RENAMES: dict[str, str] = {
    "Blow": "Blowjob", "Blow Job": "Blowjob", "Beautiful Girl Movie": "Beautiful Girl",
    "Huge Butt": "Big Ass", "Big Butt": "Big Ass", "Solowork": "Featured Actress",
    "Solo Work": "Featured Actress", "Facials": "Facial", "Big Breasts": "Big Tits",
    "Nasty, Hardcore": "Hardcore", "Female College Student": "College Student",
    "Married Woman, Housewife": "Married Woman", "Subjectivity": "POV",
    "Threesome / Foursome": "Threesome / Foursome", "Over 4 Hours": "Over 4 Hours",
}

# Small built-in seed; genre_dict.json (shipped next to config.yaml) is the
# authoritative, user-extendable map and is merged over this.
DEFAULT_GENRE_DICT: dict[str, str] = {
    "ハイビジョン": "HD", "4K": "4K", "VR専用": "VR Only", "独占配信": "Exclusive Distribution",
    "単体作品": "Featured Actress", "巨乳": "Big Tits", "中出し": "Creampie",
    "美少女": "Beautiful Girl", "痴女": "Slut", "人妻・主婦": "Married Woman",
    "熟女": "Mature Woman", "フェラ": "Blowjob", "騎乗位": "Cowgirl", "潮吹き": "Squirting",
    "デビュー作品": "Debut Production", "ベスト・総集編": "Best / Omnibus",
    "4時間以上作品": "Over 4 Hours", "スレンダー": "Slender", "美乳": "Beautiful Breasts",
    "女子校生": "School Girls", "制服": "Uniform", "コスプレ": "Cosplay", "OL": "Office Lady",
    "ナース・看護婦": "Nurse", "女教師": "Female Teacher", "メイド": "Maid", "ギャル": "Gal",
    "素人": "Amateur", "ナンパ": "Picking Up Girls", "企画": "Variety", "アナル": "Anal",
    "レズビアン": "Lesbian", "主観": "POV", "手コキ": "Handjob", "パイズリ": "Titty Fuck",
    "顔射": "Facial", "ぶっかけ": "Bukkake", "3P・4P": "Threesome / Foursome", "乱交": "Orgy",
    "寝取り・寝取られ・NTR": "Cuckold (NTR)", "ドラマ": "Drama", "サンプル動画": "Sample Video",
    "単體作品": "Featured Actress", "高畫質": "HD", "中文字幕": "Chinese Subtitles",
    "無碼": "Uncensored", "無修正": "Uncensored", "字幕": "Subtitles",
}

_THINK = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.S | re.I)
# a reasoning block that was cut off before its closing tag
_THINK_OPEN = re.compile(r"<(think|thinking|reasoning)>.*\Z", re.S | re.I)
_LEADS = re.compile(r"^\s*(?:english(?: translation)?|translation|title|name|answer)\s*[:：]\s*", re.I)
_MASK_NOTE = ("Japanese adult titles often mask words with ○ ● ◯ ※ or ＊ (e.g. 中●し = 中出し); "
              "infer the intended word. ")


def _clean_output(s: str) -> str:
    s = _THINK.sub("", s or "")
    s = _THINK_OPEN.sub("", s)
    s = re.sub(r"^```(?:\w+)?\s*|\s*```$", "", s.strip())
    s = _LEADS.sub("", s.strip())
    s = s.strip().strip('"“”「」『』').strip()
    return s


_CJK_ANY = re.compile(r"[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]+")
_NAME_OK = re.compile(r"^[A-Za-z\u00C0-\u024F][A-Za-z\u00C0-\u024F.'\- ]{0,40}$")


def clean_name_reply(s: str) -> Optional[str]:
    """Pull a romanized name out of a chatty model reply.

    Models often echo the original: ``Shizuha Takimoto (瀧本雫葉)``,
    ``瀧本雫葉 -> Shizuha Takimoto``, ``Romanized name: Shizuha Takimoto``.
    Returns ``None`` unless a plausible 1-4 word latin name remains."""
    s = _clean_output(s or "")
    if not s:
        return None
    s = s.splitlines()[0].strip()
    if "->" in s or "→" in s or "=>" in s:
        s = re.split(r"->|→|=>", s)[-1]
    s = re.sub(r"[(（\[［【][^)）\]］】]*[)）\]］】]", " ", s)       # bracketed echoes
    s = re.sub(r"^(?:romanized|romaji|english|name|answer)(?:\s+name)?\s*[:：]\s*", "", s.strip(),
               flags=re.I)
    s = _CJK_ANY.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" \t.,;:-–—\"'“”「」*_`")
    if not s or not _NAME_OK.match(s) or len(s.split()) > 4:
        return None
    return " ".join(w[:1].upper() + w[1:] if w.islower() else w for w in s.split())


def _extract_json(s: str) -> Optional[Any]:
    s = _clean_output(s)
    for opener, closer in (("{", "}"), ("[", "]")):
        a, b = s.find(opener), s.rfind(closer)
        if a != -1 and b > a:
            try:
                return json.loads(s[a:b + 1])
            except json.JSONDecodeError:
                continue
    return None


PROMPTS = {
    "title": ("You translate Japanese adult video (JAV) titles into natural, fluent English "
              "for a media library. Translate faithfully and explicitly — do not censor, "
              "soften, summarize or add commentary. Keep actress names romanized "
              "(given name first). Keep release codes unchanged. " + _MASK_NOTE +
              "Reply with the English title only, on one line."),
    "overview": ("You translate Japanese adult video (JAV) plot descriptions into natural "
                 "English. Translate faithfully and explicitly — do not censor, summarize or "
                 "add commentary. " + _MASK_NOTE +
                 "Reply with the English text only."),
    "name": ("Romanize this Japanese AV actress/director name into the standard English form "
             "used by JAV databases: modified Hepburn, given name first, family name last, "
             "capitalized (e.g. 三上悠亜 -> Yua Mikami, 河北彩花 -> Saika Kawakita). If the name "
             "is a single stage name, romanize it as-is. Reply with the romanized name only."),
    "studio": ("Give the English name of this Japanese adult video studio, label or series. "
               "Use the official English/romanized brand name if one exists (e.g. エスワン "
               "ナンバーワンスタイル -> S1 NO.1 STYLE, ムーディーズ -> MOODYZ), otherwise translate it. "
               "Reply with the name only."),
    "genre": ("Translate each Japanese/Chinese adult video genre tag into the short English "
              "genre name used by JAV databases (Title Case, 1-4 words, explicit terms are "
              "fine). Reply with ONLY a JSON object mapping each input tag to its English name."),
}


class Translator:
    def __init__(self, cfg: TranslateConfig, db: Database,
                 genre_dict: Optional[dict[str, str]] = None,
                 root_cfg: Optional[Config] = None):
        self.cfg = cfg
        self.db = db
        self.genre = dict(DEFAULT_GENRE_DICT)
        self.genre.update(GENRE_RENAMES)
        self._genre_lower: dict[str, str] = {}
        if genre_dict is not None:
            self.genre.update(genre_dict)
        else:
            self._load_genre_dict_file(root_cfg)
        self._reindex()
        self._sem = asyncio.Semaphore(max(1, int(cfg.llm_concurrency or 1)))
        self._model: Optional[str] = None
        self._client: Optional[httpx.AsyncClient] = None
        self.stats = {"llm_calls": 0, "llm_failures": 0, "cache_hits": 0, "dict_hits": 0}
        self._thinking_kwargs_ok = True
        self._reasoning_seen = False
        self.last_reply: dict = {}

    # ---- setup ----------------------------------------------------------

    def _load_genre_dict_file(self, root_cfg: Optional[Config]) -> None:
        """Bundled genre_dict.json first, then the user's copy (appdata) on
        top: new built-in entries reach existing installs, user edits win."""
        bundled = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "genre_dict.json")
        user = resolve_path(root_cfg or Config(), self.cfg.genre_dict) if self.cfg.genre_dict else None
        paths = [p for p in dict.fromkeys([bundled, user]) if p and os.path.exists(p)]
        if not paths:
            log.warning("genre dictionary %r not found; using built-in seed only",
                        self.cfg.genre_dict)
        for path in paths:
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    self.genre.update({k: v for k, v in data.items() if isinstance(v, str)})
                    log.info("loaded %d genre translations from %s", len(data), path)
            except Exception as exc:  # pragma: no cover
                log.warning("could not load genre dict %s: %s", path, exc)

    def normalize_genre(self, name: str) -> str:
        """Map an English genre to the library's canonical name
        ("Blow" -> "Blowjob"); unknown names are returned unchanged."""
        n = (name or "").strip()
        return self._genre_lower.get(n.lower(), n) if n and not has_cjk(n) else n

    def _reindex(self) -> None:
        self._genre_lower = {k.strip().lower(): v for k, v in self.genre.items()}

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.cfg.llm_base_url.rstrip("/"),
                headers={"Authorization": f"Bearer {self.cfg.llm_api_key}"},
                timeout=httpx.Timeout(self.cfg.llm_timeout, connect=10.0),
                trust_env=False)   # LAN call: never via a proxy
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def llm_enabled(self) -> bool:
        return bool(self.cfg.enabled and self.cfg.llm_base_url)

    async def list_models(self) -> list[str]:
        r = await self._http().get("/models")
        r.raise_for_status()
        return [m.get("id") for m in (r.json().get("data") or []) if m.get("id")]

    async def resolve_model(self) -> str:
        if self._model:
            return self._model
        want = self.cfg.llm_model
        if not self.cfg.llm_model_autodetect:
            self._model = want
            return want
        try:
            models = await self.list_models()
        except Exception as exc:
            log.warning("LocalAI /models unavailable (%s); using %r as configured", exc, want)
            return want     # not cached: retry discovery next time
        self._model = pick_model(want, models)
        if self._model != want:
            log.warning("model %r not loaded in LocalAI; using closest match %r (available: %s)",
                        want, self._model, ", ".join(models))
        return self._model

    async def health(self) -> dict:
        out: dict[str, Any] = {"enabled": self.llm_enabled, "url": self.cfg.llm_base_url,
                               "configured_model": self.cfg.llm_model}
        if not self.llm_enabled:
            return out
        try:
            out["available_models"] = await self.list_models()
            out["model"] = await self.resolve_model()
            out["reachable"] = True
            sample = await self._chat(PROMPTS["title"], "巨乳の女教師", max_tokens=64)
            out["sample"] = {"巨乳の女教師": sample}
            out["last_reply"] = self.last_reply
            out["thinking"] = {"disable_requested": self.cfg.llm_disable_thinking,
                               "template_switch_accepted": self._thinking_kwargs_ok,
                               "model_reasons": self._reasoning_seen}
        except Exception as exc:
            out["reachable"] = False
            out["error"] = str(exc)
        out["stats"] = self.stats
        return out

    # ---- low level ------------------------------------------------------

    async def _chat(self, instructions: str, text: str, *, max_tokens: Optional[int] = None,
                    json_mode: bool = False) -> Optional[str]:
        model = await self.resolve_model()
        budget = max_tokens or self.cfg.llm_max_tokens
        if self._reasoning_seen:
            budget += self.cfg.llm_reasoning_budget
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": f"{instructions}\n\n{text}"}],
            "temperature": self.cfg.llm_temperature,
            "max_tokens": budget,
            "stream": False,
        }
        if self.cfg.llm_disable_thinking and self._thinking_kwargs_ok:
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        payload.update(self.cfg.llm_extra_body or {})
        escalated = False
        transient_retry = False
        async with self._sem:
            for _ in range(5):
                try:
                    self.stats["llm_calls"] += 1
                    r = await self._http().post("/chat/completions", json=payload)
                    if r.status_code in (400, 422) and "chat_template_kwargs" in payload:
                        # server does not accept the template switch: drop it for good
                        log.info("LocalAI rejected chat_template_kwargs; continuing without it")
                        self._thinking_kwargs_ok = False
                        payload.pop("chat_template_kwargs", None)
                        continue
                    if r.status_code >= 500 and not transient_retry:
                        transient_retry = True
                        await asyncio.sleep(2)
                        continue
                    r.raise_for_status()
                    choice = r.json()["choices"][0]
                    msg = choice.get("message") or {}
                    content = msg.get("content") or ""
                    reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
                    finish = choice.get("finish_reason")
                    if reasoning or "<think" in content.lower():
                        self._reasoning_seen = True
                    self.last_reply = {"finish_reason": finish, "max_tokens": payload["max_tokens"],
                                       "content_chars": len(content), "reasoning_chars": len(reasoning),
                                       "content": content[:300]}
                    cleaned = _clean_output(content)
                    if not cleaned and finish == "length" and not escalated:
                        # cut off while still reasoning: retry with headroom
                        escalated = True
                        payload["max_tokens"] = payload["max_tokens"] + self.cfg.llm_reasoning_budget
                        continue
                    if not cleaned:
                        return None
                    return content if json_mode else cleaned
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if not transient_retry:
                        transient_retry = True
                        await asyncio.sleep(2)
                        continue
                    self.stats["llm_failures"] += 1
                    log.warning("LocalAI request failed: %s", exc)
                    return None
                except Exception as exc:
                    self.stats["llm_failures"] += 1
                    log.warning("LocalAI request failed: %s", exc)
                    return None
        return None

    def _cache_get(self, text: str, key: str) -> Optional[str]:
        row = self.db.get_translation(text_hash(text, key))
        if row and row.get("target"):
            self.stats["cache_hits"] += 1
            return row["target"]
        return None

    def _cache_put(self, text: str, key: str, target: str, via: str) -> None:
        self.db.put_translation(text, key, target, self.cfg.target_lang, via)

    # ---- public API -----------------------------------------------------

    def translate_genre(self, term: str, lang: str = "ja") -> str:
        """Dictionary/cache lookup only (sync). Returns the term itself when
        unknown — use :meth:`translate_genres` to fill gaps via the LLM."""
        term = (term or "").strip()
        if not term:
            return term
        hit = self.genre.get(term) or self._genre_lower.get(term.lower())
        if hit:
            self.stats["dict_hits"] += 1
            return hit
        cached = self._cache_get(term, lang) or self._cache_get(term, "genre")
        return cached or term

    async def translate_genres(self, terms: list[str]) -> dict[str, str]:
        """Translate genre tags; dictionary + cache first, one batched LLM
        call for the rest. Returns {term: english} for terms resolved."""
        out: dict[str, str] = {}
        todo: list[str] = []
        for t in dict.fromkeys(x.strip() for x in terms if x and x.strip()):
            if not has_cjk(t):
                out[t] = t
                continue
            hit = self.translate_genre(t)
            if hit != t:
                out[t] = hit
            else:
                todo.append(t)
        if not todo or not (self.llm_enabled and self.cfg.genres):
            return out
        reply = await self._chat(PROMPTS["genre"], json.dumps(todo, ensure_ascii=False),
                                 json_mode=True,
                                 max_tokens=min(self.cfg.llm_max_tokens, 40 + 24 * len(todo)))
        data = _extract_json(reply or "")
        if isinstance(data, list) and len(data) == len(todo):
            data = dict(zip(todo, data))
        if isinstance(data, dict):
            for t in todo:
                v = data.get(t)
                if isinstance(v, str):
                    v = _clean_output(v)
                    if v and not has_cjk(v) and len(v) <= 60:
                        out[t] = v
                        self._cache_put(t, "genre", v, "llm")
                        log.info("genre via LLM: %s -> %s (add to genre_dict.json to pin it)", t, v)
        # anything the batch missed: one-by-one
        for t in todo:
            if t not in out:
                v = await self.translate(t, kind="genre_single")
                if v and v != t:
                    out[t] = v
        return out

    async def translate(self, text: str, lang: str = "ja", kind: str = "title",
                        hint: Optional[str] = None) -> Optional[str]:
        """Translate free text. Returns ``None`` when no trustworthy English
        could be produced (caller keeps the original and retries later)."""
        text = (text or "").strip()
        if not text:
            return None
        if not has_cjk(text):
            return text
        key = f"{kind}:{lang}"
        cached = self._cache_get(text, key)
        if cached and (kind != "name" or plausible_name(text, cached)):
            return cached
        if not self.llm_enabled:
            return None
        if kind == "name":
            return await self._romanize_name(text, key, hint)
        if kind == "genre_single":
            instructions = PROMPTS["genre"].replace(
                "Reply with ONLY a JSON object mapping each input tag to its English name.",
                "Reply with the English genre name only.")
        else:
            instructions = PROMPTS.get(kind, PROMPTS["title"])
        body = text if not hint else f"{text}\n(reading: {hint})"
        limit = {"title": 160, "name": 32, "studio": 48, "genre_single": 24}.get(kind)
        out = await self._chat(instructions, body, max_tokens=limit)
        if not out or has_cjk(out):
            out = await self._chat(instructions + " The answer MUST be written in English "
                                   "(Latin letters) only.", body, max_tokens=limit)
        if not out or has_cjk(out):
            return None
        if kind != "overview":
            out = out.splitlines()[0].strip()
        if len(out) > max(4 * len(text) + 80, 200) and kind != "overview":
            return None
        self._cache_put(text, key, out, "llm")
        return out


    async def _romanize_name(self, text: str, key: str, hint: Optional[str]) -> Optional[str]:
        """Romanize a name by sound, never by meaning. Each answer is checked
        against the name's kana (小野坂ゆいか must contain "yuika"; the model
        once read ゆいか as かゆい and answered "Is Itchy")."""
        instructions = PROMPTS["name"]
        body = text if not hint else f"{text}\n(reading: {hint})"
        out = clean_name_reply(await self._chat(instructions, body, max_tokens=32) or "")
        if not plausible_name(text, out):
            if out:
                log.info("rejected romanization %r for %s", out, text)
            guide = romaji.reading_hint(text)
            strict = instructions + (" Romanize by SOUND only - never translate the meaning. "
                                     "Answer in Latin letters only.")
            body2 = f"{text}\n(reading: {hint or guide})" if (hint or guide) else text
            out = clean_name_reply(await self._chat(strict, body2, max_tokens=32) or "")
        if not plausible_name(text, out):
            if out:
                log.info("rejected romanization %r for %s", out, text)
            out = await self._compose_name(text)
        if not out:
            return None
        self._cache_put(text, key, out, "llm")
        return out

    async def _compose_name(self, text: str) -> Optional[str]:
        """Last resort for kanji family name + hiragana given name: the given
        name is read straight from its kana, the model only does the family
        name (``小野坂ゆいか`` -> ``Yuika Onosaka``)."""
        parts = romaji.split_kanji_kana(text)
        if not parts:
            return None
        family_ja, given_ja = parts
        given = romaji.display(romaji.kana_to_romaji(given_ja))
        ask = ("Give the standard romanized (Hepburn) READING of this Japanese family name, "
               "one word, Latin letters only. Never translate its meaning. ")
        family = clean_name_reply(await self._chat(ask, family_ja, max_tokens=16) or "")
        if not family or len(family.split()) != 1 or not romaji.looks_like_romaji(family):
            return None
        return f"{given} {family}"


def plausible_name(name_ja: str, en: Optional[str]) -> bool:
    """Could ``en`` be a romanization (not a translation) of ``name_ja``?"""
    if not en or has_cjk(en):
        return False
    if not romaji.matches_reading(name_ja, en):
        return False
    if re.search(r"[\u30a0-\u30ff]", name_ja):        # katakana: foreign stage names
        return True
    return all(romaji.looks_like_romaji(w) for w in re.split(r"[\s\-]+", en) if w)


def pick_model(want: str, models: list[str]) -> str:
    """Choose the LocalAI model id closest to ``want``."""
    if not models:
        return want
    if want in models:
        return want
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())  # noqa: E731
    w = norm(want)
    for m in models:
        if norm(m) == w or norm(re.sub(r"\.gguf$", "", m, flags=re.I)) == w:
            return m
    tokens = [t for t in re.split(r"[^a-z0-9]+", want.lower()) if len(t) > 1]

    def score(m: str) -> tuple[int, int]:
        ml = m.lower()
        return (sum(1 for t in tokens if t in ml), -len(m))

    best = max(models, key=score)
    return best if score(best)[0] > 0 else want
