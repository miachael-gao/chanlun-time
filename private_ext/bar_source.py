# -*- coding: utf-8 -*-
"""数据源统一接口（施工单 20261208，P1）。

借鉴 chan.py 的设计（不照搬）：
  - 统一接口：BarSource 四方法（fetch_full / fetch_interval / warmup / shutdown），
    对应 CCommonStockApi 的 get_kl_data + SetBasciInfo + 类级 do_init / do_close；
  - 可插拔：REGISTRY 注册表，本单落地 local / baostock / tencent 三源，
    "futu" 为美股预留位（二期实现，协议不动）；
  - 会话生命周期：baostock 进程级单会话已由 src/chanlun_visual/baostock_gate.py
    （P0-3）实现，本模块不重复实现登录；futu 届时在 FutuSource.warmup 里照抄该模式。

本单主施工 = 「缓存优先、按缺口补数」收敛：
  - tencent_interval_day_rows：腾讯区间日线单请求（原 screener._prime_snapshot 多日
    路径 _one 内的 HTTP 解析抽出来，逐字段口径不变），screener 两条路径共用；
  - tencent_gap_fill：screener fetch() 的缺口补齐降级（缓存尾段缺口 → 先腾讯区间
    补，不连通 baostock 串行排队），返回与 screener 缓存同格式的 rows；
  - fetch_bars：三档路由门面。P1 纪律下只有两档可执行——
      "local_full"  本地尾段齐备 → 零网络直接返回；
      "net_full"    本地缺整票 → 网络源全量；
    "local+gap" 档（本地缺尾段自动联网补）在 P1 **不实现**：它会破坏现有两段式
    取数纪律（更新行情阶段批量补数、选股阶段零网络），缺口补齐由 screener
    fetch() 内部承担（snapshot 预取 + 本模块 tencent_gap_fill 降级）。
    二期富途接入时该档才需要实现（届时与批量预取的关系一并裁定）。

红线：不碰 baostock_gate、不碰 providers 五源 auto 链（只被引用，不修改）、
不改变任何选股判据/阈值/评分。
"""
from __future__ import annotations

import threading
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = [
    "BarSource", "LocalSource", "BaostockSource", "TencentSource", "FutuSource",
    "REGISTRY", "UnknownMarketError", "source_for",
    "tencent_interval_day_rows", "tencent_gap_fill",
    "fetch_bars", "ScreenerBackend",
]

# 腾讯单请求超时上限（与 _prime_snapshot 多日路径 min(10, 剩余预算) 的 10s 上限一致）
_TENCENT_REQ_TIMEOUT = 10.0
_HEADERS = {"User-Agent": "Mozilla/5.0"}


# ---------- 可复用的区间取数（P2 收敛点） ----------

def tencent_interval_day_rows(code6: str, start: str, end: str,
                              limit: Optional[int] = None,
                              timeout: float = _TENCENT_REQ_TIMEOUT) -> Dict[str, Tuple[float, float, float, float, float, float]]:
    """腾讯 kline 区间日线单请求。返回 {日期: (o, h, l, c, v, a)}。

    口径与 screener._prime_snapshot 多日路径 _one 原实现逐字段一致：
      - 行序 [日期, 开, 收, 高, 低, 量(手), ...]，量 ×100 手→股，a = c*v（腾讯无额）；
      - 每根校验 len>=6 / 浮点可转 / 价>0 / l<=h，不合格行跳过（不抛）；
      - 请求失败抛异常，由调用方计数（gap_fail / budget 语义不变）。
    code6 = 6 位纯数字（无 sh./sz. 前缀）；start/end = "YYYY-MM-DD" 闭区间。
    """
    if not limit:
        limit = 12
    url = (f"https://web.ifzq.gtimg.cn/appstock/app/kline/kline?"
           f"param={code6},day,{start},{end},{limit}")
    req = urllib.request.Request(url, headers=_HEADERS)
    raw = urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")
    import json as _json
    node = (_json.loads(raw).get("data") or {}).get(code6) or {}
    bars = node.get("day") or []
    got: Dict[str, Tuple[float, float, float, float, float, float]] = {}
    for b in bars:
        if len(b) < 6:
            continue
        try:
            o, c, h, l = float(b[1]), float(b[2]), float(b[3]), float(b[4])
            v = float(b[5]) * 100.0
        except Exception:
            continue
        if h <= 0 or l <= 0 or l > h:
            continue
        got[str(b[0])[:10]] = (o, h, l, c, v, c * v)
    return got


