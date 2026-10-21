"""Local-only FastAPI application for the visual workbench."""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .engine import DataQualityError, analyze, demo_bundle
from .export import snapshot_html
from .private_loader import load
from .providers import canonical_symbol, market_bars

_P21 = load("p21")
_P21_SAMPLES = load("p21.samples")
_SCREENER = load("screener_v792")
PRIVATE_EXT_HINT = "private_ext/ 未安装：P2.1 引擎与 v7.92 选股属于私有扩展"


class AnalyzeRequest(BaseModel):
    symbol: str = Field(default="LOCAL", max_length=32)
    timeframe: str = Field(default="1d", max_length=8)
    source: str = Field(default="user_csv", max_length=64)
    bars: List[Dict[str, Any]] = Field(min_length=1, max_length=20000)


class ExportRequest(BaseModel):
    analysis: Dict[str, Any]


class P21Request(BaseModel):
    symbol: str = Field(default="LOCAL", max_length=32)
    timeframe: str = Field(default="1d", max_length=8)
    source: str = Field(default="user_csv", max_length=64)
    bars: List[Dict[str, Any]] = Field(min_length=1, max_length=20000)
    numeric: bool = True
    trigger_mode: str = Field(default="next_bar", max_length=32)
    lower_center: Optional[Dict[str, Any]] = None


class WatchlistRequest(BaseModel):
    symbols: List[str] = Field(min_length=1, max_length=200)


class ScreenRequest(BaseModel):
    scope: str = Field(default="watchlist", max_length=24)
    codes: Optional[List[str]] = Field(default=None, max_length=200)
    asof: Optional[str] = Field(default=None, max_length=10)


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


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {"status": "ok", "version": __version__, "execution_allowed": False}


@app.get("/api/demo")
def demo(symbol: str = Query(default="DEMO", max_length=24)) -> Dict[str, Any]:
    return demo_bundle(symbol)


@app.post("/api/analyze")
def analyze_bars(request: AnalyzeRequest) -> Dict[str, Any]:
    try:
        return analyze(request.bars, request.symbol, request.timeframe, request.source)
    except DataQualityError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/quote")
def quote(
    symbol: str = Query(min_length=1, max_length=24),
    source: str = Query(default="auto", pattern="^(auto|baostock|tencent|eastmoney)$"),
    years: int = Query(default=21, ge=1, le=30),
) -> Dict[str, Any]:
    try:
        provider_symbol = canonical_symbol(symbol)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    frames = {}
    failures = {}
    used_sources = set()
    for timeframe in ("1d", "60m", "30m", "5m"):
        try:
            bars, used = market_bars(provider_symbol, timeframe, source, years)
            used_sources.add(used)
            frames[timeframe] = analyze(bars, provider_symbol, timeframe, used)
        except Exception as exc:  # provider failures must remain visible per timeframe
            failures[timeframe] = str(exc)
    if not frames:
        raise HTTPException(status_code=503, detail={"message": "公开行情暂不可用", "failures": failures})
    return {
        "symbol": provider_symbol,
        "requested_symbol": symbol,
        "source": used_sources.pop() if len(used_sources) == 1 else "mixed",
        "is_synthetic": False,
        "frames": frames,
        "failures": failures,
    }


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
    result["meta"]["source"] = request.source
    return result


@app.get("/p21", response_class=HTMLResponse)
def p21_workbench() -> Any:
    page = STATIC / "p21.html"
    if not page.exists():
        raise HTTPException(status_code=404, detail="P2.1 页面缺失")
    return FileResponse(page)


@app.get("/api/watchlist")
def watchlist_get() -> Dict[str, Any]:
    return {"symbols": _load_watchlist(), "adjust": "none", "rule_version": "v7.92"}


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
    if _SCREENER is None:
        raise HTTPException(status_code=503, detail=PRIVATE_EXT_HINT)
    codes = request.codes if request.codes else _load_watchlist()
    codes = [item.strip() for item in codes if item and item.strip()]
    if not codes:
        raise HTTPException(status_code=422, detail="自选池为空")
    asof = request.asof or date.today().isoformat()
    try:
        result = _SCREENER.scan(codes, asof)
    except Exception as exc:  # noqa: BLE001 - 数据源异常统一转 502
        raise HTTPException(status_code=502, detail=f"选股扫描失败: {exc}") from exc
    result.update({"scope": request.scope, "adjust": "none", "rule_version": "v7.92", "codes": codes})
    return result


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
