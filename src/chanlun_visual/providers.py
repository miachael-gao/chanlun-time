"""Optional public-market adapter. CSV remains the canonical offline path."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.request import Request, urlopen

from .baostock_gate import IO_TIMEOUT, gate as bs_gate


SYMBOL = re.compile(r"^[A-Za-z0-9.=_^-]{1,24}$")
A_SHARE = re.compile(r"^\d{6}\.(SS|SZ|BJ)$")
TENCENT_MINUTE = {"60m": "m60", "30m": "m30", "5m": "m5"}
TENCENT_DAILY_LIMIT = 640
TENCENT_MINUTE_LIMIT = 320
TENCENT_DAILY_YEARS = 6
BAOSTOCK_FREQ = {"1d": "d", "1w": "w", "60m": "60", "30m": "30", "5m": "5"}
BAOSTOCK_LOOKBACK = {"60m": 120, "30m": 60, "5m": 20}
# P0-3（2026-11-06 用户裁定 K）：不再自持锁与 login/logout，统一走 baostock_gate 共享会话。
# Baostock 偶发服务端查询挂起（登录正常、查询无响应），用线程池 + 超时护栏拦截，
# 超时即抛 concurrent.futures.TimeoutError，market_bars 捕获后落入腾讯兜底。
BAOSTOCK_TIMEOUT_SEC = 10.0
_BAOSTOCK_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="baostock")
# 2026-11-06 用户裁定 O：120s 固定熔断 → 15s 基窗 + 指数退避（15→30→60→120 封顶）。
# 下限依据：线程池 10s 判超时、闸门 io 租约 12s，窗口 < 2s 会与自愈空转；15s 留 5s 余量。
# 单次挂死约 25s 恢复；通道持续不可用时退避回 120s，避免每窗付一次 10s 探测。
BAOSTOCK_BREAKER_BASE_SEC = 15.0
BAOSTOCK_BREAKER_MAX_SEC = 120.0
BAOSTOCK_SYMBOL_FAILS = 2  # 同票连续超时阈值
BAOSTOCK_SYMBOL_QUARANTINE_SEC = 600.0  # 该票单独拉黑时长
_BAOSTOCK_BREAKER_UNTIL = 0.0
_BAOSTOCK_FAIL_STREAK = 0  # 连续失败次数（成功即归零），驱动退避
_BAOSTOCK_LAST_FAIL_SYMBOL: Optional[str] = None
_BAOSTOCK_SYMBOL_FAILS_MAP: Dict[str, int] = {}
_BAOSTOCK_SYMBOL_UNTIL: Dict[str, float] = {}
_BAOSTOCK_BREAKER_LOCK = threading.Lock()


def _bs_breaker_window(streak: int) -> float:
    """连续失败第 N 次的熔断窗：15 / 30 / 60 / 120（封顶）。"""
    if streak <= 1:
        return BAOSTOCK_BREAKER_BASE_SEC
    return min(BAOSTOCK_BREAKER_MAX_SEC, BAOSTOCK_BREAKER_BASE_SEC * (2 ** (streak - 1)))


# 行情缓存（内存 + 磁盘）：演示时同一标的反复打开不应重复打行情源。
# 磁盘缓存跨进程重启保留，启动后首次打开即为热缓存；TTL 到点自动重取。
BAR_CACHE_TTL = {"1d": 3600.0, "1w": 21600.0, "60m": 300.0, "30m": 300.0, "5m": 180.0}
_BAR_CACHE_ROOT = Path(
    os.environ.get("CHANLUN_DATA_DIR", Path(__file__).resolve().parents[2] / "data")
) / "cache" / "bars"
_BARS_CACHE: Dict[Tuple[str, str, str, int, str], Tuple[float, str, List[Dict[str, Any]]]] = {}
_BARS_CACHE_LOCK = threading.Lock()
_BARS_KEY_LOCKS: Dict[Tuple[str, str, str, int, str], threading.Lock] = {}


def _norm_adjust(adjust: Optional[str]) -> str:
    """复权参数归一：None → 空标记（现行默认），不落成字符串 "none"。"""
    if adjust is None:
        return ""
    value = str(adjust).strip().lower()
    if value in ("", "none", "不复权", "bfq", "raw"):
        return ""
    return value


def baostock_bars_bounded(symbol: str, timeframe: str, years: int = 21) -> List[Dict[str, Any]]:
    """baostock_bars + 硬超时 + 可自愈短熔断（2026-11-06 用户裁定 O）。

    Baostock 偶发查询挂起（登录正常、查询不返回）。超时后查询线程被弃用，
    熔断窗从 120s 缩短为 15s 基窗、连续失败指数退避到 120s 封顶，任一成功即归零。
    同一票连续超时 2 次 → 该票单独拉黑 600s（只影响该票）；通道级连环失败不归罪单票。
    """
    global _BAOSTOCK_BREAKER_UNTIL, _BAOSTOCK_FAIL_STREAK, _BAOSTOCK_LAST_FAIL_SYMBOL
    now = time.time()
    with _BAOSTOCK_BREAKER_LOCK:
        if now < _BAOSTOCK_SYMBOL_UNTIL.get(symbol, 0.0):
            raise RuntimeError("Baostock 该票已临时拉黑（连续查询超时），直接使用兜底源")
        if now < _BAOSTOCK_BREAKER_UNTIL:
            raise RuntimeError("Baostock 熔断中（近期查询挂起），直接使用兜底源")
    future = _BAOSTOCK_POOL.submit(baostock_bars, symbol, timeframe, years)
    try:
        bars = future.result(BAOSTOCK_TIMEOUT_SEC)
    except FuturesTimeoutError:
        with _BAOSTOCK_BREAKER_LOCK:
            _BAOSTOCK_FAIL_STREAK += 1
            # 只有「该票自身连续超时」才计入逐票计数；通道级连环失败不归罪单票
            if _BAOSTOCK_FAIL_STREAK == 1 or _BAOSTOCK_LAST_FAIL_SYMBOL == symbol:
                fails = _BAOSTOCK_SYMBOL_FAILS_MAP.get(symbol, 0) + 1
                _BAOSTOCK_SYMBOL_FAILS_MAP[symbol] = fails
                if fails >= BAOSTOCK_SYMBOL_FAILS:
                    _BAOSTOCK_SYMBOL_UNTIL[symbol] = time.time() + BAOSTOCK_SYMBOL_QUARANTINE_SEC
                    _BAOSTOCK_SYMBOL_FAILS_MAP.pop(symbol, None)
            _BAOSTOCK_LAST_FAIL_SYMBOL = symbol
            _BAOSTOCK_BREAKER_UNTIL = time.time() + _bs_breaker_window(_BAOSTOCK_FAIL_STREAK)
        raise
    with _BAOSTOCK_BREAKER_LOCK:
        _BAOSTOCK_BREAKER_UNTIL = 0.0
        _BAOSTOCK_FAIL_STREAK = 0
        _BAOSTOCK_LAST_FAIL_SYMBOL = None
        _BAOSTOCK_SYMBOL_FAILS_MAP.clear()
    return bars


EM_MCP_URL = "https://mxapi.eastmoney.com/mxds/mcp"
EM_YEARS = 3
EM_WINDOW_DAYS = 183
EM_DAILY_FIELDS = ("开盘价", "最高价", "最低价", "收盘价", "成交量")
EM_DATE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})")
EM_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def canonical_symbol(symbol: str) -> str:
    """Map common bare Greater-China codes to public-provider notation.

    输出统一为「后缀大写」格式（600671.SS / 000001.SZ / 430047.BJ），
    同时接受前缀格式输入（sh.600671 / SZ.000001 / bj.430047）并归一化。
    """
    clean = symbol.strip().upper()
    if not SYMBOL.fullmatch(clean):
        raise ValueError("证券代码格式无效")
    m = re.fullmatch(r"(SH|SZ|BJ)\.(\d{6})", clean)
    if m:
        suffix = "SS" if m.group(1) == "SH" else m.group(1)
        return m.group(2) + "." + suffix
    if re.fullmatch(r"\d{6}", clean):
        if clean.startswith(("4", "8", "92")):
            return clean + ".BJ"
        if clean.startswith(("5", "6", "9")):
            return clean + ".SS"
        return clean + ".SZ"
    if re.fullmatch(r"\d{4,5}", clean):
        return clean.zfill(4) + ".HK"
    return clean


def tencent_code(symbol: str) -> str:
    """Map any A-share notation to Tencent's sh/sz/bj + 6-digit form.

    canonical_symbol 输出两种合法格式，本函数都要接受：
      - 裸数字 canonical: 600671.SS / 000001.SZ / 430047.BJ   (后缀在右)
      - 前缀格式 canonical: SH.600671 / SZ.000001 / BJ.430047  (后缀在左, 大写)
    """
    clean = canonical_symbol(symbol)
    m = re.search(r"\d{6}", clean)
    if not m:
        raise ValueError("公开行情仅支持 A 股代码（如 600671 / 000001）")
    num = m.group()
    # 显式后缀优先（同时覆盖左右两种位置）
    _SUFFIX_MAP = {".SS": "sh", ".SH": "sh", ".SZ": "sz", ".BJ": "bj"}
    for suffix, prefix in _SUFFIX_MAP.items():
        if clean.endswith(suffix):
            return prefix + num
    # 无显式后缀时按数字前缀推断（与 canonical_symbol 规则一致）
    if num.startswith(("5", "6", "9")):
        return "sh" + num
    if num.startswith(("4", "8", "92")):
        return "bj" + num
    return "sz" + num


def _tencent_node(url: str, headers: Dict[str, str], code: str) -> Dict[str, Any]:
    payload = json.loads(urlopen(Request(url, headers=headers), timeout=15).read().decode("utf-8"))
    node = payload.get("data")
    if not isinstance(node, dict) or code not in node:
        raise RuntimeError("公开行情源拒绝该代码或参数超出上限")
    return node[code]


def _tencent_daily_rows(code: str, headers: Dict[str, str]) -> Tuple[List[List[Any]], bool]:
    """Page Tencent's daily endpoint year by year so history is not capped at 640 bars.

    返回 (rows, used_qfqday)。used_qfqday 为 True 表示该次响应缺 `day` 字段、
    实际取的是 `qfqday`（前复权），供 adjust_mode 如实标注（D-03b）。
    """
    today = date.today()
    merged: Dict[str, List[Any]] = {}
    used_qfqday = False
    for back in range(TENCENT_DAILY_YEARS):
        year = today.year - back
        start = f"{year}-01-01"
        end = today.isoformat() if back == 0 else f"{year}-12-31"
        url = (
            "https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param="
            f"{code},day,{start},{end},{TENCENT_DAILY_LIMIT}"
        )
        node = _tencent_node(url, headers, code)
        day_rows = node.get("day")
        qfq_rows = node.get("qfqday")
        if day_rows:
            rows = day_rows
        elif qfq_rows:
            rows = qfq_rows
            used_qfqday = True
        else:
            rows = []
        for row in rows:
            merged[str(row[0])] = row
    return [merged[stamp] for stamp in sorted(merged)], used_qfqday


def tencent_bars(
    symbol: str, timeframe: str, adjust_out: Optional[Dict[str, str]] = None
) -> List[Dict[str, Any]]:
    """A-share K lines from Tencent's public quote endpoint (no key required)."""
    code = tencent_code(symbol)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
        ),
        "Referer": "https://gu.qq.com/",
    }
    if timeframe == "1d":
        rows, used_qfqday = _tencent_daily_rows(code, headers)
        if adjust_out is not None:
            adjust_out["adjust"] = "qfq" if used_qfqday else "none"
    elif timeframe in TENCENT_MINUTE:
        unit = TENCENT_MINUTE[timeframe]
        url = (
            "https://ifzq.gtimg.cn/appstock/app/kline/mkline?param="
            f"{code},{unit},,{TENCENT_MINUTE_LIMIT}"
        )
        node = _tencent_node(url, headers, code)
        rows = node.get(unit) or []
    else:
        raise ValueError("不支持的周期")
    if len(rows) < 5:
        raise RuntimeError("公开行情源没有返回足够的 K 线数据")
    bars = []
    for row in rows:
        if len(row) < 6:
            continue
        stamp = str(row[0])
        if "-" not in stamp:
            stamp = f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]} {stamp[8:10]}:{stamp[10:12]}"
        bars.append(
            {
                "date": stamp,
                "open": float(row[1]),
                "close": float(row[2]),
                "high": float(row[3]),
                "low": float(row[4]),
                "volume": float(row[5]) * 100,
            }
        )
    if adjust_out is not None and "adjust" not in adjust_out:
        adjust_out["adjust"] = "none"
    return bars