def tencent_gap_fill(code: str, start: str, end: str) -> List[Dict[str, Any]]:
    """screener fetch() 缺口补齐降级：区间拉取 → 转缓存同格式 rows。

    返回 [{d,o,h,l,c,v,a,t:"1",...}]，与 _query_rows（baostock）产物同形状；
    失败抛异常（调用方 catch 后按原路径继续）。无可拼数据返回 []。
    不写缓存、不做短历史硬门（缺口补齐只补尾段，前缀由本地缓存承担）。
    limit 按区间跨度自估（+5 缓冲，下限 12）：增量缺口最大 90 交易日，
    固定 12 会截断区间。
    """
    # 末 6 位（与 screener code[-6:] 口径一致）："sh.600671" → "600671"
    code6 = code[-6:]
    import datetime as _dt
    span = (_dt.date.fromisoformat(end) - _dt.date.fromisoformat(start)).days + 5
    days = tencent_interval_day_rows(code6, start, end, limit=max(12, span))
    out: List[Dict[str, Any]] = []
    for d in sorted(days):
        o, h, l, c, v, a = days[d]
        out.append({"d": d, "o": o, "h": h, "l": l, "c": c, "v": v, "a": a, "t": "1"})
    return out


# ---------- BarSource 协议与实现 ----------

class BarSource:
    """数据源协议（对齐 chan.py CCommonStockApi + 类级生命周期）。

    fetch_full / fetch_interval 的 bars 元素统一为
      {"d": "YYYY-MM-DD", "o","h","l","c","v","a": float, "t": "1"/"0"}
    （screener 缓存同形状）。fetch_interval 闭区间。
    """
    name = "base"

    def warmup(self) -> None:      # 对应 do_init：进程级一次
        return None

    def shutdown(self) -> None:    # 对应 do_close：仅退出时
        return None

    def fetch_full(self, code: str, years: int = 21) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def fetch_interval(self, code: str, start: str, end: str) -> List[Dict[str, Any]]:
        raise NotImplementedError


class _ImplMixin:
    """providers 未装载（主服务未起 / 纯离线脚本）时的统一报错。"""

    def _impl(self, what: str) -> Callable[..., Any]:
        try:
            import providers  # type: ignore
        except Exception:
            raise RuntimeError(f"providers 未装载，{self.name} 源不可用（{what}）")
        return getattr(providers, what)


class LocalSource(_ImplMixin, BarSource):
    """本地缓存：parquet + bar_cache（与 providers local 源同一物理文件）。"""
    name = "local"

    def fetch_full(self, code: str, years: int = 21) -> List[Dict[str, Any]]:
        import os
        if os.environ.get("CHANLUN_OFFLINE", "0").strip() == "0":
            pass  # local 源语义上就是只读缓存，不区分在线/离线
        return self._impl("local_screen_bars")(code, years=years)


class BaostockSource(_ImplMixin, BarSource):
    """baostock：进程级会话（baostock_gate）在本模块外，构造时注入 _query_rows。"""
    name = "baostock"

    def __init__(self, query_rows: Optional[Callable[[str, str, str], List[Dict[str, Any]]]] = None):
        self._query = query_rows

    def warmup(self) -> None:
        # 会话登记由 screener 侧 bs_gate.acquire 完成（P0-3），此处不重复登录
        return None

    def fetch_full(self, code: str, years: int = 21) -> List[Dict[str, Any]]:
        if self._query is None:
            raise RuntimeError("baostock 源未注入 _query_rows（screener 未装载）")
        # years → start 由调用方按既有 FULL_START 口径给；协议上不重造日历逻辑
        return self._query(code, "1990-01-01", "2999-12-31")

    def fetch_interval(self, code: str, start: str, end: str) -> List[Dict[str, Any]]:
        if self._query is None:
            raise RuntimeError("baostock 源未注入 _query_rows（screener 未装载）")
        return self._query(code, start, end)


