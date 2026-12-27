"""结构分（研究代理）：只打分，不做否决、不排序、不给交易指令。

维度与权重（满分 100，买方向；卖方向按镜像对称）。

2026-12-13 用户裁定：结构分全部由 chan.py 产出——去掉自研价差域背驰，
「位置」改为「区间套」，「完成度」「完整性」两个维度删除。

| 维度 | 权重 | 说明 |
|---|---|---|
| 区间套 | 45 | 同一终2 上 chan.py 同向买卖点覆盖的级别数：一级 15 / 二级 30 / 三级 45 / 无 0 |
| 背驰 | 35 | chan.py MACD 域背驰确认：段级及以上趋势 35 / 段级及以上盘整 26 / 笔级趋势 15 / 笔级盘整 11 / 无 0 |
| 买卖点 | 20 | chan.py 点类型：一类 20 / 盘整一类 14 / 二类 9 / 三类 5 / 无 0 |

口径：

- 「终2」取数字层最近 TERM2_WIN 根的同向极值（structure_parent._term2）；
  成组范围为终2 ±BSP_TOL(3) 根内、同方向的 chan.py BSP，笔/段/走势三级汇总
  （笔与段在 `bsp_points`，走势在 `bsp_trend_points`），与「级别共振标识」卡同一规则。
- 区间套按组内出现过的级别种类数计档，级别不足不臆造、不补位。
- 背驰取组内最强档（趋势优先），同档保留级别更高者；二类、三类点没有背驰率，记 0。
- 用户裁定删除的两个维度不再落分：位置（由区间套取代）、完成度与完整性。
分数只表达「1d 结构对数字方向的支持程度」，不表达买卖建议，也不参与阈值判断；
最终如何取舍由人判读。分项与证据逐条返回，便于复核与后续按分位归一。
"""

from collections import OrderedDict
from threading import Lock
from typing import Any, Dict, List, Optional

from . import structure_parent
from .engine import structure_core, _bsp_enabled
from .providers import market_bars
from . import result_cache

WEIGHTS = {"nest": 45, "divergence": 35, "signal": 20}
# 区间套档位：同一终2 上出现几个级别的 chan.py 同向买卖点（一级 15 / 二级 30 / 三级 45）
NEST_POINTS = {1: 15, 2: 30, 3: 45}
# 背驰档位（chan.py MACD 域）：(级别在段级及以上, 是否趋势背驰)
DIV_POINTS = {(True, "1"): 35, (True, "1p"): 26, (False, "1"): 15, (False, "1p"): 11}
# 买卖点档位：chan.py BSP 类型（1 趋势一类 / 1p 盘整一类 / 2·2s 二类 / 3a·3b 三类）
SIGNAL_POINTS = {"1": 20, "1p": 14, "2": 9, "2s": 9, "3a": 5, "3b": 5}
# 区间套成组容差（根）：与 private_ext/p21_engine/chan_segseg._NEST_BAR_TOL 同口径
BSP_TOL = 3
# 级别排序：走势 > 线段 > 笔
LEVEL_RANK = {"segseg": 3, "seg": 2, "bi": 1}
LEVEL_CN = {"segseg": "走势", "seg": "线段", "bi": "笔"}
# 口径版本：权重表/维度变化时 bump，避免读到旧权重的结构分缓存
SCORING_VERSION = "structure.p18.chanpy-ddgg-classify"
# 只判近期结构：限制参与计算的最近日线根数（0=不限制）：800 根≈3 年
STRUCTURE_MAX_BARS = 800
# 背驰窗口：全量或 ≥2000 根（800 根会把长级别背驰截断成反向记录）
DIVERGENCE_MAX_BARS = 2000
# 进程内结果缓存：同一服务进程内重复扫描/切页回看直接命中（磁盘前先查内存）。
# 单票结果约 3~5KB，4096 条约 15~20MB，滚动淘汰。
_STORE_MAX = 4096
_STORE: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_STORE_LOCK = Lock()


def _store_get(key: str) -> Optional[Dict[str, Any]]:
    with _STORE_LOCK:
        hit = _STORE.get(key)
        if hit is not None:
            _STORE.move_to_end(key)
        return hit


