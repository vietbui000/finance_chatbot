"""Phân loại sơ bộ tin theo từ khoá tiêu đề (`config/news_types.yaml`).

Dùng ngay khi thu thập để quyết định có tải PDF hay không (ARCHITECTURE §4.4):
    important → tải và đọc PDF · medium → chỉ giữ link · admin, auto → không tải.

    classify("FPT: Báo cáo tài chính quý 3/2026", "eanno")  # → ("earnings", "important")
    annotate(df)  # thêm cột news_type, news_group cho bảng tin (cột title, category)

Đây là bản sơ bộ; phân loại sự kiện đầy đủ (đọc cả PDF, trích con số) là việc của GĐ 8.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pandas as pd
import yaml

from core.config import ROOT_DIR

CONFIG_FILE = ROOT_DIR / "config" / "news_types.yaml"
AUTO = "auto"  # tiêu đề trống: tín hiệu kỹ thuật SSI tự sinh
OTHER = "other"
OTHER_GROUP = "medium"  # không rõ loại → giữ link, không tải PDF ngay

_NON_WORD = re.compile(r"[^a-z0-9]+")


def fold(s: str | None) -> str:
    """Bỏ dấu, chữ thường, chỉ giữ chữ và số: 'Đại hội ĐCĐ!' → 'dai hoi dcd'."""
    s = unicodedata.normalize("NFD", (s or "").replace("đ", "d").replace("Đ", "D"))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower()
    return _NON_WORD.sub(" ", s).strip()


@dataclass(frozen=True)
class Rule:
    type: str
    group: str
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class Config:
    rules: tuple[Rule, ...]
    categories: dict[str, str]  # mã danh mục SSI → loại
    groups: dict[str, str]  # nhóm → xử lý PDF
    type_group: dict[str, str]  # loại → nhóm


def parse(data: dict) -> Config:
    rules = []
    type_group: dict[str, str] = {}
    for r in data.get("rules") or []:
        words = sorted({fold(k) for k in r["keywords"]} - {""}, key=len, reverse=True)
        if not words:
            raise ValueError(f"Loại {r['type']!r} không có từ khoá")
        if type_group.setdefault(r["type"], r["group"]) != r["group"]:
            raise ValueError(f"Loại {r['type']!r} thuộc hai nhóm")
        pat = re.compile(r"(?<![a-z0-9])(?:" + "|".join(map(re.escape, words)) + r")(?![a-z0-9])")
        rules.append(Rule(r["type"], r["group"], pat))
    groups = dict(data.get("groups") or {})
    type_group[AUTO] = AUTO
    type_group.setdefault(OTHER, OTHER_GROUP)
    categories = {str(k): v for k, v in (data.get("categories") or {}).items()}
    for name, t in categories.items():
        if t not in type_group:
            raise ValueError(f"Danh mục {name!r} trỏ tới loại chưa khai báo {t!r}")
    for g in set(type_group.values()):
        if g not in groups:
            raise ValueError(f"Nhóm {g!r} chưa khai báo cách xử lý PDF trong `groups`")
    return Config(tuple(rules), categories, groups, type_group)


@lru_cache(maxsize=4)
def load(path: Path = CONFIG_FILE) -> Config:
    return parse(yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {})


def classify(title: str | None, category: str | None = None, config: Config | None = None) -> tuple[str, str]:
    """(loại tin, nhóm) từ tiêu đề; không khớp từ khoá nào thì theo mã danh mục SSI."""
    cfg = config or load()
    text = fold(title)
    if not text:
        return AUTO, AUTO
    for r in cfg.rules:
        if r.pattern.search(text):
            return r.type, r.group
    t = cfg.categories.get(category or "", OTHER)
    return t, cfg.type_group[t]


def pdf_action(group: str, config: Config | None = None) -> str:
    """download | link | none."""
    return (config or load()).groups.get(group, "link")


def annotate(df: pd.DataFrame, config: Config | None = None) -> pd.DataFrame:
    """Thêm (ghi đè) cột news_type, news_group."""
    cfg = config or load()
    out = df.copy()
    if out.empty:
        out["news_type"] = pd.Series(dtype="object")
        out["news_group"] = pd.Series(dtype="object")
        return out
    cat = out["category"] if "category" in out else pd.Series([None] * len(out), index=out.index)
    pairs = [classify(t, c if isinstance(c, str) else None, cfg) for t, c in zip(out["title"], cat, strict=True)]
    out["news_type"] = [p[0] for p in pairs]
    out["news_group"] = [p[1] for p in pairs]
    return out