def _tencent_tagged(
    clean: str, timeframe: str, base: str
) -> Tuple[List[Dict[str, Any]], str]:
    """取腾讯 K 线并把实际复权口径编码进 used 标识（D-03b）。

    走 `qfqday` 兜底时 used 追加 `_qfqday` 后缀，供 engine._adjust_mode 如实标注。
    """
    adj: Dict[str, str] = {}
    bars = tencent_bars(clean, timeframe, adj)
    tag = base + ("_qfqday" if adj.get("adjust") == "qfq" else "")
    return bars, tag


def _em_query(prompt: str) -> Dict[str, Any]:
    """Call the Eastmoney MCP endpoint directly; the API key comes from EM_API_KEY."""
    key = os.environ.get("EM_API_KEY", "").strip()
    if not key:
        raise RuntimeError("未配置 EM_API_KEY，东方财富数据源不可用")
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "mx_ashare_finance_data", "arguments": {"query": prompt}},
        }
    ).encode()
    request = Request(
        EM_MCP_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "em_api_key": key,
        },
    )
    raw = urlopen(request, timeout=40).read().decode("utf-8", "ignore")
    if raw.lstrip().startswith("{"):
        reply = json.loads(raw)
    else:
        chunks = [json.loads(line[5:].strip()) for line in raw.splitlines() if line.startswith("data:")]
        if not chunks:
            raise RuntimeError("东方财富 MCP 返回空响应")
        reply = chunks[-1]
    if reply.get("error"):
        raise RuntimeError(f"东方财富 MCP 报错：{reply['error']}")
    if "result" not in reply:
        raise RuntimeError(f"东方财富 MCP 拒绝请求：{reply.get('message') or '未知原因'}")
    return json.loads(reply["result"]["content"][0]["text"])


