"""Local-only FastAPI application for the visual workbench."""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, ranking_pool, result_cache
from .engine import DataQualityError, analyze, demo_bundle
from .export import snapshot_html
from .private_loader import load
from .providers import canonical_symbol, market_bars
from .resonance import build_resonance

_P21 = load("p21")
_P21_SAMPLES = load("p21.samples")
_SCREENER = load("screener_v792")
_SCREEN_TASKS = load("screen_tasks")
_MARKET_SCOPE = load("market_scope")
# 板块中文名（与前端 BOARD_LABEL 同口径）：board 延迟解析成分时先给 label，
# 让 409 提示与结果页首屏立即显示板块名，不必等 list_codes 返回。
_BOARD_LABELS = {
    "sh_a": "上海A股",
    "sz_a": "深圳A股",
    "cyb": "创业板",
    "kcb": "科创板",
    "orig_smb": "原中小板",
}
PRIVATE_EXT_HINT = "private_ext/ 未安装：P2.1 引擎与 v7.92 选股属于私有扩展"


class AnalyzeRequest(BaseModel):
    symbol: str = Field(default="LOCAL", max_length=32)
    timeframe: str = Field(default="1d", max_length=8)
    # 2026-12-15 词表统一：/api/analyze 不取数，source 只允许 user_csv。
    # 调用方原值转存 meta.source_requested，仅作审计，不参与 adjust_mode 推导。
    source: str = Field(default="user_csv", pattern="^user_csv$")
    bars: List[Dict[str, Any]] = Field(min_length=1, max_length=20000)


class ExportRequest(BaseModel):
    analysis: Dict[str, Any]


class P21Request(BaseModel):
    symbol: str = Field(default="LOCAL", max_length=32)
    timeframe: str = Field(default="1d", max_length=8)
    # P2.1 不取数：meta.source 由服务端权威固定为 user_csv（见 p21_labels L611-614），
    # 调用方声称值只写 source_requested 作审计。前端实际传复合标签
    # （SPA 详情页 `${meta.source}:p21`、独立 p21.html 传 bundled_hl_sample / sample.source），
    # 不能用 ^user_csv$ 硬校验（否则 422 渲染失败）；放宽为任意字符串，仅限长。
    source: str = Field(default="user_csv", max_length=64)
    bars: List[Dict[str, Any]] = Field(min_length=1, max_length=20000)
    numeric: bool = True
    trigger_mode: str = Field(default="next_bar", max_length=32)
    lower_center: Optional[Dict[str, Any]] = None


class WatchlistRequest(BaseModel):
    symbols: List[str] = Field(min_length=1, max_length=2000)


class ScreenRequest(BaseModel):
    scope: str = Field(default="watchlist", max_length=24)
    codes: Optional[List[str]] = Field(default=None, max_length=2000)
    asof: Optional[str] = Field(default=None, max_length=10)


class ScreenTaskRequest(BaseModel):
    scope: str = Field(default="watchlist", max_length=24)
    codes: Optional[List[str]] = Field(default=None, max_length=2000)
    asof: Optional[str] = Field(default=None, max_length=10)
    board: Optional[str] = Field(default=None, max_length=12)
    # 与设置页/结果页窗口控件同口径（10-90 交易日），防绕过前端传异常窗口
    window: Optional[int] = Field(default=None, ge=10, le=90)


DATA_DIR = Path(os.environ.get("CHANLUN_DATA_DIR", Path(__file__).resolve().parents[2] / "data"))
WATCHLIST_PATH = DATA_DIR / "watchlist.json"
DEFAULT_WATCHLIST = ["600671", "000001", "300059", "300573", "301522", "300750"]


def _load_watchlist() -> List[str]:
    if not WATCHLIST_PATH.exists():
        return list(DEFAULT_WATCHLIST)
    try:
        payload = json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return list(DEFAULT_WATCHLIST)
    return [str(item) for item in payload if str(item).strip()]


app = FastAPI(
    title="Chanlun Visual Research Workbench",
    version=__version__,
    description="Local research proxy only; no trading execution.",
)


@app.middleware("http")
async def _track_activity(request, call_next):
    """记录最近一次请求时间，供自动重启判断「是否有人在用」。"""
    from chanlun_visual import activity

    activity.touch()
    return await call_next(request)


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {"status": "ok", "version": __version__, "execution_allowed": False}


@app.get("/api/demo")
def demo(symbol: str = Query(default="DEMO", max_length=24)) -> Dict[str, Any]:
    return demo_bundle(symbol)


@app.post("/api/analyze")
def analyze_bars(request: AnalyzeRequest) -> Dict[str, Any]:
    try:
        return analyze(
            request.bars, request.symbol, request.timeframe, "user_csv",
            source_requested=request.source,
        )
    except DataQualityError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


_ALLOWED_FRAMES = ("1d", "60m", "30m", "5m")


def _load_frame(
    provider_symbol: str, timeframe: str, source: str, years: int
) -> Tuple[str, Dict[str, Any], str]:
    bars, used = market_bars(provider_symbol, timeframe, source, years)
    return timeframe, analyze(bars, provider_symbol, timeframe, used), used


