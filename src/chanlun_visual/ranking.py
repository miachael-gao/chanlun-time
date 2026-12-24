"""不归一综合排序：数字分 1/3 + 结构分 1/3（基本面未接入，满分 2/3，coverage = 2/3）。

只在选股结果组装时调用一次：结构分按代码去重计算，再回填到每条 hit 与 sequence。
不修改任何筛选、门控、强度与共振字段，只新增展示字段：

    structure_score   1d 结构分 0-100（口径见 structure_score.py）
    structure_parts   分项：nest / divergence / signal（chan.py 三级 BSP 口径）
    combined_score    1/3 × strength_score + 1/3 × structure_score（不归一，满分 66.67）
    numeric_rank      sequence 里原来的数字侧名次
    combined_rank     sequence 里按综合分的新名次（同时写回 seq_no）

缺失不填 0：结构分算不出来时 combined_score 为 None，排序恒排最后。
"""

from __future__ import annotations

import math
import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .structure_score import build_structure_score

_ScoreKey = Tuple[str, str]
# 异步补算的落盘节流：每算完这么多个 (code, side) 就把已算分数交给调用方落盘（可续算）。
PARTIAL_FLUSH_EVERY = 50

# 2026-12-18 用户裁定：综合分不归一。设计初衷数字/结构/基本面各 1/3 合计 1，
# 基本面未接入时不补足，综合分满分 = 2/3（66.67），剩余 1/3 预留基本面。
W_NUMERIC = 1.0 / 3.0
W_STRUCTURE = 1.0 / 3.0
# 综合分满分（数字 1/3 + 结构 1/3，不归一）：星级阈值按 80%/65% 等比映射到该满分。
W_COVERAGE = 2.0 / 3.0
MAX_COMBINED = W_COVERAGE * 100.0
ORDER_BASIS = "综合分↓（数字 1/3 + 结构 1/3，不归一，满分 66.67；剩余 1/3 预留基本面），不代表买卖建议"
SCORING_VERSION = "numeric-structure-v2"
# 星级阈值：唯一真源，后端算好 combined_star 下发，前端只负责repeat。
# 等比映射到满分 66.67：3 星 ≥53.33（66.67×0.8）、2 星 ≥43.33（66.67×0.65）。
STAR_LEVELS = (
    (round(MAX_COMBINED * 0.8, 2), 3),
    (round(MAX_COMBINED * 0.65, 2), 2),
)


def _side(item: Dict[str, Any]) -> str:
    side = item.get("side")
    if side in ("buy", "sell"):
        return side
    return "buy" if item.get("up") is False else "sell"


def _score_key(item: Dict[str, Any]) -> Optional[_ScoreKey]:
    code = str(item.get("code") or "")
    return (code, _side(item)) if code else None


def _star(combined: float) -> int:
    for threshold, level in STAR_LEVELS:
        if combined >= threshold:
            return level
    return 1


def _score_one(
    key: _ScoreKey, bars: Optional[List[Dict[str, Any]]] = None
) -> Tuple[_ScoreKey, Optional[Dict[str, Any]]]:
    code, side = key
    try:
        # 只用本地 1d 快照：选股任务刚更新过行情，结构分不得再走远程回源
        # （既保证与数字线同一份 K 线，也避免批量任务被网络重试拖住）
        if bars is None:
            return key, build_structure_score(code, side=side, source="local")
        # bars 由调用方（选股阶段）传入时跳过读盘；字段不同构则由 structure_score 回退
        return key, build_structure_score(code, side=side, source="local", bars=bars)
    except Exception:  # 单只失败/快照缺失不影响整批，缺失如实留空
        return key, None


# ---------------- 2026-12-02 scoring 进程池 ----------------
# 背景：结构分单键冷算 ≈108ms，909 票 488 键串行 ≈53s。同步（apply_to_result）与
# 异步（screen_tasks._score_result_async → apply_scores）共用 _scores_for 分派：
# 键数 < POOL_MIN_KEYS 或 workers≤1 走串行，否则进程池。
# 开关每次调用时读，便于 Gate 对拍与线上回滚：
#   CHANLUN_SCORING_WORKERS       默认 4；0/1 = 强制串行；可用内存 <3GB 时自动降为 2
#   CHANLUN_SCORING_POOL_MIN_KEYS 默认 64；键数低于此值直接串行（摊不薄 spawn 导入成本）
#   CHANLUN_SCORING_CHUNK         默认 32；单块键数上限
#   CHANLUN_SCORING_POOL_TIMEOUT  默认 300；整池超时秒数，超时终止并串行补齐
_POOL_WORKERS_DEFAULT = 4
_POOL_MIN_KEYS_DEFAULT = 64
_POOL_CHUNK_DEFAULT = 32
_POOL_TIMEOUT_DEFAULT = 300.0