def _em_number(value: Any) -> Optional[float]:
    if value is None:
        return None
    text = str(value).replace(",", "")
    found = EM_NUMBER.search(text)
    if not found:
        return None
    number = float(found.group())
    if "亿" in text:
        number *= 1e8
    elif "万" in text:
        number *= 1e4
    return number


def _em_stamp(value: Any) -> Optional[str]:
    found = EM_DATE.match(str(value))
    if not found:
        return None
    year, month, day = found.groups()
    return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"


def _em_sheet_bars(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Flatten the transposed data-browser sheet (dates in columns) into bars."""
    merged: Dict[str, Dict[str, Any]] = {}
    for sheet in payload.get("data") or []:
        columns = sheet.get("columns") or []
        rows = {str(row[0]): row[1:] for row in sheet.get("items") or [] if row}
        if not set(EM_DAILY_FIELDS[:4]).issubset(rows):
            continue
        for index, column in enumerate(columns[1:]):
            stamp = _em_stamp(column)
            if not stamp:
                continue
            def pick(label: str) -> Optional[float]:
                series = rows.get(label) or []
                return _em_number(series[index]) if index < len(series) else None
            close = pick("收盘价")
            if close is None:
                continue
            merged[stamp] = {
                "date": stamp,
                "open": pick("开盘价") or close,
                "high": pick("最高价") or close,
                "low": pick("最低价") or close,
                "close": close,
                "volume": pick("成交量"),
            }
    return merged


def _bars_sane(bars: List[Dict[str, Any]], minimum: int = 100) -> bool:
    """Reject partial or misaligned series before they reach the structure engine."""
    if len(bars) < minimum:
        return False
    for bar in bars:
        if bar["high"] < max(bar["open"], bar["close"]) or bar["low"] > min(bar["open"], bar["close"]):
            return False
    return True


def drop_suspended_bars(bars: List[Dict[str, Any]], timeframe: str) -> List[Dict[str, Any]]:
    """日线/周线口径：停牌日不算交易日，剔除 volume 为空或 0 的占位根。

    口径来源：交易师/金魔方对停牌日的处理（无成交即无 K 线），与数字线 v7.92 一致。
    baostock 日线会把停牌日补成 open=high=low=close 且 volume=0/空 的占位根，
    这类根不是有效 K 线，会让 merge_inclusion 产生假的包含关系、漂移旧中枢边界
    （实测 300040：2018 年两个中枢 zg 9.56 vs 9.85）。
    分钟级不剔除：无成交的 5 分钟窗口是真实行情。
    整段都无量（如部分外部源不返回成交量）时不做剔除，交给质量门控提示。
    """
    if timeframe not in ("1d", "1w") or not bars:
        return bars
    if not any(bar.get("volume") not in (None, 0, 0.0) for bar in bars):
        return bars
    return [bar for bar in bars if bar.get("volume") not in (None, 0, 0.0)]


def ohlc_consistent(bar: Dict[str, Any]) -> bool:
    """价格自洽：low <= open/close <= high。

    本地 parquet 快照是外部落盘文件，偶有复权拼接导致的脏行（实测 sz.000818
    第 1024 行 low 高于 open/close）。这类行进入质量门控会抛 DataQualityError，
    使结构分整只静默变成「未算」，因此在取数出口直接剔掉。
    """
    try:
        o, h, l, c = (float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"]))
    except (KeyError, TypeError, ValueError):
        return False
    return l <= min(o, c) and h >= max(o, c)


def eastmoney_bars(symbol: str, timeframe: str) -> List[Dict[str, Any]]:
    """前复权日线 via Eastmoney MCP; one call per half-year window (~180 bars each)."""
    if timeframe != "1d":
        raise ValueError("东方财富数据源仅提供日线")
    code = canonical_symbol(symbol).split(".")[0]
    today = date.today()
    merged: Dict[str, Dict[str, Any]] = {}
    windows = range(0, EM_YEARS * 365, EM_WINDOW_DAYS)
    for back in windows:
        end = today - timedelta(days=back)
        start = end - timedelta(days=EM_WINDOW_DAYS)
        prompt = (
            f"{code} {start.isoformat()}至{end.isoformat()}日K线，前复权，"
            "日期、开盘价、最高价、最低价、收盘价、成交量"
        )
        merged.update(_em_sheet_bars(_em_query(prompt)))
    bars = [merged[stamp] for stamp in sorted(merged)]
    if not _bars_sane(bars):
        raise RuntimeError("东方财富 MCP 返回的日线不完整或价格错位，已拒绝使用")
    return bars


def baostock_bars(symbol: str, timeframe: str, years: int = 21) -> List[Dict[str, Any]]:
    """Free unadjusted bars from Baostock: daily since the requested year, plus 5/30/60 minute windows."""
    try:
        import baostock as bs
    except ImportError as exc:
        raise RuntimeError("未安装 Baostock；请运行 pip install baostock") from exc
    clean = canonical_symbol(symbol)
    prefix = {"SS": "sh", "SZ": "sz", "BJ": "bj"}[clean[-2:]]
    code = f"{prefix}.{clean[:6]}"
    frequency = BAOSTOCK_FREQ.get(timeframe)
    if not frequency:
        raise ValueError("不支持的周期")
    today = date.today()
    if timeframe in ("1d", "1w"):
        start, fields = f"{max(today.year - years, 1990)}-01-01", "date,open,high,low,close,volume"
    else:
        start = (today - timedelta(days=BAOSTOCK_LOOKBACK[timeframe])).isoformat()
        fields = "date,time,open,high,low,close,volume"
    token = bs_gate.acquire("providers", timeout=IO_TIMEOUT)
    try:
        with bs_gate.io(IO_TIMEOUT):
            result = bs.query_history_k_data_plus(
                code, fields, start_date=start, end_date=today.isoformat(),
                frequency=frequency, adjustflag="3",
            )
            if result.error_code != "0":
                raise RuntimeError(f"Baostock 查询失败：{result.error_msg}")
            rows = []
            while result.next():
                rows.append(result.get_row_data())
    finally:
        bs_gate.release(token)  # P0-3：logout 只由最后一个持有者执行，调用点不再自行登出
    bars = []
    for row in rows:
        if not row or not row[0]:
            continue
        if timeframe in ("1d", "1w"):
            stamp, values = row[0], row[1:]
        else:
            stamp = f"{row[0]} {row[1][8:10]}:{row[1][10:12]}"
            values = row[2:]
        if len(values) < 5 or not values[3]:
            continue
        bars.append(
            {
                "date": stamp,
                "open": float(values[0]),
                "high": float(values[1]),
                "low": float(values[2]),
                "close": float(values[3]),
                "volume": float(values[4]) if values[4] else None,
            }
        )
    if len(bars) < 5:
        raise RuntimeError("Baostock 没有返回足够的 K 线数据")
    return bars


def resample_weekly(bars: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Aggregate daily bars into ISO weeks (unadjusted); fallback only, marked as such."""
    grouped: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    for bar in bars:
        try:
            day = date.fromisoformat(str(bar["date"])[:10])
        except ValueError:
            continue
        grouped.setdefault(tuple(day.isocalendar()[:2]), []).append(bar)
    weekly: List[Dict[str, Any]] = []
    for key in sorted(grouped):
        rows = grouped[key]
        volume = sum(row["volume"] or 0 for row in rows)
        weekly.append(
            {
                "date": rows[-1]["date"],
                "open": rows[0]["open"],
                "high": max(row["high"] for row in rows),
                "low": min(row["low"] for row in rows),
                "close": rows[-1]["close"],
                "volume": volume or None,
            }
        )
    return weekly


# 本地日线快照：data/ohlcv/<sh|sz>_<code>.parquet（腾讯日线、不复权、仅成交日）。
# 口径三点必须记住：
#   1) 只有成交日，没有停牌根（baostock 原始序列含 volume=0 的停牌根，两边根数天然不等）；
#   2) volume 列单位是「手」，这里 ×100 对齐 baostock/腾讯接口的「股」；
#      手本身是整数，×100 只能得到股级近似（实测 300383 首根 498600 vs baostock 498605），
#      volume 只进入 power_volume 量能证据，不影响分型/笔/线段/中枢；
#   3) 快照是构建时静态文件，末根过旧（默认 >10 天）即视为过期，抛错让链路回退远程。
LOCAL_DATA_ROOT = Path(
    os.environ.get("CHANLUN_DATA_DIR", Path(__file__).resolve().parents[2] / "data")
)
LOCAL_OHLCV_DIR = LOCAL_DATA_ROOT / "ohlcv"
# 选股缓存（data/screen_cache）：每日随扫描 updating 阶段增量更新。
# 完整统一方案（2026-11-25）后行字段已含 d/o/h/l/c/v/a/t，结构分直接读它；
# data/ohlcv parquet 降为历史兜底（老环境/未迁移文件）。
LOCAL_SCREEN_DIR = LOCAL_DATA_ROOT / "screen_cache"
LOCAL_BARS_ENABLED = os.environ.get("CHANLUN_LOCAL_BARS", "1").strip() != "0"
LOCAL_BARS_MIN_ROWS = 100
LOCAL_BARS_MAX_AGE_DAYS = int(os.environ.get("CHANLUN_LOCAL_BARS_MAX_AGE_DAYS", "10"))
LOCAL_VOLUME_LOT = 100.0

# P1 精简镜像开关（2026-12-10）："json"（默认）| "mirror"。
# mirror = 读 data/ohlcv_v2 parquet 镜像；json = 继续读 data/screen_cache 原始 JSON（事实源）。
LOCAL_OHLCV_V2_DIR = LOCAL_DATA_ROOT / "ohlcv_v2"
LOCAL_BAR_STORE = os.environ.get("CHANLUN_BAR_STORE", "json").strip().lower()
# P2 结构缓存开关（暂未接入，预留；默认关）。
LOCAL_STRUCT_CACHE = os.environ.get("CHANLUN_STRUCT_CACHE", "0").strip() == "1"
# P4 K 线库（2026-12-14）："db"（默认）优先读 data/kline.db；"json" 完全走原 JSON。
# kline.db 由扫描器双写维护（screener._write_cache），读失败/落后于 JSON 时自动回退。
KLINE_BACKEND = os.environ.get("CHANLUN_KLINE_BACKEND", "db").strip().lower() or "db"
_KLINE_LOCK = threading.Lock()
_KLINE_CONN: Any = None            # None=未建；False=不可用；否则=只读连接
# 建连失败后的冷却期：kline.db 可能由本进程扫描器稍后才创建，冷却到点再试一次。
_KLINE_RETRY_SEC = 60.0
_KLINE_FAILED_AT = 0.0
_LAST_DATE_RE = re.compile(r'"last_date"\s*:\s*"([0-9]{4}-[0-9]{2}-[0-9]{2})"')


class LocalBarsUnavailable(RuntimeError):
    """本地日线快照不可用（缺失/过旧/字段异常）；调用方应回退远程行情源。"""


def _local_parquet_path(symbol: str) -> Optional[Path]:
    clean = canonical_symbol(symbol)
    found = re.fullmatch(r"(\d{6})\.(SS|SZ|BJ)", clean)
    if not found:
        return None
    prefix = {"SS": "sh", "SZ": "sz", "BJ": "bj"}[found.group(2)]
    path = LOCAL_OHLCV_DIR / "{}_{}.parquet".format(prefix, found.group(1))
    return path if path.is_file() else None


def _local_screen_path(symbol: str) -> Optional[Path]:
    path = _local_screen_path_direct(symbol)
    return path if path is not None and path.is_file() else None


def _local_mirror_path(symbol: str) -> Optional[Path]:
    """P1 精简镜像路径（data/ohlcv_v2/<prefix>_<code>.parquet）。"""
    clean = canonical_symbol(symbol)
    found = re.fullmatch(r"(\d{6})\.(SS|SZ|BJ)", clean)
    if not found:
        return None
    prefix = {"SS": "sh", "SZ": "sz", "BJ": "bj"}[found.group(2)]
    path = LOCAL_OHLCV_V2_DIR / "{}_{}.parquet".format(prefix, found.group(1))
    return path if path.is_file() else None


def _kline_code(symbol: str) -> Optional[str]:
    """600000.SS → sh.600000（kline.db 主键形态，与 screener 的 _cache_key 一致）。"""
    clean = canonical_symbol(symbol)
    found = re.fullmatch(r"(\d{6})\.(SS|SZ|BJ)", clean)
    if not found:
        return None
    prefix = {"SS": "sh", "SZ": "sz", "BJ": "bj"}[found.group(2)]
    return "{}.{}".format(prefix, found.group(1))


def _kline_reader():
    """进程内复用的只读连接；库不存在/被占用时返回 None（冷却后重试）。

    建连失败不永久关闭：kline.db 可能由本进程扫描器稍后才创建，若把 _KLINE_CONN
    钉死 False，本进程此后一直读旧 JSON。改为冷却 _KLINE_RETRY_SEC 后重试一次。
    """
    global _KLINE_CONN, _KLINE_FAILED_AT
    if _KLINE_CONN is None:
        try:
            from private_ext import store as _store
            _KLINE_CONN = _store.kline_connect(read_only=True)
        except Exception:  # noqa: BLE001 - 库不可用 → 整条读路径回退 JSON
            _KLINE_CONN = False
            _KLINE_FAILED_AT = time.time()
    elif _KLINE_CONN is False and time.time() - _KLINE_FAILED_AT >= _KLINE_RETRY_SEC:
        _KLINE_CONN = None
        return _kline_reader()
    return _KLINE_CONN or None


def _json_head_last_date(path: Optional[Path]) -> Optional[str]:
    """只读 JSON 头 512B 取 last_date（updated_at/last_date 是前两个键）。

    用于挡住「JSON 写成功、kline.db 写失败」时读到旧数据；读不到返回 None。
    """
    if path is None:
        return None
    try:
        with open(path, "rb") as fh:
            head = fh.read(512).decode("utf-8", "ignore")
    except OSError:
        return None
    found = _LAST_DATE_RE.search(head)
    return found.group(1) if found else None


def _load_kline_db_rows(symbol: str) -> Optional[List[Dict[str, Any]]]:
    """从 data/kline.db 读整票 K 线；未启用/不可用/无记录/落后于 JSON → None。"""
    if KLINE_BACKEND != "db":
        return None
    code = _kline_code(symbol)
    if code is None:
        return None
    conn = _kline_reader()
    if conn is None:
        return None
    try:
        from private_ext import store as _store
        with _KLINE_LOCK:
            rows = _store.load_kline(conn, code)
    except Exception:  # noqa: BLE001 - 读库失败一律回退 JSON
        return None
    if not rows:
        return None
    db_last = str(rows[-1].get("d") or "")[:10]
    json_last = _json_head_last_date(_local_screen_path_direct(symbol))
    if json_last is not None and db_last < json_last:
        return None          # 库落后于 JSON：改用 JSON，等下次双写追平
    return rows


def _local_screen_path_direct(symbol: str) -> Optional[Path]:
    """screen_cache 路径，不要求文件存在（供 JSON 头读取用）。"""
    clean = canonical_symbol(symbol)
    found = re.fullmatch(r"(\d{6})\.(SS|SZ|BJ)", clean)
    if not found:
        return None
    prefix = {"SS": "sh", "SZ": "sz", "BJ": "bj"}[found.group(2)]
    return LOCAL_SCREEN_DIR / "{}_{}.json".format(prefix, found.group(1))


def _finalize_local_bars(
    bars: List[Dict[str, Any]], timeframe: str, years: int, label: str
) -> List[Dict[str, Any]]:
    """本地快照公共出口：剔脏行 → 周线合成 → 根数/新鲜度校验 → years 截断。"""
    bars = [bar for bar in bars if ohlc_consistent(bar)]
    if not bars:
        raise LocalBarsUnavailable("{} 价格全部自相矛盾，回退远程".format(label))
    if timeframe == "1w":
        bars = resample_weekly(bars)
    if len(bars) < LOCAL_BARS_MIN_ROWS:
        raise LocalBarsUnavailable(
            "{} 仅 {} 根，低于 {} 根门槛".format(label, len(bars), LOCAL_BARS_MIN_ROWS)
        )
    try:
        latest = date.fromisoformat(bars[-1]["date"][:10])
    except ValueError as exc:
        raise LocalBarsUnavailable("{} 末根日期不可解析".format(label)) from exc
    age = (date.today() - latest).days
    if age > LOCAL_BARS_MAX_AGE_DAYS:
        raise LocalBarsUnavailable(
            "{} 末根 {} 已过期 {} 天（阈值 {} 天），回退远程".format(
                label, bars[-1]["date"], age, LOCAL_BARS_MAX_AGE_DAYS
            )
        )
    # 全历史文件；years 与远程源同口径截断（可用性判定仍按全历史做）
    if years and years > 0:
        cutoff = (date.today() - timedelta(days=int(365.25 * years))).isoformat()
        kept = [bar for bar in bars if str(bar["date"])[:10] >= cutoff]
        if kept:
            bars = kept
    return bars


def _load_rows_from_parquet(path: Path) -> List[Dict[str, Any]]:
    """从 mirror parquet 加载原始 JSON 行（字段：d/o/h/l/c/v/a/t）。

    走 pyarrow 原生 Table，跳过 pandas DataFrame 初始化/类型推断（省每票 ~30ms）。
    测试：单票 rows=5225，旧 pandas 路径 ~5ms，pyarrow 原生 ~1ms。
    """
    try:
        import pyarrow.parquet as _pq
    except ImportError as exc:
        raise LocalBarsUnavailable("未安装 pyarrow，无法读取精简镜像") from exc
    try:
        table = _pq.read_table(path)
    except Exception as exc:
        raise LocalBarsUnavailable("精简镜像读取失败：{}".format(exc)) from exc

    COL_DICT = {"d": "d", "o": "o", "h": "h", "l": "l", "c": "c",
                "v": "v", "a": "a", "t": "t"}
    # 验证必需字段
    if not table.column_names:
        raise LocalBarsUnavailable("精简镜像空表")
    need = {"d", "o", "h", "l", "c"}
    if not need.issubset(table.column_names):
        raise LocalBarsUnavailable("精简镜像字段不完整：{}".format(table.column_names))

    n = table.num_rows
    # 批量取各列 → 避免逐 cell 访问
    cols = {name: table.column(name).to_pylist() for name in table.column_names}
    rows: List[Dict[str, Any]] = []
    for i in range(n):
        item = {"d": str(cols["d"][i])}
        for cname in ("o", "h", "l", "c", "v"):
            v = cols.get(cname, [None] * n)[i]
            item[cname] = None if v is None else float(v)
        a = cols.get("a", [None] * n)[i]
        item["a"] = None if a is None else float(a)
        t = cols.get("t", ["1"] * n)[i]
        item["t"] = "0" if str(t) == "0" else "1"
        rows.append(item)
    return rows


def local_screen_bars(symbol: str, timeframe: str = "1d", years: int = 21) -> List[Dict[str, Any]]:
    """选股缓存取数（data/screen_cache，每日随扫描更新，行含完整 OHLCV）。

    这是「完整统一」后的首选本地源：与数字引擎同一份文件、同一天更新，
    结构分与选股不会再出现两边日期不一致。缺开/收盘价的行按「该日无完整行情」跳过
    （与旧 parquet 源同缺同一天）；整份缓存未迁移时 bars 为空，由根数门槛判不可用。

    P1（2026-12-10）新增精简镜像分支：CHANLUN_BAR_STORE=mirror 时优先读
    data/ohlcv_v2/<prefix>_<code>.parquet，找不到自动回退 JSON。
    P4（2026-12-14）新增 kline.db 分支：CHANLUN_KLINE_BACKEND=db（默认）时优先读
    data/kline.db，库落后于 JSON 或读取失败自动回退，返回内容与 JSON 完全一致。
    """
    if not LOCAL_BARS_ENABLED:
        raise LocalBarsUnavailable("本地日线快照已禁用（CHANLUN_LOCAL_BARS=0）")
    if timeframe not in ("1d", "1w"):
        raise LocalBarsUnavailable("选股缓存仅提供 1d/1w")

    # 根据 LOCAL_BAR_STORE 选行来源：mirror 优先 parquet，不行回退 JSON；json 只查 JSON
    rows: Optional[List[Dict[str, Any]]] = None
    rows_source = "json"

    # P4（2026-12-14）：kline.db 优先。库里是一票一行的压缩块，读速与 JSON 持平、
    # 体积小 84%；落后于 JSON 或读取失败时自动回退，口径不变。
    db_rows = _load_kline_db_rows(symbol)
    if db_rows:
        rows = db_rows
        rows_source = "kline.db"

    if rows is None and LOCAL_BAR_STORE == "mirror":
        mirror_path = _local_mirror_path(symbol)
        if mirror_path is not None:
            try:
                rows = _load_rows_from_parquet(mirror_path)
                rows_source = "mirror"
            except LocalBarsUnavailable:
                pass  # 镜像不存在/损坏，回退 JSON

    if rows is None:
        path = _local_screen_path(symbol)
        if path is None:
            raise LocalBarsUnavailable("选股缓存不存在")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LocalBarsUnavailable("选股缓存读取失败：{}".format(exc)) from exc
        rows = payload.get("rows") if isinstance(payload, dict) else payload

    if not isinstance(rows, list) or not rows:
        raise LocalBarsUnavailable("选股缓存为空")

    bars: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("t", "1")) == "0":
            continue
        try:
            stamp = str(row["d"])[:10]
            date.fromisoformat(stamp)
            open_ = float(row["o"])
            high = float(row["h"])
            low = float(row["l"])
            close = float(row["c"])
        except (KeyError, TypeError, ValueError):
            # 缺开/收盘价的行直接跳过：这些日期在 data/ohlcv 里同样缺失（迁移来源就是 parquet），
            # 跳过后的 K 线集合与旧 parquet 源完全一致，不改变任何既有结论。
            # 整份缓存都缺 o/c（未迁移）时 bars 为空，由根数门槛统一判不可用并回退。
            continue
        volume = row.get("v")
        bars.append(
            {
                "date": stamp,
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "volume": None if volume is None else float(volume),
            }
        )
    return _finalize_local_bars(bars, timeframe, years, "选股缓存({})".format(rows_source))