@app.get("/api/quote")
def quote(
    symbol: str = Query(min_length=1, max_length=24),
    # 结构层只接受不复权源：东财为前复权，禁止入结构层（Q-01，2026-12-15）
    # quote 内部经 _load_frame 调用 analyze()，与 structure 同一函数，故同样封 eastmoney
    source: str = Query(default="auto", pattern="^(auto|local|baostock|tencent)$"),
    years: int = Query(default=21, ge=1, le=30),
    frames: str = Query(default="1d,60m,30m,5m", max_length=40),
) -> Dict[str, Any]:
    try:
        provider_symbol = canonical_symbol(symbol)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    wanted = [item for item in frames.split(",") if item in _ALLOWED_FRAMES] or list(_ALLOWED_FRAMES)
    wanted = list(dict.fromkeys(wanted))
    results: Dict[str, Dict[str, Any]] = {}
    failures = {}
    used_sources = set()
    with ThreadPoolExecutor(max_workers=len(wanted), thread_name_prefix="quote") as pool:
        futures = {
            pool.submit(_load_frame, provider_symbol, timeframe, source, years): timeframe
            for timeframe in wanted
        }
        for future in as_completed(futures):
            timeframe = futures[future]
            try:
                _, data, used = future.result()
            except Exception as exc:  # provider failures must remain visible per timeframe
                failures[timeframe] = str(exc)
                continue
            results[timeframe] = data
            used_sources.add(used)
    frames_payload = {timeframe: results[timeframe] for timeframe in wanted if timeframe in results}
    if not frames_payload:
        raise HTTPException(status_code=503, detail={"message": "公开行情暂不可用", "failures": failures})
    return {
        "symbol": provider_symbol,
        "requested_symbol": symbol,
        "source": used_sources.pop() if len(used_sources) == 1 else "mixed",
        "is_synthetic": False,
        "frames": frames_payload,
        "failures": failures,
    }


@app.get("/api/structure")
def structure(
    symbol: str = Query(min_length=1, max_length=24),
    timeframe: str = Query(default="1d", max_length=8),
    # 结构层只接受不复权源：东财为前复权，禁止入结构层（2026-12-15 口径裁定）
    source: str = Query(default="auto", pattern="^(auto|local|baostock|tencent)$"),
    years: int = Query(default=21, ge=1, le=30),
) -> Dict[str, Any]:
    """单票结构直出：从数据源取数 → 结构层纯函数，不挂接任何数字层字段。

    与 /api/analyze 分工：analyze 接收前端 bars（调试/上传场景），
    structure 从数据源取数（正式查看场景）。两者都只走结构层，区别仅在 bars 来源。
    """
    try:
        provider_symbol = canonical_symbol(symbol)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        bars, used = market_bars(provider_symbol, timeframe, source, years)
    except Exception as exc:  # provider failures surface as 5xx; structure is a thin passthrough
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    try:
        return analyze(bars, provider_symbol, timeframe, used)
    except DataQualityError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


_LABEL_POOL_FROM = (7, 96, "e")   # v7.96e 起起点池默认 chan segseg：seg_all == 走势端点


def _engine_at_least(ver: Any, base: Tuple[int, int, str]) -> bool:
    """比较 vX.Yz 形式的引擎版本（如 v7.96a）；无法解析时返回 False（保守跳过重标）。"""
    m = re.match(r"^v(\d+)\.(\d+)([A-Za-z]?)$", str(ver or "").strip())
    if not m:
        return False
    return (int(m.group(1)), int(m.group(2)), m.group(3).lower()) >= base


def _refresh_start_labels(result: Any) -> None:
    """v7.96k 展示层：按当前起点池口径重标 hits.start_label。

    历史任务/结果缓存里存的是旧标签（起点池已改 segseg 走势端点，旧数据仍写「确认层」），
    读取时统一刷新，保证前端与当前引擎口径一致。只改展示字段，不动任何判定。
    v7.96m-1：按任务自身的 engine_version 门控——v7.96e 之前（START_SOURCE=er）的
    任务 seg_all 实为 ER 段端点（真·确认层），不能按新口径重标。
    """
    if not isinstance(result, dict):
        return
    if not _engine_at_least(result.get("engine_version"), _LABEL_POOL_FROM):
        return
    try:
        from screener_v792 import _pool_start_label  # 延迟导入：扫描服务已加载该模块
    except Exception:  # noqa: BLE001 - 标签刷新失败绝不影响接口
        return
    labels: Dict[Tuple[Any, ...], str] = {}
    for item in (result.get("hits") or []):
        if not isinstance(item, dict):
            continue
        if not (item.get("pool_srcs") or item.get("pool_src")):
            continue
        try:
            item["start_label"] = _pool_start_label(
                item.get("pool_srcs"), item.get("pool_src"), item.get("up") is True)
        except Exception:  # noqa: BLE001 - 单条失败继续
            continue
        labels[_label_key(item.get("code"), item.get("up"), item.get("tag"),
                          item.get("date"), item.get("T1"), item.get("T2"))] = item["start_label"]
    # 诊断明细（resonance[].details）与 hits 同源同键，必须一起刷新——
    # 否则个股诊断页读 details 时仍显示旧任务的「确认层」标签。
    for point in (result.get("resonance") or []):
        if not isinstance(point, dict):
            continue
        for det in (point.get("details") or []):
            if not isinstance(det, dict):
                continue
            key = _label_key(point.get("code"), point.get("up"), det.get("tag"),
                             det.get("start_date"), det.get("T1"), det.get("T2"))
            lab = labels.get(key)
            if lab:
                det["start_label"] = lab


