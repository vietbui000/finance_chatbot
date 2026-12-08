"""Nhật ký nghiên cứu (ARCHITECTURE §9.1): **mọi** lần chạy — kể cả lần thất bại — được ghi lại.

Số lần đã thử dùng để đánh giá mức độ "may mắn" của kết quả tốt nhất: thử 50 cấu hình thì cấu hình đẹp nhất
gần như chắc chắn đẹp một phần nhờ ngẫu nhiên.

    log_run("factor", "momentum_12_1", params={...}, metrics={"ic": 0.04}, notes="giả thuyết: ...")
    trial_count("momentum_12_1")          # đã thử bao nhiêu lần
    write_report("momentum_12_1", md)     # → reports/research/momentum_12_1/{YYYYMMDD-HHMMSS}.md

Nhật ký là một file Parquet trong kho dữ liệu (`reports/research/log.parquet`), cột `params`/`metrics` là JSON.
"""

from __future__ import annotations

import json
import subprocess
import threading
from datetime import datetime

import pandas as pd

from core import paths
from core.calendar import TZ
from core.config import ROOT_DIR
from core.storage import get_storage

COLUMNS = ["run_id", "at", "kind", "name", "version", "params", "metrics", "notes", "git"]
_lock = threading.Lock()


def _git() -> str:
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT_DIR, capture_output=True, text=True, timeout=5
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain"], cwd=ROOT_DIR, capture_output=True, text=True, timeout=5
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return f"{sha}+dirty" if sha and dirty else sha


def _json(obj) -> str:
    return json.dumps(obj or {}, ensure_ascii=False, sort_keys=True, default=str)


def runs(kind: str | None = None, name: str | None = None) -> pd.DataFrame:
    st = get_storage()
    if not st.exists(paths.RESEARCH_LOG):
        df = pd.DataFrame(columns=COLUMNS)
    else:
        df = st.read_parquet(paths.RESEARCH_LOG)
    if kind is not None:
        df = df[df["kind"] == kind]
    if name is not None:
        df = df[df["name"] == name]
    return df.reset_index(drop=True)


def log_run(
    kind: str,
    name: str,
    *,
    version: str = "",
    params: dict | None = None,
    metrics: dict | None = None,
    notes: str = "",
) -> dict:
    """Ghi một lần chạy. `kind`: factor | model | holdout | backtest…"""
    now = datetime.now(TZ)
    row = {
        "run_id": f"{now:%Y%m%d-%H%M%S-%f}",
        "at": now.isoformat(timespec="seconds"),
        "kind": kind,
        "name": name,
        "version": version,
        "params": _json(params),
        "metrics": _json(metrics),
        "notes": notes,
        "git": _git(),
    }
    with _lock:
        old = runs()
        new = pd.DataFrame([row], columns=COLUMNS)
        get_storage().write_parquet(paths.RESEARCH_LOG, pd.concat([old, new], ignore_index=True) if len(old) else new)
    return row


def trial_count(name: str, kind: str | None = None) -> int:
    return len(runs(kind=kind, name=name))


def write_report(name: str, markdown: str, version: str | None = None) -> str:
    """Ghi báo cáo Markdown → key trong kho dữ liệu."""
    key = paths.research_report(name, version or f"{datetime.now(TZ):%Y%m%d-%H%M%S}")
    get_storage().write_bytes(key, markdown.encode("utf-8"))
    return key