def local_parquet_bars(symbol: str, timeframe: str = "1d", years: int = 21) -> List[Dict[str, Any]]:
    """历史 parquet 快照取数（完整统一后降为兜底源）；1w 由 1d 合成。"""
    if not LOCAL_BARS_ENABLED:
        raise LocalBarsUnavailable("本地日线快照已禁用（CHANLUN_LOCAL_BARS=0）")
    if timeframe not in ("1d", "1w"):
        raise LocalBarsUnavailable("本地快照仅提供 1d/1w")
    path = _local_parquet_path(symbol)
    if path is None:
        raise LocalBarsUnavailable("本地日线快照不存在")
    try:
        import pandas as pd
    except ImportError as exc:
        raise LocalBarsUnavailable("未安装 pandas，无法读取本地日线快照") from exc
    try:
        frame = pd.read_parquet(path)
    except Exception as exc:  # 文件损坏或缺 pyarrow，都按「快照不可用」回退
        raise LocalBarsUnavailable("本地日线快照读取失败：{}".format(exc)) from exc
    date_col = "dt" if "dt" in frame.columns else "date"
    volume_col = "vol" if "vol" in frame.columns else "volume"
    if not {"open", "high", "low", "close"}.issubset(frame.columns) or date_col not in frame.columns:
        raise LocalBarsUnavailable("本地日线快照字段不完整：{}".format(list(frame.columns)))
    bars: List[Dict[str, Any]] = []
    for row in frame.itertuples(index=False):
        stamp = str(getattr(row, date_col))[:10]
        try:
            date.fromisoformat(stamp)
        except ValueError:
            continue
        values = [getattr(row, name) for name in ("open", "high", "low", "close")]
        if any(value is None or pd.isna(value) for value in values):
            raise LocalBarsUnavailable("本地日线快照在 {} 存在缺失价格".format(stamp))
        volume = getattr(row, volume_col) if volume_col in frame.columns else None
        volume = None if volume is None or pd.isna(volume) else float(volume) * LOCAL_VOLUME_LOT
        bars.append(
            {
                "date": stamp,
                "open": float(values[0]),
                "high": float(values[1]),
                "low": float(values[2]),
                "close": float(values[3]),
                "volume": volume,
            }
        )
    return _finalize_local_bars(bars, timeframe, years, "本地日线快照")