def _label_key(code: Any, up: Any, tag: Any, date: Any, t1: Any, t2: Any) -> Tuple[Any, ...]:
    return (code, bool(up), tag, date, t1, t2)


def _with_sequence_compat(payload: Any) -> Any:
    """读取层别名：v7.93 起 payload 键 recommend→sequence，旧前端仍读 recommend。

    仅在 result 含 sequence 且不含 recommend 时补别名，不改动任何计算字段。
    """
    if isinstance(payload, dict):
        result = payload.get("result")
        if isinstance(result, dict) and "sequence" in result and "recommend" not in result:
            result["recommend"] = result["sequence"]
        _refresh_start_labels(result)
    return payload


def _warm_recommend_bars() -> None:
    """后台预热总池 Top10；总池为空时回退最近单任务 Top10。"""
    points = ranking_pool.load_latest().get("overall") or []
    if not points and _SCREEN_TASKS is None:
        return
    task = None
    try:
        task = _SCREEN_TASKS.manager.latest()
    except Exception:  # noqa: BLE001 - 预热失败不影响服务
        task = None
    result = (task or {}).get("result") or {}
    if not points:
        points = result.get("sequence") or result.get("recommend") or []
    codes = [str(point.get("code") or "") for point in points][:10]
    for code in codes:
        if not code:
            continue
        try:
            market_bars(code, "1d", "auto", 21)
        except Exception:  # noqa: BLE001 - 单只失败继续下一只
            continue


def _close_trade_day(d: date) -> bool:
    """收盘重算交易日判断：优先复用 screen_tasks 的 trade_cal，无则用 weekday 规则。

    返回 True 表示「应触发重算」。注意：本函数只做调度判定，不改变任何选股口径。
    """
    try:
        cal = getattr(_SCREEN_TASKS, "trade_cal", None)
        if cal is not None and hasattr(cal, "is_trade_day"):
            return bool(cal.is_trade_day(d.isoformat()))
    except Exception:  # noqa: BLE001 - trade_cal 异常时回退 weekday 规则
        pass
    # 简单规则：周一至周五视为交易日（节假日由 trade_cal 精确处理，缺失时保守不过滤）
    return d.weekday() < 5


def _close_recompute_once(asof: Optional[str] = None) -> Dict[str, Any]:
    """收盘后结构层 + 展示缓存重算：遍历 watchlist（回退 Top20 总池）逐票取日线并落盘。

    只重算结构层（analyze）+ 结果缓存（result_cache.save），
    不调用 POST /api/screen、不跑数字层选股——避免收盘后全市场高负载与口径变更风险。
    """
    codes: List[str] = []
    try:
        codes = [str(c) for c in _load_watchlist() if str(c).strip()]
    except Exception:  # noqa: BLE001
        codes = []
    if not codes:
        # 回退：总池 Top20（watchlist 为空时）
        try:
            points = ranking_pool.load_latest().get("overall") or []
            codes = [str(p.get("code") or "") for p in points if p.get("code")][:20]
        except Exception:  # noqa: BLE001
            codes = []
    asof = asof or date.today().isoformat()
    done, failed, skipped = 0, 0, 0
    for code in codes:
        if not code:
            continue
        try:
            bars, used = market_bars(code, "1d", "auto", 21)
            if not bars:
                skipped += 1
                continue
            analysis = analyze(bars, code, "1d", used)
            # 结构层结果缓存：键含 engine_ver/asof/bars_fp（P2 规范），asof 用末根 K 线日期
            meta = analysis.get("meta") or {}
            asof_bar = str(meta.get("as_of") or bars[-1].get("date") or "")
            key = result_cache.make_key(
                kind="structure_close",
                code=code,
                tf="1d",
                source=used,
                engine_ver=__version__,
                asof=asof_bar,
                bars_fp=result_cache.bars_fingerprint(bars),
            )
            result_cache.save(key, analysis, kind="analyze")
            done += 1
        except Exception:  # noqa: BLE001 - 单票失败继续下一只
            failed += 1
    return {"asof": asof, "done": done, "failed": failed, "skipped": skipped, "codes": len(codes)}


