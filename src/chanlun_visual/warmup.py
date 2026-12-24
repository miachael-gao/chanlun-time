# -*- coding: utf-8 -*-
"""收盘后结构分预热（性能方案 P2-1）。

盘中要补算的键 = 扫描命中的 `(code, side)`；这些键每天收盘后都会因为 bars_fp 变化
而重算一次。最优解是把冷算挪出盘中：收盘后按板块遍历全市场，把结构分与父级事实
先算好落盘，盘中选股只读缓存。

约定（全部走环境变量，改配置不用改代码）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `CHANLUN_WARMUP` | `1` | `0` 关闭预热（调度线程仍在，但不动作） |
| `CHANLUN_WARMUP_AT` | `17:00` | 触发时刻（本地时区） |
| `CHANLUN_WARMUP_BOARDS` | `sh_a,sz_a,cyb,kcb` | 预热板块，逗号分隔 |
| `CHANLUN_WARMUP_LIMIT` | `0` | 单轮最多票数（0=不限，调试用） |
| `CHANLUN_STORE_TOP_N` | `120` | 预热后再对结构分最高的 N 只票落全层结构快照（0=关闭） |
| `CHANLUN_STORE_MIN_SCORE` | `60` | 落快照的最低结构分门槛；与 TOP_N 取交集 |

行为要点：

- 只跑结构分链路（`ranking._scores_for_keys`）：结构分缓存与父级磁盘缓存一起写，
  不跑数字层选股、不改任何筛选与打分红线。
- 数据没更新就不预热：抽样若干票，末根日线不是今日（交易日）即判 `stale_data`，
  本轮跳过并等下一轮重试——绝不拿旧 K 线预热出「当天无效」的键。
- 同一交易日只成功跑一次（`data/warmup_state.json`）；`stale_data`/`screen_running`
  这类跳过不算成功，会继续重试。
- 失败键在当轮末尾重试一次；仍失败的如实计入 `missing`，留给盘中自然补算。
- 取消：`cancel()` 置位后进程池按块退出，已算分数照常落盘（可续算）。
- 结构层落库（P2）：打分结束后，对 `score >= CHANLUN_STORE_MIN_SCORE` 的前
  `CHANLUN_STORE_TOP_N` 只票跑一次 `analyze`，把 kline/fractal/bi/seg/center/bsp
  六层快照写入 `structure_layer`（版本化）。子进程只算不写，主进程统一落库，
  避免多进程抢 sqlite 写锁。当日已存在同 asof 快照的票直接跳过（幂等）。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import date, datetime, time as dtime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import ranking
from .private_loader import load

_LOG = logging.getLogger("chanlun.warmup")

# 仓库根目录：src/chanlun_visual/warmup.py → parents[2]
STATE_PATH = Path(__file__).resolve().parents[2] / "data" / "warmup_state.json"
DEFAULT_BOARDS = ("sh_a", "sz_a", "cyb", "kcb")
# 抽样判新鲜度：沪深创科各一只，覆盖不同本地快照来源
_SAMPLE_CODES = ("600000", "000001", "300750", "688001")
_RETRY_SLEEP_MINUTES = 15

_RUN_LOCK = threading.Lock()
_CANCEL = threading.Event()
_STATE_LOCK = threading.Lock()


# ---------------- 配置 ----------------

def enabled() -> bool:
    return os.environ.get("CHANLUN_WARMUP", "1").strip() != "0"


def _at_time() -> dtime:
    raw = os.environ.get("CHANLUN_WARMUP_AT", "17:00").strip()
    try:
        hour, _, minute = raw.partition(":")
        return dtime(int(hour), int(minute or 0))
    except (TypeError, ValueError):
        return dtime(17, 0)


def _boards() -> Tuple[str, ...]:
    raw = os.environ.get("CHANLUN_WARMUP_BOARDS", "").strip()
    if raw:
        return tuple(item.strip() for item in raw.split(",") if item.strip())
    return DEFAULT_BOARDS


def _limit() -> int:
    try:
        return max(0, int(os.environ.get("CHANLUN_WARMUP_LIMIT", "0")))
    except (TypeError, ValueError):
        return 0


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# ---------------- 状态文件 ----------------

def load_state() -> Dict[str, Any]:
    try:
        payload = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 状态缺失/损坏都当没跑过
        return {}
    return payload if isinstance(payload, dict) else {}


def _save_state(state: Dict[str, Any]) -> None:
    with _STATE_LOCK:
        try:
            STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = STATE_PATH.with_name(STATE_PATH.name + ".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(STATE_PATH)
        except Exception:  # noqa: BLE001 - 状态写失败不影响预热
            pass


def is_running() -> bool:
    return _RUN_LOCK.locked()


def cancel() -> None:
    """请求取消当前预热（进程池按块退出，已算分数保留）。"""
    _CANCEL.set()


# ---------------- 取数与新鲜度 ----------------

def _is_trade_day(day: date) -> bool:
    """交易日判定：private_ext 无 trade_cal 时按 weekday 保守处理。"""
    return day.weekday() < 5


def _local_last_day() -> str:
    """抽样本地日线快照的末根日期（取多数票的日期）。"""
    from .providers import market_bars

    counter: Dict[str, int] = {}
    for code in _SAMPLE_CODES:
        try:
            bars, _used = market_bars(code, "1d", "local", 21)
        except Exception:  # noqa: BLE001 - 单只取不到就换下一只
            continue
        if bars:
            day = str(bars[-1].get("date") or "")[:10]
            if day:
                counter[day] = counter.get(day, 0) + 1
    if not counter:
        return ""
    return max(counter.items(), key=lambda item: item[1])[0]


def _collect_codes(boards: Sequence[str], asof: Optional[str]) -> Tuple[List[str], List[str]]:
    """板块成分并集（去重保序）；返回 (codes, 取数失败的板块)。"""
    scope = load("market_scope")
    if scope is None:
        return [], list(boards)
    seen: set = set()
    codes: List[str] = []
    failed: List[str] = []
    for board in boards:
        try:
            info = scope.list_codes(board, day=asof) or {}
        except Exception as exc:  # noqa: BLE001 - 单个板块失败不拖垮整轮
            _LOG.warning("[warmup] 板块 %s 成分获取失败: %s", board, exc)
            failed.append(board)
            continue
        for raw in info.get("codes") or []:
            code = str(raw or "").strip()
            if code and code not in seen:
                seen.add(code)
                codes.append(code)
    return codes, failed


# ---------------- 主流程 ----------------

def run(
    boards: Optional[Sequence[str]] = None,
    sides: Sequence[str] = ("buy", "sell"),
    limit: int = 0,
    force: bool = False,
    asof: Optional[str] = None,
    busy_check: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """跑一轮预热；已在跑时直接返回当前状态（不排队）。

    force=True 时跳过「交易日 / 数据已更新 / 当日已成功」三道闸（手动触发用）。
    强制轮收尾记为 forced 而不是 done，不占用当天的「已预热」名额——
    它可能跑在数据更新之前，算出的键当天就会失效，不能让收盘后的正式预热带被跳过。
    busy_check 返回 True（例如正在扫描）则本轮跳过，等下一轮。
    """
    if not _RUN_LOCK.acquire(blocking=False):
        return dict(load_state(), reason="already_running")
    _CANCEL.clear()
    today = date.today().isoformat()
    state: Dict[str, Any] = {
        "date": today,
        "status": "running",
        "phase": "checking",
        "reason": "",
        "error": "",
        "boards": list(boards or _boards()),
        "asof": asof or today,
        "last_bar_day": None,
        "keys": 0,
        "scored": 0,
        "missing": 0,
        "elapsed_sec": 0.0,
        "started_at": _now(),
        "finished_at": None,
        "stats": {},
    }
    started = time.monotonic()

    def _finish(status: str, reason: str = "") -> Dict[str, Any]:
        state["status"] = status
        state["reason"] = reason
        state["phase"] = "finished"
        state["elapsed_sec"] = round(time.monotonic() - started, 1)
        state["finished_at"] = _now()
        _save_state(state)
        if status in ("done", "forced"):
            _LOG.info(
                "[warmup] 完成 keys=%s scored=%s missing=%s 用时 %.1fs 板块=%s",
                state["keys"], state["scored"], state["missing"],
                state["elapsed_sec"], ",".join(state["boards"]),
            )
        else:
            _LOG.info("[warmup] %s: %s", status, reason or "-")
        return state

    try:
        previous = load_state()
        if not force and previous.get("date") == today and previous.get("status") == "done":
            # 当日已成功：不改写状态文件，避免把「done」记录冲成「skipped」
            return dict(previous, reason="already_done_today", running=False)
        if not force and not _is_trade_day(date.today()):
            return _finish("skipped", "non_trade_day")
        if busy_check is not None:
            try:
                if busy_check():
                    return _finish("skipped", "screen_running")
            except Exception:  # noqa: BLE001 - 忙碌探测失败按空闲处理
                pass
        # 数据新鲜度：本地快照末根必须是今日（否则预热出来的键当天就无效）。
        # last_day 为空串表示抽样票全部取不到日线，同样按「数据未就绪」处理——
        # 否则会白跑一轮全市场并把当天记成 done，挡掉快照恢复后的正式预热。
        last_day = _local_last_day()
        state["last_bar_day"] = last_day
        if not force and (not last_day or last_day < (asof or today)):
            return _finish("skipped", "stale_data")
        state["phase"] = "collecting"
        _save_state(state)
        codes, failed_boards = _collect_codes(state["boards"], asof)
        if not codes:
            return _finish("skipped", "no_codes")
        cap = limit or _limit()
        if cap:
            codes = codes[:cap]
        keys: List[Tuple[str, str]] = [
            (code, side) for code in codes for side in sides
        ]
        state["keys"] = len(keys)
        state["codes"] = len(codes)
        state["boards_failed"] = failed_boards
        state["phase"] = "scoring"
        _save_state(state)
        _LOG.info(
            "[warmup] 开始：板块=%s 票=%s 键=%s", ",".join(state["boards"]), len(codes), len(keys)
        )
        scored, missing, scores = _score_keys(keys, state, started, label="main")
        # 失败键重试一次（多为本地快照瞬时缺失）
        if missing and not _CANCEL.is_set():
            state["phase"] = "retry"
            _save_state(state)
            more, still, more_scores = _score_keys(missing, state, started, label="retry")
            scored += more
            missing = still
            scores.update(more_scores)
        state["scored"] = scored
        state["missing"] = missing if isinstance(missing, int) else len(missing)
        state["missing_sample"] = [
            "{}|{}".format(code, side) for code, side in (missing if isinstance(missing, list) else [])
        ][:20]
        if _CANCEL.is_set():
            return _finish("cancelled", "cancelled")
        # P2：对结构分靠前的少数票落全层快照（幂等；失败不影响预热结论）
        state["phase"] = "store"
        _save_state(state)
        _persist_top_layers(scores, state)
        # 每轮预热后清一轮过期缓存（保留策略见 cleanup.py，失败不影响预热）
        try:
            from . import cleanup as _cleanup

            _cleanup.run_async()
        except Exception:  # noqa: BLE001
            pass
        # 强制轮不写 done：它可能是在数据未更新时手动跑的，算出的键当天就会失效。
        # 写成 forced 后，调度与幂等判断（只认 done）仍会在收盘后跑一轮正式预热。
        return _finish("done" if not force else "forced", "forced" if force else "")
    except Exception as exc:  # noqa: BLE001 - 预热失败不影响服务，只记录
        state["error"] = "{}: {}".format(type(exc).__name__, exc)
        _LOG.exception("[warmup] 异常")
        return _finish("failed", state["error"])
    finally:
        _RUN_LOCK.release()


def _capture_one(code: str) -> Tuple[str, Optional[str], Optional[Dict[str, Any]]]:
    """子进程：跑一次 analyze 并返回各层 payload（不写库，写库交给主进程）。

    子进程内把 CHANLUN_STORE 置 0，避免多个 worker 同时抢 sqlite 写锁；
    返回 (code, asof, layers)，任一步失败返回 (code, None, None)。
    """
    os.environ["CHANLUN_STORE"] = "0"
    try:
        from .engine import analyze
        from .providers import market_bars
        from private_ext.store import capture_layers

        bars, _used = market_bars(code, "1d", "local", 21)
        if not bars:
            return code, None, None
        res = analyze(bars, symbol=code, timeframe="1d", source="warmup_capture")
        return code, str(res["meta"]["as_of"]), capture_layers(res)
    except Exception:  # noqa: BLE001 - 单票失败不影响预热主流程
        return code, None, None


def _persist_top_layers(scores: Dict[Any, Dict[str, Any]], state: Dict[str, Any]) -> None:
    """把结构分靠前票的全层快照写入 structure_layer（P2：选择性全层落库）。

    截断重算实测不可行（bi/seg 前缀一致率不足，见 P2 验收单），改为对高分的少数票
    做一次完整 analyze 落库：既为口径 diff / 回测提供数据面，又不拖慢全市场打分。
    幂等：当日同 asof 已有 bsp 快照的票跳过。
    """
    top_n = _env_int("CHANLUN_STORE_TOP_N", 120)
    min_score = _env_int("CHANLUN_STORE_MIN_SCORE", 60)
    if top_n <= 0 or not scores:
        return
    best: Dict[str, int] = {}
    for key, res in scores.items():
        if not isinstance(res, dict):
            continue
        try:
            code = key[0]
        except (TypeError, IndexError):
            continue
        score = res.get("score")
        if score is None:
            continue
        try:
            best[code] = max(best.get(code, -1), int(score))
        except (TypeError, ValueError):
            continue
    picks = [code for code, score in best.items() if score >= min_score]
    picks.sort(key=lambda code: best[code], reverse=True)
    picks = picks[:top_n]
    if not picks:
        return
    try:
        from private_ext.store import connect, init_schema, register_engine, save_structure
    except Exception as exc:  # noqa: BLE001 - 存储不可用不影响预热
        _LOG.warning("[warmup] 结构层落库跳过（store 不可用）：%s", exc)
        return
    conn = None
    try:
        conn = connect()
        init_schema(conn)
        # 当日快照日期以「本地日线末根」为准（预热可能跑在次日凌晨，asof 仍是上一交易日）
        asof_day = str(state.get("last_bar_day") or date.today().isoformat())[:10]
        done_codes = {
            row[0] for row in conn.execute(
                "SELECT code FROM structure_layer WHERE asof=? AND layer='bsp'", (asof_day,)
            ).fetchall()
        }
        todo = [code for code in picks if code not in done_codes]
        info: Dict[str, Any] = {"candidates": len(picks), "todo": len(todo),
                                "stored": 0, "failed": 0}
        if todo:
            workers = max(1, min(2, ranking._pool_workers() or 1))
            if workers > 1 and len(todo) > 1:
                from concurrent.futures import ProcessPoolExecutor
                with ProcessPoolExecutor(max_workers=workers) as executor:
                    results = list(executor.map(_capture_one, todo))
            else:
                results = [_capture_one(code) for code in todo]
            ver = register_engine(conn, note="warmup_top")
            for code, asof, layers in results:
                if not layers:
                    info["failed"] += 1
                    continue
                try:
                    save_structure(conn, code=code, freq="1d", asof=asof or asof_day,
                                   engine_ver=ver, layers=layers)
                    info["stored"] += 1
                except Exception:  # noqa: BLE001 - 单票写库失败不中断
                    info["failed"] += 1
        state["store"] = info
        _save_state(state)
        _LOG.info("[warmup] 结构层落库 %s", info)
    except Exception as exc:  # noqa: BLE001 - 落库失败不影响预热结果
        _LOG.warning("[warmup] 结构层落库异常：%s", exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def _score_keys(
    keys: List[Tuple[str, str]],
    state: Dict[str, Any],
    started: float,
    label: str = "main",
) -> Tuple[int, List[Tuple[str, str]], Dict[Any, Dict[str, Any]]]:
    """跑一批键（走 ranking 的进程池），返回 (已算条数, 未算键, 分数结果)。

    label="main" 写主进度（done/total/scored/stats），"retry" 只写 retry 子项，
    避免重试小批次把主进度和池统计覆盖成「62 键、未用池」。
    """
    stats: Dict[str, Any] = {}
    last_flush = [0.0]
    is_main = label == "main"

    def on_progress(done: int, total: int) -> None:
        if is_main:
            state["done"] = done
            state["total"] = total
            state["scored"] = done  # 进度口径：已处理键数（收尾时用实算条数覆盖）
        now = time.monotonic()
        if now - last_flush[0] >= 5.0:
            last_flush[0] = now
            state["elapsed_sec"] = round(now - started, 1)
            _save_state(state)

    result = ranking._scores_for_keys(
        list(keys),
        use_pool=True,
        on_score_progress=on_progress,
        cancel_event=_CANCEL,
        stats=stats,
    )
    computed = len(result)
    missing = [key for key in keys if key not in result]
    if is_main:
        state["stats"] = stats
        state["scored"] = computed
        state["missing"] = len(missing)
        _save_state(state)
    else:
        state["retry"] = {
            "keys": len(keys),
            "scored": computed,
            "missing": len(missing),
            "used_pool": bool(stats.get("used_pool")),
            "pool_error": stats.get("pool_error") or "",
        }
        _save_state(state)
    return computed, missing, result


def loop(busy_check: Optional[Callable[[], bool]] = None) -> None:
    """后台调度线程：每天 `CHANLUN_WARMUP_AT` 之后跑一次；未满足条件则 15 分钟后重试。"""
    _LOG.info(
        "[warmup] 调度启动 at=%s boards=%s enabled=%s",
        _at_time().strftime("%H:%M"), ",".join(_boards()), enabled(),
    )
    while True:
        try:
            if enabled() and datetime.now().time() >= _at_time():
                if not _is_trade_day(date.today()):
                    # 非交易日不预热（周末/节假日数据不会更新），一小时后再看
                    time.sleep(3600)
                    continue
                state = load_state()
                done_today = (
                    state.get("date") == date.today().isoformat()
                    and state.get("status") == "done"
                )
                if not done_today and not is_running():
                    run(busy_check=busy_check)
                    time.sleep(_RETRY_SLEEP_MINUTES * 60)
                    continue
        except Exception:  # noqa: BLE001 - 调度线程不能挂
            _LOG.exception("[warmup] 调度异常")
        time.sleep(60)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def status() -> Dict[str, Any]:
    """状态查询：文件里的最近一轮 + 是否正在跑。"""
    state = load_state()
    state["running"] = is_running()
    state["enabled"] = enabled()
    state["at"] = _at_time().strftime("%H:%M")
    state["boards_config"] = list(_boards())
    return state
