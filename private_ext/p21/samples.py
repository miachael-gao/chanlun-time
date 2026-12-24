"""内置行情样本（本地缓存的不复权高/低序列，仅用于结构演示）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_SAMPLE_DIR = Path(__file__).resolve().parent / "samples"
SAMPLE_CODES = ("sh_600671", "sh_600733")


def load_sample_bars(symbol: Optional[str] = None) -> Tuple[str, List[Dict[str, Any]]]:
    """读取内置样本并转成工作台 K 线格式（开收价取高低中值）。"""
    code = symbol if symbol in SAMPLE_CODES else SAMPLE_CODES[0]
    path = _SAMPLE_DIR / "{}.json".format(code)
    if not path.exists():
        raise ValueError("没有内置样本：{}".format(code))
    rows = json.loads(path.read_text(encoding="utf-8"))
    bars: List[Dict[str, Any]] = []
    for row in rows:
        high = float(row["h"])
        low = float(row["l"])
        middle = (high + low) / 2.0
        bars.append(
            {
                "date": row["d"],
                "open": middle,
                "high": high,
                "low": low,
                "close": middle,
                "volume": None,
            }
        )
    return code, bars