def _store_put(key: str, value: Dict[str, Any]) -> None:
    with _STORE_LOCK:
        _STORE[key] = value
        _STORE.move_to_end(key)
        while len(_STORE) > _STORE_MAX:
            _STORE.popitem(last=False)


def clear_memory_cache() -> None:
    """清空进程内结构分缓存（测试与口径切换用）。"""
    with _STORE_LOCK:
        _STORE.clear()


def _chan_group(parent: Dict[str, Any], side: str, t2_bar: Optional[int]) -> List[Dict[str, Any]]:
    """终2 ±BSP_TOL 根内、与本方向一致的 chan.py BSP 点（笔/段/走势三级汇总）。

    与「级别共振标识」卡同一成组规则：同方向、同一终2 附近、按级别归并。
    """
    if t2_bar is None:
        return []
    want_buy = side == "buy"
    out: List[Dict[str, Any]] = []
    for key in ("bsp_points", "bsp_trend_points"):
        for p in parent.get(key) or []:
            bar = p.get("bar")
            if bar is None or bool(p.get("is_buy")) != want_buy:
                continue
            if abs(int(bar) - int(t2_bar)) > BSP_TOL:
                continue
            out.append(p)
    type_rank = {"1": 0, "1p": 1, "2": 2, "2s": 2, "3a": 3, "3b": 3}
    out.sort(key=lambda p: (-LEVEL_RANK.get(p.get("level"), 0),
                            type_rank.get(str(p.get("type")), 4)))
    return out


def _levels_of(group: List[Dict[str, Any]]) -> List[str]:
    """组内出现过的级别（走势 > 线段 > 笔，去重保序）。"""
    seen = set()
    levels: List[str] = []
    for p in group:
        lv = p.get("level")
        if lv and lv not in seen:
            seen.add(lv)
            levels.append(lv)
    return levels


def _point_text(p: Dict[str, Any]) -> str:
    """级别 + BSP 类型，如「线段1p」「笔1」。"""
    return "{}{}".format(LEVEL_CN.get(p.get("level"), p.get("level") or "?"), p.get("type"))


def _nest_component(
    group: List[Dict[str, Any]], term_date: Any, term_price: Any
) -> Dict[str, Any]:
    """区间套 45：同一终2 上 chan.py 同向买卖点的级别数，一级 15 / 二级 30 / 三级 45。"""
    levels = _levels_of(group)
    head = "终2 {} @{}".format(term_date, term_price)
    if not levels:
        return {
            "points": 0,
            "level_count": 0,
            "levels": [],
            "evidence": "{}：chan.py 无同向买卖点，未成区间套".format(head),
        }
    count = min(3, len(levels))
    shown = []
    for lv in levels[:count]:
        first = next(p for p in group if p.get("level") == lv)
        shown.append(_point_text(first))
    return {
        "points": NEST_POINTS[count],
        "level_count": count,
        "levels": levels,
        "evidence": "{}：{} 级同终2（{}）".format(head, count, "、".join(shown)),
    }


def _divergence_component(group: List[Dict[str, Any]]) -> Dict[str, Any]:
    """背驰 35：chan.py MACD 域背驰确认，按背驰性质（趋势/盘整）与级别分档。

    档位：段级及以上趋势背驰 35 / 段级及以上盘整背驰 26 /
    笔级趋势背驰 15 / 笔级盘整背驰 11；二类、三类无背驰率记 0。
    2026-12-18 用户裁定：去掉 _nature_of 自研判定，nature 直接由 chan.py type 直译
    （1→趋势背驰、1p→盘整背驰）；vendor 的 T1 已改为严格趋势定义（线段内至少 2 个
    同级别中枢、同向且震荡区间 [dd,gg] 不重叠（不触及）、两中枢之间不回到前一中枢震荡区间），
    不满足落 T1P。
    档位按 type 取；组内取最强档，同档保留级别更高者。
    """
    div = [p for p in group if p.get("type") in ("1", "1p")]
    if not div:
        if not group:
            return {"points": 0, "evidence": "chan.py 无同向买卖点，MACD 域未确认背驰"}
        return {
            "points": 0,
            "evidence": "chan.py 仅 {}（二类/三类无背驰率）".format(
                "、".join(_point_text(p) for p in group[:3])
            ),
        }
    best_points = -1
    best: Optional[Dict[str, Any]] = None
    for p in div:  # 已按「级别高→低、类型 1→1p」排序
        outer = LEVEL_RANK.get(p.get("level"), 0) >= LEVEL_RANK["seg"]
        points = DIV_POINTS.get((outer, str(p.get("type"))), 0)
        if points > best_points:
            best_points, best = points, p
    nature = str(best.get("nature") or ("趋势背驰" if best.get("type") == "1" else "盘整背驰"))
    drate = best.get("divergence_rate")
    rate_txt = "drate {:.2f}".format(drate) if drate is not None else "drate 未记录"
    return {
        "points": best_points,
        "evidence": "chan.py {}·{}·{}·@{}（MACD 域独立确认）".format(
            LEVEL_CN.get(best.get("level"), best.get("level")), nature or "背驰", rate_txt, best.get("date")
        ),
    }


