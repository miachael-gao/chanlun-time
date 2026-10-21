"""Optional public-market adapter. CSV remains the canonical offline path."""

from __future__ import annotations

import json
import os
import re
import threading
from contextlib import redirect_stdout
from datetime import date, timedelta
from io import StringIO
from typing import Any, Dict, List, Optional, Tuple
from urllib.request import Request, urlopen


SYMBOL = re.compile(r"^[A-Za-z0-9.=_^-]{1,24}$")
A_SHARE = re.compile(r"^\d{6}\.(SS|SZ|BJ)$")
TENCENT_MINUTE = {"60m": "m60", "30m": "m30", "5m": "m5"}
TENCENT_DAILY_LIMIT = 640
TENCENT_MINUTE_LIMIT = 320
TENCENT_DAILY_YEARS = 6
BAOSTOCK_FREQ = {"1d": "d", "60m": "60", "30m": "30", "5m": "5"}
BAOSTOCK_LOOKBACK = {"60m": 120, "30m": 60, "5m": 20}
BAOSTOCK_LOCK = threading.Lock()
EM_MCP_URL = "https://mxapi.eastmoney.com/mxds/mcp"
EM_YEARS = 3
EM_WINDOW_DAYS = 183
EM_DAILY_FIELDS = ("开盘价", "最高价", "最低价", "收盘价", "成交量")
EM_DATE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})")
EM_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def canonical_symbol(symbol: str) -> str:
    """Map common bare Greater-China codes to public-provider notation."""
    clean = symbol.strip().upper()
    if not SYMBOL.fullmatch(clean):
        raise ValueError("证券代码格式无效")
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
    clean = canonical_symbol(symbol)
    if clean.endswith(".SS"):
        return "sh" + clean[:-3]
    if clean.endswith(".SZ"):
        return "sz" + clean[:-3]
    if clean.endswith(".BJ"):
        return "bj" + clean[:-3]
    raise ValueError("公开行情仅支持 A 股代码（如 600671 / 000001）")


def _tencent_node(url: str, headers: Dict[str, str], code: str) -> Dict[str, Any]:
    payload = json.loads(urlopen(Request(url, headers=headers), timeout=15).read().decode("utf-8"))
    node = payload.get("data")
    if not isinstance(node, dict) or code not in node:
        raise RuntimeError("公开行情源拒绝该代码或参数超出上限")
    return node[code]


def _tencent_daily_rows(code: str, headers: Dict[str, str]) -> List[List[Any]]:
    """Page Tencent's daily endpoint year by year so history is not capped at 640 bars."""
    today = date.today()
    merged: Dict[str, List[Any]] = {}
    for back in range(TENCENT_DAILY_YEARS):
        year = today.year - back
        start = f"{year}-01-01"
        end = today.isoformat() if back == 0 else f"{year}-12-31"
        url = (
            "https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param="
            f"{code},day,{start},{end},{TENCENT_DAILY_LIMIT}"
        )
        node = _tencent_node(url, headers, code)
        for row in node.get("qfqday") or node.get("day") or []:
            merged[str(row[0])] = row
    return [merged[stamp] for stamp in sorted(merged)]


def tencent_bars(symbol: str, timeframe: str) -> List[Dict[str, Any]]:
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
        rows = _tencent_daily_rows(code, headers)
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
    return bars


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
    if timeframe == "1d":
        start, fields = f"{max(today.year - years, 1990)}-01-01", "date,open,high,low,close,volume"
    else:
        start = (today - timedelta(days=BAOSTOCK_LOOKBACK[timeframe])).isoformat()
        fields = "date,time,open,high,low,close,volume"
    with BAOSTOCK_LOCK:
        with redirect_stdout(StringIO()):
            session = bs.login()
        try:
            if session.error_code != "0":
                raise RuntimeError(f"Baostock 登录失败：{session.error_msg}")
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
            with redirect_stdout(StringIO()):
                bs.logout()
    bars = []
    for row in rows:
        if not row or not row[0]:
            continue
        if timeframe == "1d":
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


def market_bars(symbol: str, timeframe: str, source: str = "auto", years: int = 21) -> Tuple[List[Dict[str, Any]], str]:
    """Route A shares by selected source: Baostock (free) → Tencent; 5m stays on Tencent; Eastmoney opt-in."""
    clean = canonical_symbol(symbol)
    if A_SHARE.fullmatch(clean):
        if source == "eastmoney" and timeframe == "1d":
            try:
                return eastmoney_bars(clean, timeframe), "eastmoney_mcp_qfq"
            except Exception:
                return tencent_bars(clean, timeframe), "tencent_public_fallback"
        if source == "eastmoney":
            return tencent_bars(clean, timeframe), "tencent_public"
        if source == "tencent":
            return tencent_bars(clean, timeframe), "tencent_public"
        if timeframe == "5m":
            return tencent_bars(clean, timeframe), "tencent_public"
        try:
            return baostock_bars(clean, timeframe, years), "baostock_free_raw"
        except Exception:
            return tencent_bars(clean, timeframe), "tencent_public_fallback"
    return yfinance_bars(clean, timeframe), "yfinance_public_optional"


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
