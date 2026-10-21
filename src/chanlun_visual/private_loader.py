# -*- coding: utf-8 -*-
"""本机私有扩展加载器。

P2.1 引擎与 v7.92 选股属于商业机密，代码不在本仓库内：
默认放在仓库根的 ``private_ext/``（已被 .gitignore 排除），
也可用环境变量 ``CHANLUN_PRIVATE_EXT`` 指向仓库外的目录。

缺省时相关入口自动降级（/api/p21/* 返回 503，/api/screen 返回 503），
公开版本仍可正常使用通用缠论分析与行情功能。
"""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Optional

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "private_ext"
ROOT = Path(os.environ.get("CHANLUN_PRIVATE_EXT", DEFAULT_ROOT))


def ensure_path() -> Path:
    if ROOT.is_dir() and str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    return ROOT


def available() -> bool:
    return ROOT.is_dir()


def load(name: str) -> Optional[ModuleType]:
    """按需加载私有模块；缺失或导入失败时返回 None，不影响主服务启动。"""
    ensure_path()
    try:
        return importlib.import_module(name)
    except Exception:  # noqa: BLE001 - 私有扩展缺失不应拖垮公开版本
        return None