async def _close_recompute_loop() -> None:
    """asyncio 后台任务：每交易日 15:05（Asia/Shanghai）触发一次收盘重算。

    apscheduler 未安装，用 asyncio 睡眠循环实现（施工单 B 允许）。每次循环对齐到下一
    个 15:05 触发点；触发后检查交易日，非交易日跳过。不自动跑全市场选股。
    """
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("Asia/Shanghai")
    except Exception:  # noqa: BLE001 - zoneinfo 缺失时退化为本地时区
        tz = None
    while True:
        now = datetime.now(tz) if tz else datetime.now()
        target = now.replace(hour=15, minute=5, second=0, microsecond=0)
        if now >= target:
            # 已过今日 15:05，推到明天（用 timedelta 避免月末 day+1 越界，如 11-30→31）
            target = target + timedelta(days=1)
        try:
            await asyncio.sleep((target - now).total_seconds())
        except asyncio.CancelledError:  # noqa: PERF203
            break
        today = target.date()
        if not _close_trade_day(today):
            continue
        try:
            await asyncio.to_thread(_close_recompute_once, today.isoformat())
        except Exception:  # noqa: BLE001 - 单轮失败不终止循环
            continue


def _schedule_close_recompute() -> None:
    """启动收盘重算后台任务（与 _schedule_bar_warmup 并列，独立线程）。"""
    threading.Thread(
        target=lambda: asyncio.run(_close_recompute_loop()), daemon=True, name="close-recompute"
    ).start()


@app.get("/api/recompute")
def recompute_manual(dry: bool = Query(default=False)) -> Dict[str, Any]:
    """手动触发收盘重算（测试/运维用）：重算结构层 + 展示缓存快照。

    dry=1 时只返回将重算的标的清单（asof/done=0），不实际写盘；
    否则执行一次 _close_recompute_once 并返回摘要。
    与 POST /api/screen 分工：本接口不跑数字层选股，不改变其手动语义。
    """
    if dry:
        codes: List[str] = []
        try:
            codes = [str(c) for c in _load_watchlist() if str(c).strip()]
        except Exception:  # noqa: BLE001
            codes = []
        return {"dry": True, "asof": date.today().isoformat(), "codes": codes, "note": "仅预览，未写盘"}
    return _close_recompute_once()


def _warm_universe() -> None:
    """启动预热：把所有板块当日成分写入本地缓存。

    2026-12-04：板块扫描首次调用 list_codes 要联网拉全市场清单（all + basic，
    约 1-2 分钟），前端会停在「获取板块成分 0%」。启动时后台预取一次，
    之后任何板块扫描直接读本地缓存。
    """
    try:
        _MARKET_SCOPE.warm_universe()
    except Exception:  # noqa: BLE001 - 预热失败不影响服务
        pass


@app.on_event("startup")
def _schedule_bar_warmup() -> None:
    threading.Thread(target=_warm_recommend_bars, daemon=True, name="bar-warmup").start()
    threading.Thread(target=_warm_universe, daemon=True, name="universe-warmup").start()
    _schedule_close_recompute()
    _schedule_scoring_warmup()
    _schedule_cleanup()


def _schedule_cleanup() -> None:
    """启动时后台跑一轮缓存保留策略（CHANLUN_CLEANUP=0 可关）。"""
    try:
        from . import cleanup

        cleanup.run_async()
    except Exception:  # noqa: BLE001 - 清理失败不影响服务启动
        pass


def _screen_busy() -> bool:
    """预热避让：最近一个选股任务还在跑时不抢 CPU（拿不到管理器就当空闲）。"""
    try:
        manager = _SCREEN_TASKS.manager
        latest = manager.latest() or {}
        return str(latest.get("status") or "") == "running"
    except Exception:  # noqa: BLE001 - 探测失败按空闲处理
        return False


def _schedule_scoring_warmup() -> None:
    """收盘后结构分预热调度线程（性能方案 P2-1，CHANLUN_WARMUP=0 可关）。"""
    from . import warmup

    threading.Thread(
        target=lambda: warmup.loop(busy_check=_screen_busy),
        daemon=True,
        name="scoring-warmup",
    ).start()


@app.get("/api/scoring/warmup")
def scoring_warmup_status() -> Any:
    """预热状态：最近一轮结果 + 是否正在跑 + 当前配置。"""
    from . import warmup

    return warmup.status()


@app.post("/api/scoring/warmup")
def scoring_warmup_start(
    force: bool = Query(default=False),
    limit: int = Query(default=0, ge=0),
) -> Any:
    """手动触发一轮预热（后台线程，立即返回）；force=1 跳过交易日/新鲜度/当日已跑校验。"""
    from . import warmup

    if warmup.is_running():
        return {"accepted": False, "reason": "already_running", "state": warmup.status()}
    threading.Thread(
        target=lambda: warmup.run(force=force, limit=limit, busy_check=_screen_busy),
        daemon=True,
        name="scoring-warmup-manual",
    ).start()
    return {"accepted": True, "state": warmup.status()}