def _env_num(name: str, default: Any, cast: Callable[[Any], Any]) -> Any:
    try:
        return cast(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _pool_workers_detail() -> Tuple[int, str]:
    """返回 (worker 数, 降级原因)；worker 数 0 表示走串行。

    降级原因目前恒为空串：结构分补算是短暂阶段，不做内存降级，固定用
    CHANLUN_SCORING_WORKERS 或默认 worker 数。第二个返回值保留给调用方
    写入 timings，语义为"无降级"。
    """
    workers = _env_num("CHANLUN_SCORING_WORKERS", _POOL_WORKERS_DEFAULT, int)
    if workers <= 1:
        return 0, ""
    return max(0, int(workers)), ""


def _pool_workers() -> int:
    """返回池 worker 数；0 表示走串行。"""
    return _pool_workers_detail()[0]


def _pool_chunk_size(keys: int, workers: int) -> int:
    configured = max(1, _env_num("CHANLUN_SCORING_CHUNK", _POOL_CHUNK_DEFAULT, int))
    per_worker = int(math.ceil(float(keys) / max(1, workers * 4)))
    return max(1, min(configured, per_worker))


def _pool_timeout() -> float:
    return max(1.0, _env_num("CHANLUN_SCORING_POOL_TIMEOUT", _POOL_TIMEOUT_DEFAULT, float))


def _pool_path_dirs() -> Tuple[str, str]:
    """spawn 子进程不继承 uvicorn --app-dir 的 sys.path，建池前用 PYTHONPATH 兜底。"""
    src_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    private_ext = os.path.join(os.path.dirname(src_dir), "private_ext")
    return src_dir, private_ext


def _init_worker() -> None:
    """worker 初始化（无参，符合 Pool initializer 契约）：补 sys.path、关 analyze 缓存。"""
    src_dir, private_ext = _pool_path_dirs()
    for path in (private_ext, src_dir):
        if path and path not in sys.path:
            sys.path.insert(0, path)
    try:
        from . import engine

        engine._ANALYZE_CACHE_MAX = 0
        engine.clear_analyze_cache()
    except Exception:  # noqa: BLE001 - 缓存关不掉不影响正确性
        pass
    try:
        import gc

        gc.set_threshold(50000, 100, 100)
    except Exception:  # noqa: BLE001
        pass


def _score_chunk(payload: List[Tuple[_ScoreKey, Optional[List[Dict[str, Any]]]]]):
    """worker 入口（必须模块级可 pickle）：逐键算结构分，单键失败返回 None。"""
    out: List[Tuple[_ScoreKey, Optional[Dict[str, Any]]]] = []
    for key, bars in payload:
        try:
            _, scored = _score_one(key, bars)
        except Exception:  # noqa: BLE001 - 与串行口径一致，单只失败不拖垮整批
            scored = None
        out.append((key, scored))
    # 每块结束主动回收：worker 内 analyze 缓存已置 0，块边界是唯一可控的回收点。
    try:
        import gc

        gc.collect()
    except Exception:  # noqa: BLE001
        pass
    return out


def _scores_for_pool(
    wanted: List[_ScoreKey],
    bars_by_code: Optional[Dict[str, List[Dict[str, Any]]]],
    on_score_progress: Optional[Callable[[int, int], None]],
    on_result: Optional[Callable[[_ScoreKey, Optional[Dict[str, Any]]], None]],
    cancel_event: Optional[Any],
    done_base: int,
    total: int,
    stats: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[Dict[_ScoreKey, Dict[str, Any]], List[_ScoreKey], int]]:
    """跑进程池；返回 (已算分数, 待串行补算的键, 已完成计数)。

    返回 None 表示池整体不可用（建池失败），调用方全量串行。
    stats 为可选出参，记录 workers/chunk/blocks/failed_blocks/pool_error/
    pool_timeout/pool_degraded 等诊断，供调用方写入 timings。
    取消/超时/失败块占比 >50% 时终止池：已回填的结果保留，未算键交给串行补算。
    """
    import multiprocessing as mp

    if stats is None:
        stats = {}
    workers, degraded = _pool_workers_detail()
    stats["pool_degraded"] = degraded
    stats["workers"] = workers
    stats["keys"] = len(wanted)
    stats["pool_error"] = ""
    stats["pool_timeout"] = 0
    stats["failed_blocks"] = 0
    stats["pool_aborted"] = ""
    stats["used_pool"] = False
    if workers <= 1:
        return None

    result: Dict[_ScoreKey, Dict[str, Any]] = {}
    collected: set = set()
    done = done_base
    pool = None
    started = time.monotonic()
    try:
        # 切块前排序：只为可复现（输出顺序由 payload 决定，不受调度顺序影响）。
        ordered = sorted(wanted)
        chunk = _pool_chunk_size(len(ordered), workers)
        blocks = [ordered[i : i + chunk] for i in range(0, len(ordered), chunk)]
        bars = bars_by_code or {}
        payloads = [[(key, bars.get(key[0])) for key in block] for block in blocks]
        stats["chunk"] = chunk
        stats["blocks"] = len(blocks)

        src_dir, private_ext = _pool_path_dirs()
        old_path = os.environ.get("PYTHONPATH")
        parts = [p for p in (src_dir, private_ext) if p]
        if old_path:
            parts.append(old_path)
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

        timeout = _pool_timeout()
        ctx = mp.get_context("spawn")
        pool = ctx.Pool(
            processes=workers,
            initializer=_init_worker,
            # 2026-12-13 性能方案 P0-2：不再按 chunk 回收 worker。
            # 每次回收都要重付一遍 spawn 导入（父级 chan.py 体系约数秒），
            # 488 键场景多付 3~4 轮。块末 gc.collect() 已在 _score_chunk 里做，
            # worker 内 analyze 缓存在 _init_worker 已置 0，进程不回收也不会持续涨。
            # multiprocessing 只接受 None（0 会抛 ValueError，实测会整池退回串行）。
            maxtasksperchild=None,
        )
        stats["used_pool"] = True
        pending = [
            (block, pool.apply_async(_score_chunk, (payload,)))
            for block, payload in zip(blocks, payloads)
        ]
        while pending:
            if cancel_event is not None and cancel_event.is_set():
                break
            if time.monotonic() - started > timeout:
                stats["pool_timeout"] = 1
                break
            progressed = False
            for item in list(pending):
                block, handle = item
                if not handle.ready():
                    continue
                pending.remove(item)
                progressed = True
                try:
                    pairs = handle.get(timeout=1.0)
                except Exception:  # noqa: BLE001 - 该块失败：其键留给串行补算
                    stats["failed_blocks"] += 1
                    # 失败块占比 >50%：终止池，未算键全量转串行，避免反复起池。
                    if stats["failed_blocks"] * 2 > len(blocks):
                        stats["pool_aborted"] = "failed_blocks_gt50"
                        pending = []
                        break
                    continue
                for key, scored in pairs:
                    collected.add(key)
                    done += 1
                    if scored is not None:
                        result[key] = scored
                    if on_result is not None:
                        try:
                            on_result(key, scored)
                        except Exception:  # 回调节流/落盘失败不影响评分
                            pass
                    if on_score_progress is not None:
                        try:
                            on_score_progress(done, total)
                        except Exception:  # 进度回调是展示层
                            pass
            if not progressed:
                # 0.1s 轮询：cancel_event 置位后最多一块（≤chunk 键）即可退出。
                time.sleep(0.1)
    except Exception as exc:  # noqa: BLE001 - 建池/派发失败
        stats["pool_error"] = "{}: {}".format(type(exc).__name__, exc)
        if not result and not collected:
            return None
    finally:
        if pool is not None:
            try:
                pool.terminate()
            except Exception:  # noqa: BLE001
                pass
            try:
                pool.join()
            except Exception:  # noqa: BLE001
                pass
        stats["elapsed"] = round(time.monotonic() - started, 3)

    if stats.get("pool_timeout"):
        stats["pool_aborted"] = stats.get("pool_aborted") or "timeout"
    if cancel_event is not None and cancel_event.is_set():
        stats["pool_aborted"] = stats.get("pool_aborted") or "cancelled"
        remaining: List[_ScoreKey] = []
    else:
        remaining = [key for key in wanted if key not in collected]
    stats["recovered_keys"] = len(collected)
    stats["remaining_keys"] = len(remaining)
    return result, remaining, done


def _scores_serial(
    keys: List[_ScoreKey],
    bars_by_code: Optional[Dict[str, List[Dict[str, Any]]]],
    on_score_progress: Optional[Callable[[int, int], None]],
    on_result: Optional[Callable[[_ScoreKey, Optional[Dict[str, Any]]], None]],
    cancel_event: Optional[Any],
    result: Dict[_ScoreKey, Dict[str, Any]],
    done: int,
    total: int,
) -> int:
    for key in keys:
        if cancel_event is not None and cancel_event.is_set():
            break
        bars = bars_by_code.get(key[0]) if bars_by_code else None
        _, scored = _score_one(key, bars)
        done += 1
        if scored is not None:
            result[key] = scored
        if on_result is not None:
            try:
                on_result(key, scored)
            except Exception:  # noqa: BLE001 - 落盘回调失败不影响评分
                pass
        if on_score_progress is not None:
            try:
                on_score_progress(done, total)
            except Exception:  # 进度回调是展示层，绝不影响评分
                pass
    return done


def _scores_for_keys(
    wanted: List[_ScoreKey],
    bars_by_code: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    on_score_progress: Optional[Callable[[int, int], None]] = None,
    on_result: Optional[Callable[[_ScoreKey, Optional[Dict[str, Any]]], None]] = None,
    cancel_event: Optional[Any] = None,
    use_pool: bool = False,
    done_base: int = 0,
    total: Optional[int] = None,
    stats: Optional[Dict[str, Any]] = None,
) -> Dict[_ScoreKey, Dict[str, Any]]:
    """按 (code, side) 批量算结构分；use_pool=True 且满足阈值时走进程池。"""
    if not wanted:
        return {}
    total = len(wanted) if total is None else int(total)
    if stats is None:
        stats = {}
    result: Dict[_ScoreKey, Dict[str, Any]] = {}
    workers = _pool_workers() if use_pool else 0
    stats.setdefault("keys", len(wanted))
    stats.setdefault("used_pool", False)
    stats.setdefault("pool_degraded", "")
    stats.setdefault("pool_error", "")
    stats.setdefault("pool_timeout", 0)
    stats.setdefault("workers", workers)
    cancelled = cancel_event is not None and cancel_event.is_set()
    if workers > 1 and len(wanted) >= _env_num("CHANLUN_SCORING_POOL_MIN_KEYS", _POOL_MIN_KEYS_DEFAULT, int) and not cancelled:
        pooled = _scores_for_pool(
            wanted,
            bars_by_code,
            on_score_progress,
            on_result,
            cancel_event,
            done_base,
            total,
            stats=stats,
        )
        if pooled is not None:
            result, remaining, done = pooled
            # 取消：未算的键保持 None（与协作式取消口径一致），不再串行补算
            if remaining and not (cancel_event is not None and cancel_event.is_set()):
                _scores_serial(
                    remaining,
                    bars_by_code,
                    on_score_progress,
                    on_result,
                    cancel_event,
                    result,
                    done,
                    total,
                )
            return result
    # 池未启用/建不起来：整体串行（与旧实现逐键一致）
    _scores_serial(
        wanted,
        bars_by_code,
        on_score_progress,
        on_result,
        cancel_event,
        result,
        done_base,
        total,
    )
    return result


def _scores_for(
    items: List[Dict[str, Any]],
    bars_by_code: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    on_score_progress: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[Any] = None,
    stats: Optional[Dict[str, Any]] = None,
) -> Dict[_ScoreKey, Dict[str, Any]]:
    # 同一票可能同时有涨链与跌链，结构分必须按 (code, side) 分开算：
    # 背驰/末笔/位置三个维度本身就是有方向的，共用一份会让反方向那条链失真。
    # 分派：worker≤1 或键数 < POOL_MIN_KEYS → 串行；否则进程池（同步/异步同一入口）。
    wanted = _requested_keys(items)
    if not wanted:
        return {}
    return _scores_for_keys(
        wanted,
        bars_by_code=bars_by_code,
        on_score_progress=on_score_progress,
        cancel_event=cancel_event,
        use_pool=True,
        stats=stats,
    )


def _enrich(item: Dict[str, Any], scores: Dict[_ScoreKey, Dict[str, Any]]) -> None:
    key = _score_key(item)
    scored = scores.get(key) if key is not None else None
    if scored is None:
        item["structure_score"] = None
        item["structure_parts"] = None
        item["structure_state"] = "missing"
        item["combined_score"] = None
        item["combined_star"] = None
        return
    numeric = float(item.get("strength_score") or 0)
    components = scored.get("components") or []
    parts = {part["key"]: part["points"] for part in components}
    applied = scored.get("applied")
    if applied is None:  # 旧缓存没有 applied 字段时按组件和退化判断
        applied = any(int(part or 0) > 0 for part in parts.values())
    item["structure_score"] = scored["score"]
    item["structure_parts"] = parts
    # applied=False 只用于前端文案（形态未对齐），不改变加权：
    # 结构分 0 是结构层对「数字层终2 处形态不成立」的否决，照常按 1/3 参与综合分。
    item["structure_state"] = "scored" if applied else "misaligned"
    combined = round(W_NUMERIC * numeric + W_STRUCTURE * scored["score"], 2)
    item["combined_score"] = combined
    item["combined_star"] = _star(combined)


def combined_sort_key(item: Dict[str, Any]) -> Tuple[int, float, float, str]:
    # 结构分 0 照常参与加权（形态未对齐是有效否决），排序直接看综合分；
    # 只有结构分完全缺失（missing）的票 combined 为 None，排在有分票之后。
    combined = item.get("combined_score")
    has = 0 if combined is None else 1
    return (
        -has,
        -float(combined or 0),
        -float(item.get("strength_score") or 0),
        str(item.get("code") or ""),
    )


def apply_to_result(
    payload: Dict[str, Any],
    bars_by_code: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    on_score_progress: Optional[Callable[[int, int], None]] = None,
    stats: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """就地回填综合分并重排 sequence；返回同一个 payload。

    bars_by_code / on_score_progress 均可选：不传时行为与旧版完全一致
    （结构分链自行读本地快照，无进度回调）。
    stats 可选出参：记录本次 scoring 是否走进程池及池诊断（供 timings 回填）。
    """
    hits = payload.get("hits") or []
    sequence = payload.get("sequence") or []
    if bars_by_code is None and on_score_progress is None and stats is None:
        # 保持旧版单参调用：兼容既有 monkeypatch（test_ranking_pool）与外部调用。
        scores = _scores_for(list(hits) + list(sequence))
    else:
        scores = _scores_for(
            list(hits) + list(sequence),
            bars_by_code=bars_by_code,
            on_score_progress=on_score_progress,
            stats=stats,
        )

    for item in hits:
        _enrich(item, scores)
    for item in sequence:
        item["numeric_rank"] = item.get("seq_no")
        _enrich(item, scores)
    sequence.sort(key=combined_sort_key)
    for index, item in enumerate(sequence, 1):
        item["combined_rank"] = index
        item["seq_no"] = index
        item["order_basis"] = ORDER_BASIS

    payload["scoring"] = {
        "version": SCORING_VERSION,
        "formula": "综合分 = 1/3 × 数字分(strength_score) + 1/3 × 结构分(1d)，不归一满分 66.67（剩余 1/3 预留基本面）；结构分 0 = 终2 处形态未对齐，照常加权",
        "weights": {"numeric": round(W_NUMERIC, 3), "structure": round(W_STRUCTURE, 3)},
        "coverage": round(W_COVERAGE, 3),
        "missing": "基本面未接入；结构分仅覆盖 1d；缺失不填 0（缺失≠0 分）；结构分 0 = 终2 处无同向结构点（形态未对齐）",
        # 结构分完全不可用（本地快照缺失/CHANLUN_LOCAL_BARS=0）→ 前端降级提示并按数字分排序
        "available": bool(scores),
        "scored": len(scores),
        "requested": len(
            {key for key in (_score_key(i) for i in list(hits) + list(sequence)) if key is not None}
        ),
        "structure_definition": "research_proxy",
        "execution_allowed": False,
    }
    return payload


# ---------------- 2026-11-21 结构分异步化：apply_fast / apply_scores / 降级 ----------------
# 背景：apply_to_result 里 443 个 (code, side) × engine.analyze ≈ 31.9s，全压在扫描尾部同步执行。
# 拆成两段后：
#   apply_fast   —— 只填占位 None + 写 scoring 契约（< 1s），payload 顺序 = rank_items 的结果；
#   apply_scores —— 后台线程逐条回填结构分，按 combined_sort_key 重排（终态与原 apply_to_result 一致）。
# 公式、权重、星级、排序键一律复用本文件既有常量与 _enrich，不复制第二份口径。


def reorder_enabled() -> bool:
    """CHANLUN_SCORING_REORDER：1（默认）=补算完成后重排；0=只在原顺序上回填分数。"""
    return os.environ.get("CHANLUN_SCORING_REORDER", "1").strip() != "0"


def _requested_keys(items: List[Dict[str, Any]]) -> List[_ScoreKey]:
    """按出现顺序去重 (code, side)；与 apply_to_result 的 requested 口径相同。"""
    wanted: List[_ScoreKey] = []
    seen = set()
    for item in items:
        key = _score_key(item)
        if key is not None and key not in seen:
            seen.add(key)
            wanted.append(key)
    return wanted


def _key_str(key: _ScoreKey) -> str:
    """scoring_partial 的持久化键：'code|side'（JSON 不能拿元组当 key）。"""
    return "{}|{}".format(key[0], key[1])


def _key_from_str(text: str) -> Optional[_ScoreKey]:
    code, sep, side = str(text).rpartition("|")
    if not sep or not code or side not in ("buy", "sell"):
        return None
    return (code, side)


def _scoring_meta(
    requested: int,
    scored: int,
    available: bool,
    reorder: bool,
    pending: bool,
    partial_done: int,
) -> Dict[str, Any]:
    """scoring 契约：既有的 9 个字段逐字不变，只追加 pending / partial_done / reorder。"""
    return {
        "version": SCORING_VERSION,
        "formula": "综合分 = 1/3 × 数字分(strength_score) + 1/3 × 结构分(1d)，不归一满分 66.67（剩余 1/3 预留基本面）；结构分 0 = 终2 处形态未对齐，照常加权",
        "weights": {"numeric": round(W_NUMERIC, 3), "structure": round(W_STRUCTURE, 3)},
        "coverage": round(W_COVERAGE, 3),
        "missing": "基本面未接入；结构分仅覆盖 1d；缺失不填 0（缺失≠0 分）；结构分 0 = 终2 处无同向结构点（形态未对齐）",
        "available": bool(available),
        "scored": int(scored),
        "requested": int(requested),
        "structure_definition": "research_proxy",
        "execution_allowed": False,
        # 新增（只增不改名）：补算中 pending=True；partial_done = 已算出的结构分条数
        "pending": bool(pending),
        "partial_done": int(partial_done),
        "reorder": bool(reorder),
    }


def _blank_scores(item: Dict[str, Any]) -> None:
    """与 _enrich 的「结构分缺失」分支同口径：只写展示字段，不动数字分。"""
    item["structure_score"] = None
    item["structure_parts"] = None
    item["structure_state"] = "missing"
    item["combined_score"] = None
    item["combined_star"] = None


def apply_fast(payload: Dict[str, Any]) -> Dict[str, Any]:
    """快速段：结构分占位 None，保留 strength_score，不重排（顺序 = rank_items 的结果）。

    供扫描任务「先落结果、后补算」使用；终态由 apply_scores 覆盖。
    """
    hits = payload.get("hits") or []
    sequence = payload.get("sequence") or []
    for item in hits:
        _blank_scores(item)
    for item in sequence:
        # 原数字侧名次在这里固化（之后 seq_no 会被重排覆盖）
        if "numeric_rank" not in item:
            item["numeric_rank"] = item.get("seq_no")
        _blank_scores(item)
    payload["scoring"] = _scoring_meta(
        requested=len(_requested_keys(list(hits) + list(sequence))),
        scored=0,
        available=False,
        reorder=reorder_enabled(),
        pending=True,
        partial_done=0,
    )
    return payload


def apply_scores(
    payload: Dict[str, Any],
    bars_by_code: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    on_score_progress: Optional[Callable[[int, int], None]] = None,
    partial: Optional[Dict[str, Dict[str, Any]]] = None,
    on_partial: Optional[Callable[[Dict[str, Dict[str, Any]]], None]] = None,
    reorder: Optional[bool] = None,
    flush_every: int = PARTIAL_FLUSH_EVERY,
    cancel_event: Optional[Any] = None,
    use_pool: bool = False,
    stats: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """补算段：逐条回填结构分，按 combined_sort_key 重排（终态与 apply_to_result 一致）。

    partial     已算分数（"code|side" -> score dict），续算时跳过这些键；不会就地修改入参。
    on_partial  每算完 flush_every 条（以及结束时）回调一次，入参是「当前全部已算分数」，
                调用方负责落盘（task.result["scoring_partial"]）以便进程重启后继续。
    reorder     None 时读 CHANLUN_SCORING_REORDER；False 时只回填分数、保持原顺序。
    stats       可选出参：记录池诊断（workers/chunk/blocks/pool_error/pool_timeout/
                pool_degraded），供 screen_tasks 写入 timings。
    """
    hits = payload.get("hits") or []
    sequence = payload.get("sequence") or []
    wanted = _requested_keys(list(hits) + list(sequence))
    total = len(wanted)
    if reorder is None:
        reorder = reorder_enabled()

    store: Dict[str, Dict[str, Any]] = {}
    for text, scored in (partial or {}).items():
        key = _key_from_str(text)
        if key is not None and isinstance(scored, dict):
            store[_key_str(key)] = scored

    pending_flush = 0
    pending_keys = [key for key in wanted if _key_str(key) not in store]
    done_base = total - len(pending_keys)

    def _record(key: _ScoreKey, scored: Optional[Dict[str, Any]]) -> None:
        nonlocal pending_flush
        if scored is not None:
            store[_key_str(key)] = scored
        pending_flush += 1
        if on_partial is not None and flush_every > 0 and pending_flush >= flush_every:
            pending_flush = 0
            _notify_partial(on_partial, store)

    # 同步/异步共用分派：worker≤1 或键数 < MIN_KEYS 时自动串行；否则走池。
    _scores_for_keys(
        pending_keys,
        bars_by_code=bars_by_code,
        on_score_progress=on_score_progress,
        on_result=_record,
        cancel_event=cancel_event,
        use_pool=use_pool,
        done_base=done_base,
        total=total,
        stats=stats,
    )
    if on_partial is not None:
        _notify_partial(on_partial, store)

    scores: Dict[_ScoreKey, Dict[str, Any]] = {}
    for key in wanted:
        scored = store.get(_key_str(key))
        if isinstance(scored, dict):
            scores[key] = scored

    for item in hits:
        _enrich(item, scores)
    for item in sequence:
        if "numeric_rank" not in item:
            item["numeric_rank"] = item.get("seq_no")
        _enrich(item, scores)
    _apply_sequence_order(sequence, reorder)
    payload["scoring"] = _scoring_meta(
        requested=total,
        scored=len(scores),
        available=bool(scores),
        reorder=reorder,
        pending=False,
        partial_done=len(scores),
    )
    return payload


def _notify_partial(
    callback: Callable[[Dict[str, Dict[str, Any]]], None],
    store: Dict[str, Dict[str, Any]],
) -> None:
    try:
        callback(store)
    except Exception:  # 落盘失败不能中断评分；下一次 flush 会带着全部已算分数重试
        pass


def _apply_sequence_order(sequence: List[Dict[str, Any]], reorder: bool) -> None:
    """reorder=True：按综合分重排并重写 seq_no（与 apply_to_result 完全一致）。
    reorder=False：保持原顺序（rank_items 的结果），只回填 combined_rank 供前端展示。
    """
    if reorder:
        sequence.sort(key=combined_sort_key)
    for index, item in enumerate(sequence, 1):
        item["combined_rank"] = index
        if reorder:
            item["seq_no"] = index
        item["order_basis"] = ORDER_BASIS


def mark_scoring_failed(
    payload: Dict[str, Any], error: str, partial_done: int = 0
) -> Dict[str, Any]:
    """补算线程异常时的降级：结构分置不可用 + 按数字分（strength_score）重排。

    此时 items 的 combined_score 全为 None，combined_sort_key 退化为 -strength_score，
    即「退回旧排序键」。任务仍由调用方落成 done，只在 scoring.error 里记录原因。
    """
    sequence = payload.get("sequence") or []
    sequence.sort(key=combined_sort_key)
    for index, item in enumerate(sequence, 1):
        item["combined_rank"] = index
        item["seq_no"] = index
        item["order_basis"] = ORDER_BASIS
    requested = len(_requested_keys(list(payload.get("hits") or []) + list(sequence)))
    payload["scoring"] = _scoring_meta(
        requested=requested,
        scored=0,
        available=False,
        reorder=False,
        pending=False,
        partial_done=int(partial_done),
    )
    payload["scoring"]["error"] = str(error)
    return payload