def _signal_component(group: List[Dict[str, Any]]) -> Dict[str, Any]:
    """买卖点 20：chan.py 点类型分档（1 > 1p > 2/2s > 3a/3b），取组内最高档。"""
    if not group:
        return {"points": 0, "evidence": "chan.py 无同向买卖点"}
    points, best = max(
        ((SIGNAL_POINTS.get(str(p.get("type")), 0), p) for p in group),
        key=lambda pair: pair[0],
    )
    return {
        "points": points,
        "evidence": "chan.py {}·{}·@{}".format(_point_text(best), best.get("price"), best.get("date")),
    }


def _engine_bars(rows: Optional[Any]) -> Optional[List[Dict[str, Any]]]:
    """把调用方传入的行情行归一成 engine 需要的字段；结构不完整时返回 None。

    支持的输入：
    - 同构字典行（date/open/high/low/close）→ 直接使用；
    - 可无损换算的字典行（d/o/h/l/c）→ 换算；
    - P0-A 内存缓存：紧凑元组 (date_int, open, high, low, close) → 还原；
    其余（如选股缓存行 {d,h,l,t}，缺 open/close）返回 None，让调用方回退读盘，
    避免用猜测出来的价格改变评分口径。
    """
    if not rows:
        return None
    head = rows[0]
    if isinstance(head, dict):
        if all(key in head for key in ("date", "open", "high", "low", "close")):
            return list(rows)
        if not all(key in head for key in ("d", "o", "h", "l", "c")):
            return None
        converted: List[Dict[str, Any]] = []
        try:
            for row in rows:
                converted.append({
                    "date": str(row["d"])[:10],
                    "open": float(row["o"]),
                    "high": float(row["h"]),
                    "low": float(row["l"]),
                    "close": float(row["c"]),
                    "volume": None if row.get("v") is None else float(row["v"]),
                })
        except (KeyError, TypeError, ValueError):
            return None
        return converted
    # P0-A：扫描阶段预取的内存元组（date_int 形如 20261113）
    if isinstance(head, (tuple, list)) and len(head) == 5:
        converted = []
        try:
            for row in rows:
                stamp = str(int(row[0]))
                converted.append({
                    "date": "{}-{}-{}".format(stamp[:4], stamp[4:6], stamp[6:8]),
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                })
        except (IndexError, TypeError, ValueError):
            return None
        return converted
    return None


def structure_cache_key(
    symbol: str,
    side: str,
    timeframe: str,
    source: str,
    years: int,
    bars: List[Dict[str, Any]],
) -> str:
    """结构分缓存键（唯一构造点）。

    抽出来是为了让 `/api/resonance` 能按同一口径回读结构分记录里的 `_parent`
    （1d 的 chan.py BSP 两边同源，没必要算两遍）。改键组件必须只改这里，
    否则两处会漂移、复用静默失效。
    """
    return result_cache.make_key(
        kind="structure",
        code=symbol,
        side=side,
        tf=timeframe,
        source=source,
        years=years,
        engine_ver=SCORING_VERSION,
        fingerprint=result_cache.structure_version(),
        # BSP 开关会改变 engine 的 candidate_signals（追加并重排），必须进键；
        # 两者都是进程内常量，不会造成必然 miss。
        bsp_enabled=1 if _bsp_enabled() else 0,
        scoring_ver=SCORING_VERSION,
        # 父级装配口径：与结构分白名单同源指纹，父级逻辑一变旧分自动失效
        parent_ver=structure_parent.version(),
        max_bars=STRUCTURE_MAX_BARS,
        diverge_bars=DIVERGENCE_MAX_BARS,
        asof=str(bars[-1].get("date") or bars[-1].get("d") or "") if bars else "",
        bars_fp=result_cache.bars_fingerprint(bars),
    )