def _market_bars_uncached(symbol: str, timeframe: str, source: str = "auto", years: int = 21) -> Tuple[List[Dict[str, Any]], str]:
    """Route A shares by selected source: local snapshot → Baostock → Tencent; 5m stays on Tencent."""
    clean = canonical_symbol(symbol)
    if A_SHARE.fullmatch(clean):
        if source == "local":
            try:
                return local_screen_bars(clean, timeframe, years), "local_screen"
            except LocalBarsUnavailable:
                return local_parquet_bars(clean, timeframe, years), "local_parquet"
        if source == "auto" and timeframe in ("1d", "1w"):
            try:
                return local_screen_bars(clean, timeframe, years), "local_screen"
            except LocalBarsUnavailable:
                pass
            try:
                return local_parquet_bars(clean, timeframe, years), "local_parquet"
            except LocalBarsUnavailable:
                pass
        if source == "eastmoney" and timeframe == "1d":
            try:
                return eastmoney_bars(clean, timeframe), "eastmoney_mcp_qfq"
            except Exception:
                return _tencent_tagged(clean, timeframe, "tencent_public_fallback")
        if source == "eastmoney":
            return _tencent_tagged(clean, timeframe, "tencent_public")
        if source == "tencent":
            return _tencent_tagged(clean, timeframe, "tencent_public")
        if timeframe == "5m":
            return _tencent_tagged(clean, timeframe, "tencent_public")
        if timeframe == "1w":
            try:
                return baostock_bars_bounded(clean, timeframe, years), "baostock_free_raw"
            except Exception:
                _wb, _wt = _tencent_tagged(clean, "1d", "tencent_public_weekly_resampled"); return resample_weekly(_wb), _wt
        try:
            return baostock_bars_bounded(clean, timeframe, years), "baostock_free_raw"
        except Exception:
            return _tencent_tagged(clean, timeframe, "tencent_public_fallback")
    return yfinance_bars(clean, timeframe), "yfinance_public_optional"


