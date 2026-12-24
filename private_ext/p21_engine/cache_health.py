# -*- coding: utf-8 -*-
"""缓存健康判据（离线模块，不参与联网抓取）。

S2「引擎补自愈分支 · 最小改法」：
- 判据只用「缓存首行 vs 上市日」的相对关系，不看绝对日期（不认 2021-01-04）。
- 有序判定链，顺序不得调整（P4 修复：damaged 必须先于 legit_old）：
      L is None      -> unknown_ipo
      f is None      -> manual
      f == L         -> legit_new
      f > L          -> damaged
      L < 2005-01-01 -> legit_old
      其余（f < L）  -> manual（数据不一致，交人工）
- 本模块只读：不联网、不写缓存。**不得被 fetch 引入**——扫描期只打标，不重拉。
- 开关 CHANLUN_SELFHEAL 默认 off；off 时调用方除 selfheal_enabled() 外不得走本模块任何分支。
  （P7：开关解析只在本模块实现一次，screener_v792 / screen_tasks 一律调用 selfheal_enabled()）
- P2 修复：load_listing_dates 读失败不写缓存，保持 None 以便重试；删除 path 参数。
- P3 修复：日期严格 datetime.date.fromisoformat 解析，非法值一律 None。
- P4 修复：f > L (damaged) 提前到 L < 2005-01-01 (legit_old) 之前。
"""
from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

SELFHEAL_ENV = "CHANLUN_SELFHEAL"
LEGIT_OLD_FLOOR = "2005-01-01"
DATA_DIR = Path(os.environ.get("CHANLUN_DATA_DIR", Path(__file__).resolve().parents[2] / "data"))
LISTING_PATH = DATA_DIR / "meta" / "listing_dates.json"

_LISTING_CACHE: Optional[Dict[str, Optional[str]]] = None


def _validate_date(val: Any) -> Optional[str]:
    """P3: 严格 ISO 日期解析，只接受 'YYYY-MM-DD' 格式，非法值返回 None。

    Python 3.11+ 的 date.fromisoformat 同时接受 'YYYYMMDD'（无分隔符），
    这不是我们要的——listing_dates.json 里的值必须是严格 YYYY-MM-DD。
    """
    if not isinstance(val, str):
        return None
    if len(val) != 10 or val[4] != "-" or val[7] != "-":
        return None
    try:
        date.fromisoformat(val)
        return val
    except (ValueError, TypeError):
        return None


def selfheal_enabled() -> bool:
    """CHANLUN_SELFHEAL=1/true/yes/on 才开启；其余（含未设置）一律 off。"""
    return os.environ.get(SELFHEAL_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def load_listing_dates() -> Dict[str, Optional[str]]:
    """P2: 读 data/meta/listing_dates.json；读失败保持 None 不写缓存，下次会重试。"""
    global _LISTING_CACHE
    if _LISTING_CACHE is not None:
        return _LISTING_CACHE
    try:
        obj = json.loads(LISTING_PATH.read_text(encoding="utf-8"))
    except Exception:
        # P2 修复：读失败不写入 _LISTING_CACHE，保持 None 以便下次重试
        return {}
    if not isinstance(obj, dict):
        return {}
    _LISTING_CACHE = {
        str(k): _validate_date(v)  # P3: 严格日期校验
        for k, v in obj.items()
    }
    return _LISTING_CACHE


def classify(first_date: Optional[str], listing_date: Optional[str]) -> str:
    """P4 + P3: 五类判定，严格按新顺序（damaged 先于 legit_old）。"""
    L = _validate_date(listing_date)
    f = _validate_date(first_date)
    if L is None:
        return "unknown_ipo"
    if f is None:
        return "manual"
    if f == L:
        return "legit_new"
    # P4 修复：damaged (f > L) 提前到 legit_old (L < 2005) 之前
    if f > L:
        return "damaged"
    if L < LEGIT_OLD_FLOOR:
        return "legit_old"
    return "manual"


def inspect(code: str, rows: List[Dict[str, Any]],
            listing: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, Any]:
    """对单票给出判定结果；damaged 附带打标字段（调用方直接并入 ok item）。"""
    listing = listing if listing is not None else load_listing_dates()
    first = rows[0].get("d") if rows else None
    ipo = listing.get(code)
    kind = classify(first, ipo)
    out: Dict[str, Any] = {"kind": kind, "first": first, "ipo": ipo}
    if kind == "damaged":
        out["cache_degraded"] = True
        out["cache_degraded_reason"] = f"cache first {first} later than listing {ipo}"
    return out