class TencentSource(_ImplMixin, BarSource):
    """腾讯公开日线：整票走 providers.tencent_bars（含清洗），区间走本模块共享函数。"""
    name = "tencent"

    def fetch_full(self, code: str, years: int = 21) -> List[Dict[str, Any]]:
        bars = self._impl("tencent_bars")(code, "1d")
        out = []
        for b in bars:
            d = str(b["date"])[:10]
            close = float(b.get("close") or b.get("high") or 0.0)
            vol = float(b.get("volume") or 0.0)
            out.append({"d": d, "o": float(b.get("open") or close),
                        "h": float(b.get("high") or 0.0), "l": float(b.get("low") or 0.0),
                        "c": close, "v": vol, "a": close * vol, "t": "1"})
        return out

    def fetch_interval(self, code: str, start: str, end: str) -> List[Dict[str, Any]]:
        return tencent_gap_fill(code, start, end)


class FutuSource(BarSource):
    """富途（美股，二期实现，20261208 施工单预留位兑现）。

    依赖 `futu`（富途 OpenD 的 Python 包）与一个运行中的 OpenD 网关进程。
    本机未装 `futu` 时：所有方法在真正触达网络前抛 RuntimeError（明确缺什么），
    不 import 失败即崩，方便测试用 stub 驱动。

    会话：`warmup()` 按需 import futu 并建立行情连接（进程级单例，
    照搬 baostock_gate 的「一次登录、全局复用、闸门串行」模式；
    富途 OpenD 是本地 TCP，无 baostock 那种进程级单 socket 单例坑，
    但同样非线程安全 → 内部用 threading.Lock 串行化读）。
    """
    name = "futu"

    def __init__(self, host: str = "127.0.0.1", port: int = 11111,
                 market: str = "US"):
        self._host = host
        self._port = port
        self._market = market
        self._quote_ctx = None
        self._lock = threading.Lock()

    # ---------- 会话 ----------

    def _ensure_quote_ctx(self):
        if self._quote_ctx is not None:
            return self._quote_ctx
        try:
            import futu as ft  # noqa: F401 - lazy，缺包时给明确报错
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                "futu-api 未安装（pip install futu-api），FutuSource 不可用："
                f"{exc}") from exc
        ctx = ft.OpenQuoteContext(host=self._host, port=self._port)
        self._quote_ctx = ctx
        return ctx

    def warmup(self) -> None:
        """建立 OpenD 行情连接（幂等，进程级复用）。"""
        with self._lock:
            self._ensure_quote_ctx()

    def shutdown(self) -> None:
        with self._lock:
            ctx = self._quote_ctx
            self._quote_ctx = None
        if ctx is not None:
            close_fn = getattr(ctx, "close", None)
            if callable(close_fn):
                close_fn()

    # ---------- 取数 ----------

    def _futu_code(self, code: str) -> str:
        """把内部代码转成富途约定：美股 `US.AAPL` / 港股 `HK.00700`。

        入参 code 约定为「市场前缀.代码」或纯代码；纯代码按 self._market 补前缀。
        已带 `US.`/`HK.` 的原样返回（不重复加）。
        """
        c = str(code).strip()
        for pfx in ("US.", "HK.", "SH.", "SZ."):
            if c.upper().startswith(pfx):
                return c.upper() if pfx in ("US.", "HK.") else c
        mkt = (self._market or "US").upper()
        return f"{mkt}.{c}"

    def _query_kline(self, code: str, start: str, end: str,
                     period: str = "K_DAY") -> List[Dict[str, Any]]:
        """区间拉取：调 OpenD `request_history_kline`，返回统一 bar 形状。

        富途接口：request_history_kline(code, start=..., end=..., max_count=...,
        autype=..., fields=[...]) → (ret, data, page_key)。
        - 返回列：time_key / open / close / high / low / volume / turnover（可选）。
        - 统一 bar 形状与本地缓存一致：{d,o,h,l,c,v,a,t}，t="1"（正常）/ "0"（停牌）。
        - 多返回行的 page_key 分页：循环取直到 page_key 为空或为空串。
        """
        with self._lock:
            ctx = self._ensure_quote_ctx()
        import futu as ft
        futu_code = self._futu_code(code)
        autype = getattr(ft, "AuType_Qfq", None)
        fields = getattr(ft, "KL_FIELD_ALL", None)

        out: List[Dict[str, Any]] = []
        page_key = None
        while True:
            with self._lock:
                ret, data, page_key = ctx.request_history_kline(
                    futu_code,
                    start=start,
                    end=end,
                    autype=autype,
                    fields=fields,
                    max_count=1000,
                    page_key=page_key,
                )
            if ret is None or (hasattr(ret, "name") and ret.name != "OK"):
                raise RuntimeError(f"futu request_history_kline failed: {ret} "
                                   f"(code={code})")
            for row in data.to_dict("records") if hasattr(data, "to_dict") else data:
                d = str(row.get("time_key") or row.get("time") or "")[:10]
                if not d:
                    continue
                o = float(row.get("open") or 0.0)
                h = float(row.get("high") or 0.0)
                lo = float(row.get("low") or 0.0)
                c = float(row.get("close") or 0.0)
                v = float(row.get("volume") or 0.0)
                a = float(row.get("turnover") or (c * v))
                out.append({"d": d, "o": o, "h": h, "l": lo, "c": c,
                            "v": v, "a": a, "t": "1"})
            if not page_key:
                break
        return out

    def fetch_full(self, code: str, years: int = 21) -> List[Dict[str, Any]]:
        import datetime as _dt
        _ = years  # futu 一次拿不到 21 年，按接口 max_count 分页在 _query_kline 内循环
        end = "2030-12-31"
        return self._query_kline(code, start="1970-01-01", end=end)

    def fetch_interval(self, code: str, start: str, end: str) -> List[Dict[str, Any]]:
        return self._query_kline(code, start, end)