@app.delete("/api/scoring/warmup")
def scoring_warmup_cancel() -> Any:
    """取消当前预热：已算分数保留，未算键留给盘中自然补算。"""
    from . import warmup

    warmup.cancel()
    return {"cancelled": True, "running": warmup.is_running()}


@app.get("/api/resonance")
def resonance(
    symbol: str = Query(min_length=1, max_length=24),
    profile: str = Query(default="swing", pattern="^(mid|swing|short)$"),
    # 结构层只接受不复权源：东财为前复权，禁止入结构层（2026-12-15 口径裁定）
    source: str = Query(default="auto", pattern="^(auto|local|baostock|tencent)$"),
    years: int = Query(default=21, ge=1, le=30),
) -> Dict[str, Any]:
    try:
        provider_symbol = canonical_symbol(symbol)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # 结果缓存已内移到 build_resonance：key 覆盖实际参与计算的全部级别，
    # 避免这里预取日线、内部再按级别取数造成的「key 与实际数据不同源」。
    result = build_resonance(provider_symbol, profile, source, years)
    if result["alignment"]["verdict"] == "insufficient_data":
        raise HTTPException(
            status_code=503,
            detail={"message": "操作级别数据不可用", "failures": result.get("failures", {})},
        )
    return result


@app.post("/api/export/html", response_class=HTMLResponse)
def export_html(request: ExportRequest) -> HTMLResponse:
    try:
        return HTMLResponse(snapshot_html(request.analysis))
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="分析结果不符合导出契约") from exc


@app.get("/api/p21/info")
def p21_info() -> Dict[str, Any]:
    if _P21 is None or _P21_SAMPLES is None:
        return {"available": False, "reason": PRIVATE_EXT_HINT}
    return {"available": True, "engine": _P21.engine_info(), "samples": list(_P21_SAMPLES.SAMPLE_CODES)}


@app.get("/api/p21/sample")
def p21_sample(symbol: Optional[str] = Query(default=None, max_length=32)) -> Dict[str, Any]:
    if _P21_SAMPLES is None:
        raise HTTPException(status_code=503, detail=PRIVATE_EXT_HINT)
    try:
        code, bars = _P21_SAMPLES.load_sample_bars(symbol)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "symbol": code,
        "timeframe": "1d",
        "source": "bundled_hl_sample",
        "bars": bars,
        "note": "本地缓存样本仅含高/低；开收价取高低中值，P2.1 判定只用高/低",
    }


@app.post("/api/p21/labels")
def p21_labels(request: P21Request) -> Dict[str, Any]:
    if _P21 is None:
        raise HTTPException(status_code=503, detail=PRIVATE_EXT_HINT)
    # 数字计算结果缓存：入参（K线+参数）与引擎版本都不变时，结论必然相同。
    # P2 缓存键规范：本调用属纯数字层（P2.1），不含结构层组件 engine_ver/asof/bars_fp，
    # 按分层原则不改调用点（make_key 回退旧式兼容分支）。
    cache_key = result_cache.make_key(
        kind="p21",
        symbol=request.symbol,
        timeframe=request.timeframe,
        source=request.source,
        numeric=request.numeric,
        trigger_mode=request.trigger_mode,
        lower_center=request.lower_center,
        version=result_cache.version(),
        fp=result_cache.bars_fingerprint(request.bars),
    )
    cached = result_cache.load(cache_key)
    if cached is not None:
        cached.setdefault("meta", {})["cache"] = "hit"
        return cached
    try:
        result = _P21.run_labels(
            request.bars,
            request.symbol,
            numeric=request.numeric,
            trigger_mode=request.trigger_mode,
            lower_center=request.lower_center,
        )
    except _P21.P21EngineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result["meta"]["timeframe"] = request.timeframe
    # 2026-12-15 词表统一：与 /api/analyze 同构。meta.source 固定为服务端权威值，
    # 调用方声称值只写 source_requested，不再直接改写溯源字段。
    result["meta"]["source_requested"] = request.source
    result["meta"]["source"] = "user_csv"
    result_cache.save(cache_key, result, kind="p21")
    return result


@app.get("/p21", response_class=HTMLResponse)
def p21_workbench() -> Any:
    page = Path(__file__).resolve().parent / "p21.html"
    if not page.exists():
        raise HTTPException(status_code=404, detail="P2.1 页面缺失")
    return FileResponse(page)


@app.get("/api/watchlist")
def watchlist_get() -> Dict[str, Any]:
    return {"symbols": _load_watchlist(), "adjust": "none", "rule_version": "v7.92"}


def fetch_fundamentals(codes: List[str]) -> Dict[str, Any]:
    """基本面抽象契约（B5 只留契约）：默认未配置，返回空映射。

    未来接入真实数据源时在此实现；前端读到 available:false 即显示「基本面 · 未接入」。
    """
    del codes  # 契约占位
    return {}


@app.get("/api/fundamental")
def fundamental(codes: str = Query(default="", max_length=4000)) -> Dict[str, Any]:
    del codes  # 契约占位；将来按逗号分隔 codes 查真实源
    data = fetch_fundamentals([])
    if data:
        return {"available": True, "fundamentals": data}
    return {"available": False, "reason": "not_configured"}


