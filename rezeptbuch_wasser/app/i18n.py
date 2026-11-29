"""Translation table (German and English). All texts of the add-on live here."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

LANGS = ("de", "en")
FOLDER = Path(__file__).resolve().parent / "i18n"


@lru_cache(maxsize=None)
def table(lang: str) -> dict:
    if lang not in LANGS:
        lang = "de"
    return json.loads((FOLDER / f"{lang}.json").read_text(encoding="utf-8"))


class _Keep(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _fmt(value, lang: str):
    if isinstance(value, float):
        text = f"{value:.2f}".rstrip("0").rstrip(".") or "0"
        return text.replace(".", ",") if lang == "de" else text
    return value


def t(key: str, lang: str = "de", **params) -> str:
    text = table(lang).get(key) or table("de").get(key) or key
    return text.format_map(_Keep({k: _fmt(v, lang) for k, v in params.items()}))