REGISTRY: Dict[str, Dict[str, BarSource]] = {
    "cn_a": {
        "local": LocalSource(),
        "baostock": BaostockSource(),  # _query_rows 由 screener 装载后 set_impl 注入
        "tencent": TencentSource(),
    },
    # 美股：20261208 施工单预留位，二期兑现。缺 futu-api 时调用会明确报 RuntimeError。
    "us": {
        "futu": FutuSource(),
    },
}


class UnknownMarketError(RuntimeError):
    pass


def source_for(market: str, source: str) -> BarSource:
    """按 (market, source) 取注册源；未注册明确报错，不猜源。"""
    try:
        return REGISTRY[market][source]
    except KeyError:
        raise UnknownMarketError(f"未注册数据源 market={market} source={source}")


def set_impl(name: str, impl: Callable[[str, str, str], List[Dict[str, Any]]]) -> None:
    """screener 装载后注入 baostock 查询实现（避免 bar_source → screener 反向依赖）。"""
    REGISTRY["cn_a"]["baostock"]._query = impl  # noqa: SLF001 - 协议注入点


# ---------- 三档路由门面（P1：两档可执行，gap 档留二期） ----------

class ScreenerBackend:
    """fetch_bars 的本地判读/网络执行后端（screener 装载后注入）。

    tail_date：只读缓存头 512B（_head_last_date 同口径），不解析 rows；
    load_local：完整读本地缓存 rows；
    net_full：整票网络全量（screener 既有 _full_refetch/_tencent_fallback 链）。
    """
    __slots__ = ("tail_date", "load_local", "net_full")

    def __init__(self, tail_date: Callable[[str], Optional[str]],
                 load_local: Callable[[str], Optional[List[Dict[str, Any]]]],
                 net_full: Optional[Callable[[str, str], List[Dict[str, Any]]]] = None):
        self.tail_date = tail_date
        self.load_local = load_local
        self.net_full = net_full


def fetch_bars(code: str, end: str, market: str = "cn_a", backend: Optional[ScreenerBackend] = None,
               source: str = "auto") -> Tuple[List[Dict[str, Any]], str]:
    """缓存优先路由。返回 (bars, path)。

    P1 可执行档：
      "local_full"  本地尾日期 >= end（或本地无缺口语义）→ 零网络；
      "net_full"    本地无缓存 → 网络源整票全量（需 backend.net_full）。
    "local+gap"（本地缺尾段）P1 不在此实现：批量场景由 screener _prime_snapshot
    统一补数，单票场景由 screener fetch() 内 tencent_gap_fill 降级承担，
    避免此处每票触发网络破坏两阶段纪律。market != "cn_a" 走 REGISTRY 路由
    （未实现源明确抛异常）。
    """
    if market != "cn_a":
        src = source_for(market, source)
        rows = src.fetch_full(code)
        return rows, f"net_full:{src.name}"
    if backend is None:
        raise RuntimeError("fetch_bars(cn_a) 需要 ScreenerBackend（screener 装载后注入）")
    tail = backend.tail_date(code)
    if tail is not None and tail >= end:
        rows = backend.load_local(code)
        if rows:
            return rows, "local_full"
    if backend.net_full is None:
        raise RuntimeError("net_full 未注入：本地缺整票且无网络后端")
    return backend.net_full(code, end), "net_full"