def load_parent_facts(
    symbol: str,
    bars: List[Dict[str, Any]],
    timeframe: str = "1d",
    source: str = "auto",
    years: int = 21,
) -> Optional[Dict[str, Any]]:
    """按结构分键回读已落盘的父级事实（供共振页复用 1d 的 BSP，省一次全量重算）。

    买/卖两条记录内嵌的父级完全相同，命中任一条即可；都没有就返回 None，
    调用方照旧现算——这里绝不为了复用去重算结构分。
    """
    for side in ("buy", "sell"):
        try:
            key = structure_cache_key(symbol, side, timeframe, source, years, bars)
        except ValueError:
            return None
        record = result_cache.load(key)
        parent = (record or {}).get("_parent")
        if isinstance(parent, dict) and parent.get("bsp_points") is not None:
            return parent
    return None


def build_structure_score(
    symbol: str,
    side: str = "buy",
    timeframe: str = "1d",
    source: str = "auto",
    years: int = 21,
    bars: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    used: Optional[str] = None
    if bars is not None:
        prepared = _engine_bars(bars)
        if prepared is not None:
            bars = prepared
            # 来源标记沿用 market_bars 的命名；source="local" 的语义就是本地每日缓存
            # （data/screen_cache，完整统一后与选股同源同文件）。
            # "auto" 不能折成具体本地源：调用方传入的 bars 来源未知，
            # 折平会让「本地缓存」与「auto 实取」共用同一组缓存 key。
            used = "local_screen" if source in (None, "", "local") else str(source)
        else:
            # 字段不同构：宁可回源读盘，也不用猜测出来的价格改变评分口径
            bars = None
    if bars is None:
        bars, used = market_bars(symbol, timeframe, source, years)
    # 窗口分工（施工单 §3 / S7）：
    # - 买卖点、位置、完整性继续用最近 STRUCTURE_MAX_BARS（800 根）控成本；
    # - 背驰与完成度改用全量或 ≥ DIVERGENCE_MAX_BARS（2000 根），800 根会把父级背驰
    #   截断成反向记录（002864 实测 800 根只剩 bearish / not_present）。
    # 缓存键按全量窗口的 asof/bars_fp 取，两个窗口同源，键与实际分析数据一致。
    window_bars = bars
    if STRUCTURE_MAX_BARS and len(bars) > STRUCTURE_MAX_BARS:
        window_bars = bars[-STRUCTURE_MAX_BARS:]
    cache_key = structure_cache_key(symbol, side, timeframe, used, years, bars)
    cached = _store_get(cache_key)
    if cached is None:
        cached = result_cache.load(cache_key)
        if isinstance(cached, dict):
            # 键命中时父级事实没有用武之地（分数、components 都已落盘），
            # 剥掉内嵌父级再进内存，避免它顺着结果流进 task.json / 前端。
            cached.pop("_parent", None)
            _store_put(cache_key, cached)
    if cached is not None:
        return cached
    core = structure_core(window_bars, timeframe)
    # facts 只取 close/as_of/走势状态/末笔方向/末中枢：structure_core 轻量口径，
    # 不再跑 analyze 整套流水线（2026-12-13 性能方案 P1-2）。
    close = core["close"]
    last_dir = core["stroke_direction"]
    center = core["center"]
    # 结构分只吃 chan.py：父级给出终2 与三级 BSP 明细（笔/段在 bsp_points，
    # 走势在 bsp_trend_points），不再消费自研 candidate_signals 与自研背驰点。
    parent = structure_parent.build_parent(symbol, bars)
    seg_centers = parent.get("seg_centers") or []
    seg_center = seg_centers[-1] if seg_centers else None
    term2 = parent.get("term2") or {}
    term2_bar = term2.get("low_bar" if side == "buy" else "high_bar")
    term_price = term2.get("low" if side == "buy" else "high")
    term_date = term2.get("low_date" if side == "buy" else "high_date")
    group = _chan_group(parent, side, term2_bar)

    components = []

    # 1) 区间套（45）：同一终2 上 chan.py 同向买卖点覆盖的级别数
    nest = _nest_component(group, term_date, term_price)
    components.append({
        "key": "nest",
        "label": "区间套",
        "points": nest["points"],
        "max_points": WEIGHTS["nest"],
        "evidence": nest["evidence"],
    })

    # 2) 背驰（35）：chan.py MACD 域背驰确认，按级别与趋势/盘整分档
    div = _divergence_component(group)
    components.append({
        "key": "divergence",
        "label": "背驰",
        "points": div["points"],
        "max_points": WEIGHTS["divergence"],
        "evidence": div["evidence"],
    })

    # 3) 买卖点（20）：chan.py 点类型分档（一类 > 盘整一类 > 二类 > 三类）
    sig = _signal_component(group)
    components.append({
        "key": "signal",
        "label": "买卖点",
        "points": sig["points"],
        "max_points": WEIGHTS["signal"],
        "evidence": sig["evidence"],
    })

    score = sum(item["points"] for item in components)
    # 方案 A（修正）：三组件全 0 = 终2 处 chan.py 没有同向结构点，即「形态未对齐」。
    # 这是结构层的有效否决（数字层与形态层时间误差应在 ±1 根，超出即形态不成立），
    # 分数照常参与加权；applied 只用于前端文案区分「未对齐」与「结构分缺失」。
    applied = score > 0
    result = {
        "symbol": symbol,
        "as_of": core["as_of"],
        "timeframe": timeframe,
        "source": used,
        "side": side,
        "score": score,
        "max_score": sum(WEIGHTS.values()),
        "applied": applied,
        "note": None if applied else "终2 处 chan.py 无同向结构点（形态未对齐）",
        "components": components,
        "facts": {
            "close": close,
            "structure": core["structure"],
            "bars": len(bars),
            "window_bars": len(window_bars),
            # 背驰/完成度实际参与判定的根数（全量，下限 DIVERGENCE_MAX_BARS）
            "divergence_window": len(bars),
            "stroke_direction": last_dir,
            "center": center,
            "seg_center": (
                {
                    "id": seg_center.get("id"),
                    "zd": seg_center["zd"],
                    "zg": seg_center["zg"],
                    "gg": seg_center["gg"],
                    "dd": seg_center["dd"],
                    "confirmed_at": seg_center.get("confirmed_at"),
                    "source": seg_center.get("source"),
                }
                if seg_center
                else None
            ),
            "seg_center_count": len(seg_centers),
            "term2": {
                "price": term_price,
                "date": term_date,
                "window": term2.get("window"),
                "bar": term2_bar,
            },
            # 区间套成组结果：级别数、级别序列、组内每个 chan.py 点的原始事实
            "applied": applied,
            "nest_level_count": nest["level_count"],
            "nest_levels": nest["levels"],
            "chan_group": [
                {
                    "level": p.get("level"),
                    "type": p.get("type"),
                    "bar": p.get("bar"),
                    "date": p.get("date"),
                    "price": p.get("price"),
                    "divergence_rate": p.get("divergence_rate"),
                }
                for p in group
            ],
        },
        "definition_mode": "research_proxy",
        "execution_allowed": False,
    }
    # P2-3：父级事实内嵌进结构分记录一起落盘（`_parent`），不再单独回写父级磁盘缓存。
    # 好处是每日文件数从「结构分 + 父级」两份降到一份；买/卖两条记录各存一份父级，
    # 容量基本持平。内存里只留不带 `_parent` 的结果，对外输出口径不变。
    stored = dict(result)
    stored["_parent"] = parent
    result_cache.save(cache_key, stored)
    _store_put(cache_key, result)
    return result
