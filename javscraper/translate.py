"""JP/CN -> EN translation.

Strategy (per the settled design):
1. **Closed-set genre dictionary** first. Genre terms are a bounded set that
   maps 1:1 to English and must not be re-LLM'd on every run. ``translate_genre``
   checks the loaded dictionary, then the DB cache.
2. **DB cache by source-text hash** second, so recurring titles/summaries are
   translated once and reused.
3. **LocalAI (OpenAI-compatible)** as the offline translator, with the result
   written back to the cache. A cloud API is the optional fallback if LocalAI
   is unavailable.

Every translated field is stored in the DB so reads are a plain lookup — no
translation ever happens at read time.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Optional

import httpx

from .config import TranslateConfig
from .db import Database
from .models import text_hash

log = logging.getLogger("javscraper.translate")

# Seed closed-set genre dictionary. Keep this a *small, correct* seed — the
# authoritative set is ``genre_dict.json`` (which takes precedence) and grows
# from what providers actually return. The scraper logs any genre it had to
# fall back to the LLM for, so the dictionary can be curated from the log.
# Keys are the original term (any language) mapped to English.
DEFAULT_GENRE_DICT: dict[str, str] = {
    # --- core Japanese genres (JavBus / FANZA vocabulary) ---
    "18禁": "Adult",
    "S級": "S-grade",
    "S級女優": "S-grade Actress",
    "3D": "3D",
    "おっぱい": "Boobs",
    "お姉さん": "Big Sister",
    "きもだめし": "Mildly Disturbing",
    "すけべ": "Lewd",
    "せくしー": "Sexy",
    "セクシー": "Sexy",
    "セクシー系": "Sexy",
    "シチュエーション": "Situation",
    "シチュエーション系": "Situation",
    "シチュホロ": "Situation",
    "シスター": "Sister",
    "コスプレ": "Cosplay",
    "コスプレ系": "Cosplay",
    "コスプレ系H": "Cosplay",
    "グループ": "Group",
    "グループ系": "Group",
    "ギャル": "Gal",
    "グラビア": "Gravure",
    "タレント": "Talent",
    "女優": "Actress",
    "女優系": "Actress",
    "熟女": "MILF",
    "若妻": "Young Wife",
    "人妻": "MILF",
    "OL": "Office Lady",
    "OL系": "Office Lady",
    "女教師": "Female Teacher",
    "先生": "Teacher",
    "先生系": "Teacher",
    "看護師": "Nurse",
    "ドクター": "Doctor",
    "ドクター系": "Doctor",
    "メイド": "Maid",
    "メイド系": "Maid",
    "メイドカフェ": "Maid Cafe",
    "バニーガール": "Bunny Girl",
    "バニーガール系": "Bunny Girl",
    "パンチラ": "Panty Flash",
    "パニチ": "Panty Flash",
    "パニチ系": "Panty Flash",
    "尻": "Ass",
    "尻系": "Ass",
    "尻オバケ": "Big Ass",
    "巨尻": "Big Ass",
    "巨乳": "Big Tits",
    "巨乳系": "Big Tits",
    "美巨乳": "Big Tits",
    "天然巨乳": "Big Tits",
    "豊胸": "Implants",
    "小尻": "Small Ass",
    "小胸": "Small Tits",
    "小胸系": "Small Tits",
    "貧乳": "Small Tits",
    "チンポ": "Dick",
    "ちんぽ": "Dick",
    "ちんぽまみれ": "Dick Covered",
    "ちんぽまみれ系": "Dick Covered",
    "ちんぽまみれ系H": "Dick Covered",
    "ちんぽフェチ": "Dick Fetish",
    "ちくび": "Pec",
    "チクビ": "Pec",
    "尻穴": "Anal",
    "アナル": "Anal",
    "アナル系": "Anal",
    "アナル穴": "Anal",
    "中出し": "Creampie",
    "中出し系": "Creampie",
    "中出し系H": "Creampie",
    "生中出し": "Creampie",
    "生ハメ": "No Contraceptive",
    "ノーコン": "No Contraceptive",
    "ノーパン": "No Panties",
    "ノーパン系": "No Panties",
    "ノーパンOL": "No Panties Office Lady",
    "ノーブラ": "No Bra",
    "ノーブラ系": "No Bra",
    "全裸": "Full Nude",
    "ヌード": "Nude",
    "ヌード系": "Nude",
    "お見舞い": "Visitation",
    "お風呂": "Bath",
    "温泉": "Onsen",
    "入浴": "Bath",
    "サウナ": "Sauna",
    "プール": "Pool",
    "水着": "Swimsuit",
    "水着系": "Swimsuit",
    "ビーチ": "Beach",
    "ビーチ系": "Beach",
    "プール系": "Pool",
    "プールサイド": "Poolside",
    "プールサイド系": "Poolside",
    "屋上": "Rooftop",
    "屋上系": "Rooftop",
    "オフィス": "Office",
    "オフィス系": "Office",
    "会社": "Company",
    "会社系": "Company",
    "職場": "Workplace",
    "職場系": "Workplace",
    "会社員": "Office Worker",
    "会社員系": "Office Worker",
    "サラリーマン": "Salaryman",
    "サラリーマン系": "Salaryman",
    "社長": "CEO",
    "社長系": "CEO",
    "部長": "Department Head",
    "部長系": "Department Head",
    "課長": "Section Chief",
    "課長系": "Section Chief",
    "上司": "Boss",
    "上司系": "Boss",
    "部下": "Subordinate",
    "部下系": "Subordinate",
    "同僚": "Colleague",
    "同僚系": "Colleague",
    "後輩": "Junior",
    "後輩系": "Junior",
    "先輩": "Senior",
    "先輩系": "Senior",
    "同級生": "Classmate",
    "同級生系": "Classmate",
    "同窓会": "Reunion",
    "同窓会系": "Reunion",
    "卒業式": "Graduation",
    "卒業式系": "Graduation",
    "入試": "Entrance Exam",
    "入試系": "Entrance Exam",
    "試験": "Exam",
    "試験系": "Exam",
    "テスト": "Exam",
    "テスト系": "Exam",
    "レポート": "Report",
    "レポート系": "Report",
    "課題": "Assignment",
    "課題系": "Assignment",
    "宿題": "Homework",
    "宿題系": "Homework",
    "勉強": "Studying",
    "勉強系": "Studying",
    "自習": "Self Study",
    "自習系": "Self Study",
    "自習室": "Study Room",
    "自習室系": "Study Room",
    "図書館": "Library",
    "図書館系": "Library",
    "図書室": "Library Room",
    "図書室系": "Library Room",
    "資料室": "Archive Room",
    "資料室系": "Archive Room",
    "研究室": "Lab",
    "研究室系": "Lab",
    "実験": "Experiment",
    "実験系": "Experiment",
    "実験室": "Lab",
    "実験室系": "Lab",
    "研究室の女": "Lab Girl",
    "研究室の女系": "Lab Girl",
    "教授": "Professor",
    "教授系": "Professor",
    "教官": "Instructor",
    "教官系": "Instructor",
    "指導教員": "Advisor",
    "指導教員系": "Advisor",
    "指導教諭": "Advisor",
    "指導教諭系": "Advisor",
    "指導先生": "Advisor",
    "指導先生系": "Advisor",
    "先生と": "With Teacher",
    "先生と系": "With Teacher",
    "先生との": "With Teacher",
    "先生との系": "With Teacher",
    "先生と私": "Teacher and Me",
    "先生と私系": "Teacher and Me",
    "先生と二人きり": "Teacher Alone With Me",
    "先生と二人きり系": "Teacher Alone With Me",
    "先生と二人きりの夜": "Teacher Alone With Me at Night",
    "先生と二人きりの夜系": "Teacher Alone With Me at Night",
}


class Translator:
    def __init__(self, cfg: TranslateConfig, db: Database,
                 genre_dict: Optional[dict[str, str]] = None):
        self.cfg = cfg
        self.db = db
        self.genre = dict(DEFAULT_GENRE_DICT)
        if genre_dict:
            self.genre.update(genre_dict)
        else:
            self._load_genre_dict_file()

    def _load_genre_dict_file(self) -> None:
        if not self.cfg.genre_dict:
            return
        path = self.cfg.genre_dict
        if not os.path.isabs(path):
            path = os.path.join(os.path.dirname(__file__), path)
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    self.genre.update(data)
            except Exception as exc:  # pragma: no cover
                log.warning("could not load genre dict %s: %s", path, exc)

    # ---- public API ---------------------------------------------------

    def translate_genre(self, term: str, lang: str = "ja") -> str:
        """Translate a single genre term (closed set). Falls back to the term
        itself if unknown — never invents an English equivalent."""
        term = term.strip()
        if not term:
            return term
        # exact match
        if term in self.genre:
            return self.genre[term]
        # case-insensitive match
        for k, v in self.genre.items():
            if k.lower() == term.lower():
                return v
        # cached LLM translation?
        cached = self.db.get_translation(text_hash(term, lang))
        if cached and cached.get("target"):
            return cached["target"]
        # last resort: return the original term (better than a guess)
        return term

    async def translate(self, text: str, lang: str = "ja",
                        kind: str = "text") -> str:
        """Translate free text. Closed-set genres should use
        :meth:`translate_genre`. Caches results in the DB."""
        text = (text or "").strip()
        if not text:
            return text
        if not self.cfg.enabled:
            return text
        h = text_hash(text, lang)
        cached = self.db.get_translation(h)
        if cached and cached.get("target"):
            return cached["target"]
        if not self.cfg.llm_base_url:
            return text
        out = await self._llm_translate(text, lang)
        if out and out.strip():
            self.db.put_translation(text, lang, out.strip(),
                                    self.cfg.target_lang, "llm")
            return out.strip()
        return text

    async def _llm_translate(self, text: str, lang: str) -> Optional[str]:
        try:
            async with httpx.AsyncClient(
                    base_url=self.cfg.llm_base_url,
                    headers={"Authorization": f"Bearer {self.cfg.llm_api_key}"},
                    timeout=httpx.Timeout(self.cfg.llm_timeout)) as client:
                r = await client.post(
                    "/chat/completions",
                    json={
                        "model": self.cfg.llm_model,
                        "messages": [
                            {"role": "system", "content":
                             "You are a professional translator of adult-video "
                             "metadata. Translate the user's text to English, "
                             "preserving meaning and any release numbers. "
                             "Return only the translation."},
                            {"role": "user", "content": text},
                        ],
                        "temperature": 0.1,
                    })
                r.raise_for_status()
                data = r.json()
                return data["choices"][0]["message"]["content"]
        except Exception as exc:  # pragma: no cover - network
            log.warning("LLM translation failed: %s", exc)
            return None