@app.get("/api/universe/sectors")
def universe_sectors() -> Dict[str, Any]:
    """板块分类与数量预览（T12）：信息补全，不放开实际扫描。"""
    if _MARKET_SCOPE is None:
        return {"available": False, "reason": PRIVATE_EXT_HINT}
    try:
        return _MARKET_SCOPE.get_sectors()
    except Exception as exc:  # noqa: BLE001 - 取数失败降级
        return {"available": False, "reason": str(exc)}


@app.put("/api/watchlist")
def watchlist_put(request: WatchlistRequest) -> Dict[str, Any]:
    cleaned: List[str] = []
    for item in request.symbols:
        code = item.strip().lower()
        if code and code not in cleaned:
            cleaned.append(code)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    WATCHLIST_PATH.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"symbols": cleaned}


@app.post("/api/screen")
def screen(request: ScreenRequest) -> Dict[str, Any]:
    public_mode = _SCREENER is None
    if not public_mode and _SCREEN_TASKS is not None and getattr(_SCREEN_TASKS.manager, "restarting", False):
        raise HTTPException(
            status_code=503,
            detail="服务正在回收内存，请稍后自动重试",
            headers={"Retry-After": "3"},
        )
    codes = request.codes if request.codes else _load_watchlist()
    codes = [item.strip() for item in codes if item and item.strip()]
    if not codes:
        raise HTTPException(status_code=422, detail="自选池为空")
    asof = request.asof or date.today().isoformat()
    try:
        if public_mode:
            # 私有层缺失（如未安装私有包）时回退公开结构引擎：判据为中枢突破/线段转折/背驰。
            from . import public_screener

            result = public_screener.scan(codes, asof)
        else:
            result = _SCREENER.scan(codes, asof)
    except Exception as exc:  # noqa: BLE001 - 数据源异常统一转 502
        raise HTTPException(status_code=502, detail=f"选股扫描失败: {exc}") from exc
    result.update({
        "scope": request.scope,
        "adjust": "none",
        "rule_version": "public-structure-1" if public_mode else "v7.92",
        "codes": codes,
    })
    return result


def _cache_ready_stats(codes: List[str]) -> Tuple[int, int]:
    """统计已存在的日线缓存数（cache_ready）与缺失数（cache_missing）。"""
    if _SCREENER is None:
        return 0, len(codes)
    ready = 0
    for code in codes:
        try:
            if _SCREENER._cache_exists(code):
                ready += 1
        except Exception:  # noqa: BLE001 - 统计失败不影响主流程
            cache_dir = _SCREENER.CACHE_DIR
            if (cache_dir / f"{code.replace('.', '_')}.json").exists():
                ready += 1
    return ready, len(codes) - ready


def _screen_task_manager() -> Any:
    if _SCREEN_TASKS is None:
        raise HTTPException(status_code=503, detail=PRIVATE_EXT_HINT)
    return _SCREEN_TASKS.manager


# ---------- 公开版任务回退（私有层缺失时使用） ----------
# 无私有 screen_tasks 时，前端选股页仍按「建任务 → 轮询 → 取结果」三步走；
# 这里用同步执行 + 内存任务表满足同一协议，状态直接落 done。
_PUBLIC_TASKS: Dict[str, Any] = {}
_PUBLIC_TASK_ORDER: List[str] = []


def _public_task_payload(task_id: str, scope: str, asof: str, window: int,
                         result: Dict[str, Any]) -> Dict[str, Any]:
    now = datetime.now().isoformat(timespec="seconds")
    return {
        "task_id": task_id,
        "status": "done",
        "scope": scope,
        "board": None,
        "board_label": None,
        "total": result.get("total", 0),
        "processed": result.get("total", 0),
        "hits": len(result.get("hits") or []),
        "rejected": len(result.get("rejected") or []),
        "errors": len(result.get("errors") or []),
        "error_details": (result.get("errors") or [])[:20],
        "current_code": None,
        "elapsed_sec": result.get("elapsed"),
        "eta_sec": 0,
        "last_update": now,
        "phase": "done",
        "asof": asof,
        "window": window,
        "created_at": now,
        "engine": "public",
        "engine_version": result.get("engine_version"),
        "result": result,
    }


def _public_task_create(request: "ScreenTaskRequest") -> Dict[str, Any]:
    """无私有任务系统时：同步跑公开结构引擎，返回已完成任务快照。"""
    from . import public_screener

    if request.scope == "watchlist":
        codes = _load_watchlist()
    elif request.scope == "codes":
        codes = [c for c in (request.codes or []) if c]
    else:
        raise HTTPException(status_code=422, detail="公开版仅支持 watchlist / codes 扫描")
    if not codes:
        raise HTTPException(status_code=422, detail="自选池为空")
    asof = request.asof or date.today().isoformat()
    window = request.window or 30
    result = public_screener.scan(codes, asof, window=window)
    result.update({"scope": request.scope, "adjust": "none",
                   "rule_version": "public-structure-1", "codes": codes})
    task_id = "public-" + datetime.now().strftime("%Y%m%d%H%M%S%f")
    payload = _public_task_payload(task_id, request.scope, asof, window, result)
    payload["stats"] = _screen_stats(result)
    _PUBLIC_TASKS[task_id] = payload
    _PUBLIC_TASK_ORDER.append(task_id)
    return _slim_task(payload, True)