def _bar_cache_file(key: Tuple[str, str, str, int, str]) -> Path:
    symbol, timeframe, source, years, adjust = key
    suffix = f"_{adjust}" if adjust else ""
    return _BAR_CACHE_ROOT / f"{symbol.replace('.', '_')}_{timeframe}_{source}_{years}{suffix}.json"


def _bar_cache_load(
    key: Tuple[str, str, str, int, str], ttl: float
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    """内存命中优先，其次磁盘（跨重启保留）；超过 TTL 视为未命中。"""
    now = time.time()
    with _BARS_CACHE_LOCK:
        hit = _BARS_CACHE.get(key)
    if hit and now - hit[0] <= ttl and hit[2]:
        return [dict(row) for row in hit[2]], hit[1]
    try:
        payload = json.loads(_bar_cache_file(key).read_text(encoding="utf-8"))
        stamp = float(payload.get("ts") or 0)
        bars = payload.get("bars") or []
    except (OSError, ValueError, TypeError):
        return None, None
    if not bars or now - stamp > ttl:
        return None, None
    used = str(payload.get("source") or "")
    with _BARS_CACHE_LOCK:
        _BARS_CACHE[key] = (stamp, used, bars)
    return [dict(row) for row in bars], used


def _bar_cache_store(key: Tuple[str, str, str, int, str], source: str, bars: List[Dict[str, Any]]) -> None:
    stamp = time.time()
    with _BARS_CACHE_LOCK:
        _BARS_CACHE[key] = (stamp, source, bars)
    try:
        path = _bar_cache_file(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"ts": stamp, "source": source, "bars": bars}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        pass


def _bar_key_lock(key: Tuple[str, str, str, int, str]) -> threading.Lock:
    with _BARS_CACHE_LOCK:
        lock = _BARS_KEY_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _BARS_KEY_LOCKS[key] = lock
        return lock


def _sanitize_bars(bars: List[Dict[str, Any]], timeframe: str) -> List[Dict[str, Any]]:
    """统一出口清洗：剔价格自相矛盾的脏行，再按日/周口径剔停牌占位根。

    放在 market_bars 出口而不是只在取数函数里，是因为磁盘缓存可能存着修复前
    写入的脏数据，命中缓存时也必须过一遍。
    """
    if not bars:
        return bars
    return drop_suspended_bars([bar for bar in bars if ohlc_consistent(bar)], timeframe)


def market_bars(
    symbol: str,
    timeframe: str,
    source: str = "auto",
    years: int = 21,
    adjust: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], str]:
    """带内存/磁盘缓存与单飞锁的行情入口；同一标的并发请求只打一次行情源。

    日线/周线出口统一剔除停牌占位根（volume=0），结构层只吃有效 K 线。
    """
    clean = canonical_symbol(symbol)
    if source == "local":
        # 本地源本身就是每日更新的磁盘缓存，不再叠一层 bar 缓存：
        # 既避免双份落盘，也消除「扫完更新后 1h TTL 内仍读旧 bars」的陈旧窗口。
        bars, used = _market_bars_uncached(clean, timeframe, source, years)
        return _sanitize_bars(bars, timeframe), used
    key = (clean, timeframe, source, int(years), _norm_adjust(adjust))
    ttl = BAR_CACHE_TTL.get(timeframe, 300.0)
    bars, used = _bar_cache_load(key, ttl)
    if bars is not None:
        return _sanitize_bars(bars, timeframe), used or source
    with _bar_key_lock(key):
        bars, used = _bar_cache_load(key, ttl)
        if bars is not None:
            return _sanitize_bars(bars, timeframe), used or source
        bars, used = _market_bars_uncached(clean, timeframe, source, years)
        bars = _sanitize_bars(bars, timeframe)
        _bar_cache_store(key, used, bars)
        return [dict(row) for row in bars], used


def yfinance_bars(symbol: str, timeframe: str) -> List[Dict[str, Any]]:
    symbol = canonical_symbol(symbol)
    mapping = {
        "1d": ("2y", "1d"),
        "60m": ("3mo", "60m"),
        "30m": ("1mo", "30m"),
        "5m": ("5d", "5m"),
    }
    if timeframe not in mapping:
        raise ValueError("不支持的周期")
    try:
        import yfinance as yf
    except ImportError as exc:
        raise RuntimeError("未安装公开行情扩展；请运行 pip install 'chanlun-visual[market]'") from exc
    period, interval = mapping[timeframe]
    frame = yf.Ticker(symbol).history(period=period, interval=interval, auto_adjust=False)
    if frame.empty:
        raise RuntimeError("公开行情源没有返回数据")
    bars = []
    for at, row in frame.iterrows():
        bars.append(
            {
                "date": at.isoformat(),
                "open": float(row["Open"]),
                "high": float(row["High"]),
                "low": float(row["Low"]),
                "close": float(row["Close"]),
                "volume": float(row["Volume"]) if row.get("Volume") is not None else None,
            }
        )
    return bars