def _public_task_latest() -> Optional[Dict[str, Any]]:
    if not _PUBLIC_TASK_ORDER:
        return None
    payload = dict(_PUBLIC_TASKS[_PUBLIC_TASK_ORDER[-1]])
    payload["stats"] = _screen_stats(payload.get("result"))
    return payload


def _public_task_get(task_id: str) -> Optional[Dict[str, Any]]:
    payload = _PUBLIC_TASKS.get(task_id)
    if payload is None:
        return None
    out = dict(payload)
    out["stats"] = _screen_stats(out.get("result"))
    return out


@app.post("/api/screen/tasks")
def screen_task_create(request: ScreenTaskRequest) -> Any:
    if _SCREEN_TASKS is None or _SCREENER is None:
        return _public_task_create(request)
    manager = _screen_task_manager()
    codes_provider = None
    if request.scope == "watchlist":
        codes = _load_watchlist()
    elif request.scope == "board":
        # R7：拒绝前端传码
        if request.codes:
            raise HTTPException(status_code=422, detail="board 模式不接受自定义代码，代码由后端生成")
        if not request.board:
            raise HTTPException(status_code=422, detail="board 模式必须指定 board")
        # 2026-12-01：延迟解析板块成分。list_codes 无当日 universe 缓存时会联网数十秒，
        # 同步执行会把「点击→跳转 result」拖到很久（科创板尤甚）。这里只建任务并秒回，
        # 由后台 _run 线程取清单后回填 codes / total / board_label。
        codes = []
        codes_provider = lambda: _MARKET_SCOPE.list_codes(request.board, day=request.asof)
    else:
        raise HTTPException(status_code=422, detail=f"未知 scope: {request.scope}")
    if not codes and request.scope != "board":
        raise HTTPException(status_code=422, detail="自选池为空")
    asof = request.asof or date.today().isoformat()
    try:
        task = manager.start(
            request.scope,
            codes,
            asof,
            request.window or 30,
            board=request.board if request.scope == "board" else None,
            board_label=_BOARD_LABELS.get(request.board) if request.scope == "board" else None,
            codes_provider=codes_provider,
        )
    except _SCREEN_TASKS.TaskBusyError as exc:
        return JSONResponse(status_code=409, content={"running": exc.running.to_dict()})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 兼容测试桩（SimpleNamespace 无 RestartingError 属性）
        if type(exc).__name__ == "RestartingError":
            return JSONResponse(
                status_code=503,
                content={"detail": str(exc)},
                headers={"Retry-After": "3"},
            )
        raise
    payload = task.to_dict()
    if request.scope == "board":
        payload["board"] = request.board
        payload["cache_ready"], payload["cache_missing"] = _cache_ready_stats(codes)
        # 预算：miss×3.6（首拉）+ total×0.05（复算），与 v2 施工单 0.1 节口径一致
        payload["estimated_seconds"] = int(round(payload["cache_missing"] * 3.6 + task.total * 0.05))
    else:
        # T4 预算预检：按实测单票约 3.6 秒估算总耗时，供前端超 10 分钟弹二次确认
        payload["estimated_seconds"] = int(round(task.total * 3.6))
    return _with_sequence_compat(payload)


_SLIM_DROP = ("observed",)


def _stamp_rule_version(payload: Any) -> Any:
    """任务链路本身不写口径字段，此处补齐：前端读 task.result.rule_version。"""
    if isinstance(payload, dict):
        result = payload.get("result")
        if isinstance(result, dict):
            result.setdefault("rule_version", "public-structure-1" if _SCREENER is None else "v7.92")
            result.setdefault("adjust", "none")
            result.setdefault("scope", payload.get("scope"))
            result.setdefault("codes", [])
    return payload


def _slim_task(payload: Any, include_result: bool = True) -> Any:
    _stamp_rule_version(payload)
    """结果页只读 hits / sequence：剔除观察集大数组，只保留条数。

    实测任务 JSON 22.7MB，其中 observed 18748 条约占 20MB，页面完全不用；
    剔除后首屏响应降到百 KB 级。需要全量时加 ?full=1。

    注意：resonance（约 120KB）不能剔——首页共振面板/图上 overlay（App.tsx）
    与详情页三链共振明细（stock-detail.html）都读 result.resonance，且走的都是
    不带 full=1 的默认路径。

    稳健加固（include_result=False，供运行中轮询）：
        任务运行中（尤其结构分补算阶段）result 已存在但每 2s 轮询都会重传整份
        hits/resonance（实测 511 票已 4.09MB，1370 票更大），前端主线程反复解析
        大 JSON 会卡顿。轮询时传 include_result=0 只返回进度与统计，done 前不传
        result；补算收尾时前端再拉一次完整结果。stats 在调用前已由 result 聚合，
        剔除 result 不影响命中统计展示。
    """
    if not isinstance(payload, dict):
        return payload

    result = payload.get("result")
    if not isinstance(result, dict):
        # result 尚未生成：仅需在 lite 模式下显式裁掉空 result 键，保持响应稳定
        if not include_result and "result" in payload:
            slim = dict(payload)
            slim.pop("result", None)
            return slim
        return payload

    slim = dict(payload)
    if not include_result:
        # 运行中轮询：不传大数组，只保留已聚合的 stats / 进度字段
        slim.pop("result", None)
        slim["result_omitted"] = True
        return slim

    trimmed = dict(result)
    for key in _SLIM_DROP:
        value = trimmed.pop(key, None)
        if isinstance(value, list):
            trimmed[key + "_omitted"] = len(value)
    slim["result"] = trimmed
    return slim


def _screen_stats(result: Any) -> Dict[str, Any]:
    """v7.94w：任务级只读统计（方案 C 落地效果），不改选股口径、不写盘。

    全部由 result.hits / result.resonance 现场聚合，历史任务同样可算，
    不需要重跑，也不新增存储字段。
    """
    if not isinstance(result, dict):
        return {}
    hits = result.get("hits") or []
    points = result.get("resonance") or []
    primary = sum(1 for h in hits if (h.get("start_level") or "primary") == "primary")
    codes = {h.get("code") for h in hits if h.get("code")}
    return {
        "hits_total": len(hits),
        "hits_primary": primary,
        "hits_secondary": len(hits) - primary,
        "stocks_hit": len(codes),
        "resonance_points": len(points),
        "resonance_secondary_only": sum(1 for p in points if p.get("secondary_only")),
        "buy_type_available": sum(1 for h in hits if h.get("buy_type")),
    }


@app.get("/api/screen/ranking-pool/latest")
def screen_ranking_pool_latest() -> Dict[str, Any]:
    """只读统一池快照，不触发扫描、行情更新或结构分补算。"""
    return ranking_pool.load_latest()


@app.get("/api/screen/tasks/latest")
def screen_task_latest(
    full: bool = Query(default=False),
    include_result: bool = Query(default=True),
) -> Any:
    if _SCREEN_TASKS is None or _SCREENER is None:
        task = _public_task_latest()
        if task is None:
            raise HTTPException(status_code=404, detail="无历史扫描任务")
        return task if full else _slim_task(task, include_result)
    manager = _screen_task_manager()
    task = manager.latest()
    if task is None:
        raise HTTPException(status_code=404, detail="无历史扫描任务")
    payload = _with_sequence_compat(task)
    payload["stats"] = _screen_stats(payload.get("result"))
    return payload if full else _slim_task(payload, include_result)


@app.get("/api/screen/tasks/{task_id}")
def screen_task_get(
    task_id: str,
    full: bool = Query(default=False),
    include_result: bool = Query(default=True),
) -> Any:
    if _SCREEN_TASKS is None or _SCREENER is None:
        task = _public_task_get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return task if full else _slim_task(task, include_result)
    manager = _screen_task_manager()
    task = manager.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    payload = _with_sequence_compat(task)
    payload["stats"] = _screen_stats(payload.get("result"))
    return payload if full else _slim_task(payload, include_result)


@app.post("/api/screen/tasks/{task_id}/cancel")
def screen_task_cancel(task_id: str) -> Dict[str, Any]:
    if _SCREEN_TASKS is None or _SCREENER is None:
        task = _public_task_get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return task
    manager = _screen_task_manager()
    task = manager.cancel(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


@app.post("/api/screen/tasks/{task_id}/force-release")
def screen_task_force_release(task_id: str) -> Dict[str, Any]:
    """卡死兜底：释放单飞锁并置 cancelled（不杀线程，线程本身不可中断）。

    调用即视为显式确认；仅 pending/running 可释放，终态任务返回 409。
    """
    manager = _screen_task_manager()
    probe = manager.get(task_id)
    if probe is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if probe.get("status") not in ("running", "pending"):
        raise HTTPException(status_code=409, detail="任务已处于终态，无需强制释放")
    released = manager.force_release(task_id)
    if released is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return released


STATIC = Path(__file__).resolve().parent / "static"
if (STATIC / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(STATIC / "assets")), name="assets")


@app.get("/{path:path}", include_in_schema=False)
def spa(path: str = "") -> Any:
    index = STATIC / "index.html"
    if not index.exists():
        return HTMLResponse(
            "<h1>前端尚未构建</h1><p>请运行 <code>npm --prefix ui run build</code>。</p>",
            status_code=503,
        )
    candidate = (STATIC / path).resolve()
    if path and candidate.is_file() and STATIC in candidate.parents:
        return FileResponse(candidate)
    return FileResponse(index, headers={"Cache-Control": "no-cache, must-revalidate"})
