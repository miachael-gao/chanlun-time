"""板块分类（T12，并行）。

纯前缀分类函数（可无网络单测）；数据源 baostock query_all_stock，零新增依赖。
裁定：去掉北交所（流动性差）。全市场 = 沪深 A 股，含创业板、科创板，不含 B 股。

方案 A（施工单 20261217）：板块成分与原始清单落 market.db（universe_raw / board_member），
读取优先走 DB；过期数据立即返回并后台刷新，不再同步等待 baostock。旧 JSON 快照保留只读兜底。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import threading
import time
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DATA_DIR = Path(os.environ.get("CHANLUN_DATA_DIR", Path(__file__).resolve().parents[1] / "data"))
# 清单快照过期阈值（交易日）：超过即不再复用，强制重拉。
# 背景：orig_smb 快照停在 2026-11-11，而原逻辑只要求「候选 10 日内命中」，
# 于是清单 10 天不刷新，期间新上市票从未进入扫描池。
UNIVERSE_MAX_STALE_TD = int(os.environ.get("CHANLUN_UNIVERSE_MAX_STALE_TD", "3"))
UNIVERSE_DIR = DATA_DIR / "universe"
# 退市登记表 {code: outDate}：query_stock_basic 的 outDate/status 落盘，
# 缓存快照命中时也能据此剔除（sz.000982 已于 2024-08-12 退市，仍被并集灌回池子）
DELISTED_PATH = DATA_DIR / "meta" / "delisted.json"
REFRESH_COOLDOWN_SEC = float(os.environ.get("CHANLUN_UNIVERSE_REFRESH_COOLDOWN", "300"))
UNIVERSE_DB_KEEP = int(os.environ.get("CHANLUN_UNIVERSE_DB_KEEP", "30"))

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY = False
_REFRESH_LOCK = threading.Lock()
_REFRESH_INFLIGHT: set = set()
_REFRESH_LAST_FAIL: Dict[str, float] = {}


def _load_delisted() -> Dict[str, str]:
    try:
        payload = json.loads(DELISTED_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {str(k): str(v) for k, v in payload.items() if v}


def _drop_delisted(codes: List[str], asof: str, delisted: Dict[str, str]) -> List[str]:
    """剔掉 asof 当日及之前已退市的代码；长期停牌但未退市（outDate 为空）的保留。"""
    return [c for c in codes if not (delisted.get(c) and delisted[c][:10] <= asof)]


def _save_delisted(delisted: Dict[str, str]) -> None:
    try:
        DELISTED_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = DELISTED_PATH.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(delisted, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8"
        )
        os.replace(tmp, DELISTED_PATH)
    except OSError:
        pass  # 登记表写不了不影响本次清单


# P0-3（2026-11-06 用户裁定 K）：不再自行 login/logout，统一走进程内唯一 baostock 闸门。
from chanlun_visual.baostock_gate import IO_TIMEOUT as BS_IO_TIMEOUT
from chanlun_visual.baostock_gate import gate as bs_gate

# (key, label, 市场前缀, 代码前缀)；sh.000xxx 为上证指数（非 A 股），须按交易所区分，否则误入深市
_BOARD_RULES: List[Tuple[str, str, str, Tuple[str, ...]]] = [
    ("sh_a", "上海A股", "sh.", ("600", "601", "603", "605")),
    ("kcb", "科创板", "sh.", ("688", "689")),
    ("sz_a", "深圳A股", "sz.", ("000", "001")),
    ("orig_smb", "原中小板", "sz.", ("002", "003")),
    ("cyb", "创业板", "sz.", ("300", "301", "302")),  # 302 为 2025-02 启用号段（sz.302132 由 sz.300114 变更）
]


def classify(code: str) -> Optional[str]:
    """代码前缀 → 板块 key；北交所 / B 股 / 指数 / 非沪深 A 股返回 None。"""
    c = str(code).strip().lower()
    if not c.startswith(("sh.", "sz.")):
        return None
    digits = c.split(".")[1]
    if not digits[:3].isdigit():
        return None
    for key, _, market, prefixes in _BOARD_RULES:
        if c.startswith(market) and digits.startswith(prefixes):
            return key
    return None


def excluded_reason(code: str, name: str) -> Optional[str]:
    """排除原因：bj=北交所 / b_share=B股 / st=ST及退市整理。无则 None（保留）。"""
    c = str(code).strip().lower()
    nm = (str(name) or "").upper()
    if c.startswith("bj."):
        return "bj"
    if c.startswith(("sh.9", "sz.2")):  # sh.900… / sz.200… B 股
        return "b_share"
    if "ST" in nm or "退" in nm:  # baostock 无独立 ST 标志，按名称匹配（含 *ST/SST/S*ST）
        return "st"
    return None


def _store_mod():
    import store
    return store


def _store_conn():
    """打开 market.db 并确保板块成分表已建。调用方负责 close。"""
    store = _store_mod()
    global _SCHEMA_READY
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = store.connect(DATA_DIR / "market.db")
    if not _SCHEMA_READY:
        with _SCHEMA_LOCK:
            if not _SCHEMA_READY:
                store.init_universe_schema(conn)
                _SCHEMA_READY = True
    return conn


def _candidates(day: Optional[str] = None) -> List[str]:
    base = _dt.date.fromisoformat(str(day)) if day is not None else _dt.date.today()
    candidates: List[str] = []
    for i in range(10):
        d = base - _dt.timedelta(days=i)
        if d.weekday() < 5:
            candidates.append(d.isoformat())
    if not candidates:
        candidates = [base.isoformat()]
    return candidates


def _stale_td(snap_day: str, candidates: List[str]) -> int:
    try:
        return candidates.index(snap_day)
    except ValueError:
        return len(candidates)


def _payload_from_rows(rows: Dict[str, str], board: str, snapshot_date: str,
                       label: str) -> Tuple[Optional[Dict[str, Any]], Dict[str, str]]:
    codes: List[str] = []
    names: Dict[str, str] = {}
    for code, name in rows.items():
        if excluded_reason(code, name):
            continue
        if classify(code) == board:
            codes.append(code)
            names[code] = str(name or "")
    codes.sort()
    if not codes:
        return None, names
    return {
        "board": board,
        "label": label,
        "codes": codes,
        "total": len(codes),
        "snapshot_date": snapshot_date,
    }, names


def _merge_raw_rows(all_payload: Dict[str, Any], basic_payload: Optional[Dict[str, Any]],
                    snapshot_date: str) -> Tuple[Dict[str, str], Dict[str, str]]:
    rows: Dict[str, str] = dict(all_payload.get("rows") or {})
    known = _load_delisted()
    cached_basic = basic_payload if isinstance(basic_payload, dict) else {}
    for code, rec in cached_basic.items():
        name = rec[0] if len(rec) > 0 else ""
        out_date = rec[1] if len(rec) > 1 else ""
        status = rec[2] if len(rec) > 2 else ""
        if out_date:
            known[code] = out_date
            if out_date <= snapshot_date:  # 回补历史日时，退市日晚于快照日的仍保留
                continue
        elif status == "0":
            continue
        rows.setdefault(code, name)
    return rows, known


def _write_json_snapshot(board: str, payload: Dict[str, Any]) -> None:
    try:
        UNIVERSE_DIR.mkdir(parents=True, exist_ok=True)
        target = UNIVERSE_DIR / f"{payload['snapshot_date']}_{board}.json"
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def _trigger_background_refresh(day: Optional[str] = None) -> bool:
    now = time.time()
    with _REFRESH_LOCK:
        if "all" in _REFRESH_INFLIGHT:
            return False
        if now - float(_REFRESH_LAST_FAIL.get("all", 0.0)) < REFRESH_COOLDOWN_SEC:
            return False
        _REFRESH_INFLIGHT.add("all")
    t = threading.Thread(target=_background_refresh_worker, args=(day,),
                         daemon=True, name="universe-refresh")
    t.start()
    return True


def _background_refresh_worker(day: Optional[str] = None) -> None:
    try:
        _refresh_all_from_baostock(day=day, write_json=False)
    except Exception as exc:  # noqa: BLE001 - 后台刷新失败只告警
        with _REFRESH_LOCK:
            _REFRESH_LAST_FAIL["all"] = time.time()
        warnings.warn(f"板块成分后台刷新失败: {exc}", stacklevel=2)
    finally:
        with _REFRESH_LOCK:
            _REFRESH_INFLIGHT.discard("all")


def _refresh_all_from_baostock(day: Optional[str] = None,
                               write_json: bool = False) -> Dict[str, Dict[str, Any]]:
    """联网刷新全市场原始清单与 5 个板块成分，写 DB 与 JSON；失败抛 RuntimeError。"""
    candidates = _candidates(day)
    token = None
    rows: Dict[str, str] = {}
    snapshot_date = ""
    cached_basic: Dict[str, Any] = {}
    try:
        import baostock as bs

        token = bs_gate.acquire("market_scope:refresh", timeout=BS_IO_TIMEOUT)
        today_key = _dt.date.today().isoformat()
        all_cache = UNIVERSE_DIR / f"all_{today_key}.json"
        basic_cache = UNIVERSE_DIR / f"basic_{today_key}.json"
        with bs_gate.io(BS_IO_TIMEOUT):
            cached_all = None
            if all_cache.exists():
                try:
                    cached_all = json.loads(all_cache.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    cached_all = None
            if isinstance(cached_all, dict) and cached_all.get("rows"):
                rows = dict(cached_all["rows"])
                snapshot_date = str(cached_all.get("snapshot_date") or today_key)
            else:
                for d in candidates:
                    rs = bs.query_all_stock(day=d)
                    if rs.error_code != "0":
                        raise RuntimeError(rs.error_msg)
                    probe_rows: Dict[str, str] = {}
                    while rs.next():
                        r = rs.get_row_data()
                        if len(r) >= 3:
                            probe_rows.setdefault(r[0], r[2])
                    if probe_rows:
                        rows = probe_rows
                        snapshot_date = d
                        break
                if not snapshot_date:
                    snapshot_date = candidates[0]
                if rows and write_json:
                    try:
                        UNIVERSE_DIR.mkdir(parents=True, exist_ok=True)
                        all_cache.write_text(
                            json.dumps({"snapshot_date": snapshot_date, "rows": rows}, ensure_ascii=False),
                            encoding="utf-8",
                        )
                    except OSError:
                        pass
            known = _load_delisted()
            cached_basic = None
            if basic_cache.exists():
                try:
                    cached_basic = json.loads(basic_cache.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    cached_basic = None
            if not isinstance(cached_basic, dict) or not cached_basic:
                cached_basic = {}
                rsb = bs.query_stock_basic()
                if rsb.error_code != "0":
                    raise RuntimeError(rsb.error_msg)
                while rsb.next():
                    r = rsb.get_row_data()
                    if len(r) < 2:
                        continue
                    cached_basic[r[0]] = [
                        r[1],
                        (str(r[3] or "")[:10] if len(r) > 3 else ""),
                        (str(r[5]) if len(r) > 5 else ""),
                    ]
                if write_json:
                    try:
                        UNIVERSE_DIR.mkdir(parents=True, exist_ok=True)
                        basic_cache.write_text(json.dumps(cached_basic, ensure_ascii=False), encoding="utf-8")
                    except OSError:
                        pass
            for code, rec in cached_basic.items():
                name = rec[0] if len(rec) > 0 else ""
                out_date = rec[1] if len(rec) > 1 else ""
                status = rec[2] if len(rec) > 2 else ""
                if out_date:
                    known[code] = out_date
                    if out_date <= snapshot_date:
                        continue
                elif status == "0":
                    continue
                rows.setdefault(code, name)
            if known:
                _save_delisted(known)
    except Exception as exc:  # noqa: BLE001 - 登录/查询异常即失败
        raise RuntimeError(f"板块清单获取失败: {exc}") from exc
    finally:
        if token is not None:
            bs_gate.release(token)

    if not rows:
        raise RuntimeError(
            "板块清单获取失败：接口/网络异常——候选日区间内 query_all_stock 连续零行，"
            "且 query_stock_basic 亦未返回任何记录，未取得原始清单（不落盘空快照）"
        )

    store = _store_mod()
    conn = _store_conn()
    payloads: Dict[str, Dict[str, Any]] = {}
    try:
        store.save_universe_raw(conn, "all", snapshot_date,
                                {"snapshot_date": snapshot_date, "rows": rows})
        if cached_basic:
            store.save_universe_raw(conn, "basic", snapshot_date, cached_basic)
        for key, label, _market, _prefixes in _BOARD_RULES:
            payload, names = _payload_from_rows(rows, key, snapshot_date, label)
            if payload is None:
                continue
            store.save_board_member(conn, key, snapshot_date, payload["codes"], names)
            payloads[key] = payload
            if write_json:
                _write_json_snapshot(key, payload)
        try:
            store.prune_universe(conn, keep=UNIVERSE_DB_KEEP)
        except Exception:
            pass
    finally:
        conn.close()
    return payloads


def get_sectors(day: str = None) -> Dict[str, Any]:
    """拉 baostock 全量 A 股清单并按板块分类统计；取数失败返回 available:false。"""
    token = None
    try:
        import baostock as bs
        import datetime as _dt

        token = bs_gate.acquire("market_scope:get_sectors", timeout=BS_IO_TIMEOUT)
        rows: List[Tuple[str, str]] = []
        with bs_gate.io(BS_IO_TIMEOUT):
            if day is None:
                # query_all_stock 必须传交易日；今天数据未出时往前回溯（跳过周末）
                for i in range(10):
                    d = (_dt.date.today() - _dt.timedelta(days=i)).isoformat()
                    if _dt.date.fromisoformat(d).weekday() >= 5:
                        continue
                    rs = bs.query_all_stock(day=d)  # 字段：code, tradeStatus, code_name
                    probe: List[Tuple[str, str]] = []
                    while rs.error_code == "0" and rs.next():
                        r = rs.get_row_data()
                        if len(r) >= 3:
                            probe.append((r[0], r[2]))
                    if probe:
                        rows = probe
                        break
            else:
                rs = bs.query_all_stock(day=day)
                while rs.error_code == "0" and rs.next():
                    r = rs.get_row_data()
                    if len(r) >= 3:
                        rows.append((r[0], r[2]))
    except Exception as exc:  # noqa: BLE001 - 数据源不可用时降级
        return {"available": False, "reason": str(exc)}
    finally:
        if token is not None:  # P0-3：logout 只由最后一个持有者执行
            bs_gate.release(token)

    sectors: Dict[str, Dict[str, Any]] = {
        key: {"label": label, "count": 0, "sample": []} for key, label, _, _ in _BOARD_RULES
    }
    excluded = {"st": 0, "bj": 0, "b_share": 0, "delisted": 0}
    total = 0
    for code, name in rows:
        ex = excluded_reason(code, name)
        if ex:
            excluded[ex] += 1
            continue
        key = classify(code)
        if key:
            total += 1
            sec = sectors[key]
            sec["count"] += 1
            if len(sec["sample"]) < 5:
                sec["sample"].append(code)
    return {
        "available": True,
        "total": total,
        "sectors": [
            {"key": k, "label": v["label"], "count": v["count"], "sample": v["sample"]}
            for k, v in sectors.items()
        ],
        "excluded": excluded,
    }


def list_codes(board: str, day: Optional[str] = None) -> Dict[str, Any]:
    """单板块代码清单（T2）。board 非法 → ValueError；返回 DB/缓存或刷新结果。

    读取顺序：DB 板块快照 → DB 当日原始清单现场分类 → JSON 旧快照兜底 →
    最后才同步联网。DB 数据过期时立即返回最近可用数据并后台刷新，不阻塞任务。
    返回 {"board": key, "label": label, "codes": [...], "total": n, "snapshot_date": "YYYY-MM-DD"}。
    """
    rules = {key: label for key, label, _, _ in _BOARD_RULES}
    if board not in rules:
        raise ValueError(f"未知板块: {board}")
    label = rules[board]
    candidates = _candidates(day)
    max_date = candidates[0]

    # 1) DB 板块快照
    latest = None
    try:
        conn = _store_conn()
        try:
            latest = _store_mod().load_latest_board_member(conn, board, max_date=max_date)
        finally:
            conn.close()
    except Exception:
        latest = None
    if latest:
        snap_day, member_rows = latest
        stale_td = _stale_td(snap_day, candidates)
        codes = _drop_delisted([c for c, _ in member_rows], snap_day, _load_delisted())
        if codes:
            payload = {
                "board": board,
                "label": label,
                "codes": codes,
                "total": len(codes),
                "snapshot_date": snap_day,
            }
            if stale_td <= UNIVERSE_MAX_STALE_TD:
                return payload
            _trigger_background_refresh(day=day)
            return payload

    # 2) DB 当日原始清单现场分类
    try:
        conn = _store_conn()
        try:
            store = _store_mod()
            latest_all = store.load_latest_universe_raw(conn, "all", max_date=max_date)
            if latest_all:
                all_date, all_payload = latest_all
                if _stale_td(all_date, candidates) <= UNIVERSE_MAX_STALE_TD:
                    latest_basic = store.load_latest_universe_raw(conn, "basic", max_date=all_date)
                    basic_payload = latest_basic[1] if latest_basic else None
                    rows, known = _merge_raw_rows(all_payload, basic_payload, all_date)
                    payload, names = _payload_from_rows(rows, board, all_date, label)
                    if payload is not None:
                        store.save_board_member(conn, board, all_date, payload["codes"], names)
                        if known:
                            _save_delisted(known)
                        return payload
        finally:
            conn.close()
    except Exception:
        pass

    # 3) JSON 旧快照兜底
    json_stale: Optional[Dict[str, Any]] = None
    for snapshot_date in candidates:
        probe = UNIVERSE_DIR / f"{snapshot_date}_{board}.json"
        if not probe.exists():
            continue
        try:
            payload = json.loads(probe.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if payload.get("board") != board or not payload.get("codes"):
            continue
        if str(payload.get("snapshot_date") or "") >= snapshot_date:
            snap_day = str(payload.get("snapshot_date") or snapshot_date)
            stale_td = _stale_td(snap_day, candidates)
            codes = _drop_delisted(list(payload.get("codes") or []), snap_day, _load_delisted())
            if len(codes) != len(payload.get("codes") or []):
                payload = {**payload, "codes": codes, "total": len(codes)}
            if stale_td > UNIVERSE_MAX_STALE_TD:
                if json_stale is None:
                    json_stale = payload
                continue
            try:
                conn = _store_conn()
                try:
                    _store_mod().save_board_member(
                        conn, board, snap_day, list(payload.get("codes") or []),
                        {c: "" for c in (payload.get("codes") or [])})
                finally:
                    conn.close()
            except Exception:
                pass
            return payload
    if json_stale is not None:
        _trigger_background_refresh(day=day)
        return json_stale

    # 4) 无任何可用数据时才同步联网（退役后只写 DB，不再写 JSON）
    payloads = _refresh_all_from_baostock(day=day, write_json=False)
    payload = payloads.get(board)
    if payload is None:
        raise RuntimeError(
            f"板块清单获取失败：分类异常——原始清单过滤后无一条归入板块 {board}，"
            "该板块当日不可能无票（不落盘空快照）"
        )
    return payload


def import_json_to_db() -> Dict[str, Any]:
    """把 data/universe 现有 JSON 快照导入 market.db（幂等）。"""
    store = _store_mod()
    conn = _store_conn()
    imported = {"raw_all": 0, "raw_basic": 0, "boards": 0}
    try:
        all_payloads: List[Tuple[str, Dict[str, Any]]] = []
        for p in sorted(UNIVERSE_DIR.glob("all_*.json")):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(doc, dict) or not doc.get("rows"):
                continue
            snap = str(doc.get("snapshot_date") or p.stem.split("_", 1)[1])
            store.save_universe_raw(conn, "all", snap,
                                    {"snapshot_date": snap, "rows": doc["rows"]})
            all_payloads.append((snap, doc))
            imported["raw_all"] += 1
        basic_by_date: Dict[str, Dict[str, Any]] = {}
        for p in sorted(UNIVERSE_DIR.glob("basic_*.json")):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(doc, dict) or not doc:
                continue
            basic_by_date[p.stem.split("_", 1)[1]] = doc
        for snap, _doc in all_payloads:
            later = [d for d in basic_by_date if d >= snap]
            bdate = sorted(later)[0] if later else (sorted(basic_by_date)[-1] if basic_by_date else None)
            if bdate:
                store.save_universe_raw(conn, "basic", snap, basic_by_date[bdate])
                imported["raw_basic"] += 1
        names_by_snap: Dict[str, Dict[str, str]] = {}
        for snap, doc in all_payloads:
            names_by_snap[snap] = {str(k): str(v) for k, v in (doc.get("rows") or {}).items()}
        for key, _label, _market, _prefixes in _BOARD_RULES:
            for p in sorted(UNIVERSE_DIR.glob(f"*_{key}.json")):
                try:
                    doc = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(doc, dict) or doc.get("board") != key or not doc.get("codes"):
                    continue
                snap = str(doc.get("snapshot_date") or p.stem.split("_", 1)[0])
                codes = [str(c) for c in (doc.get("codes") or [])]
                names = names_by_snap.get(snap, {})
                store.save_board_member(conn, key, snap, codes,
                                        {c: names.get(c, "") for c in codes})
                imported["boards"] += 1
        store.prune_universe(conn, keep=UNIVERSE_DB_KEEP)
    finally:
        conn.close()
    return imported


def warm_universe(day: Optional[str] = None) -> Dict[str, Any]:
    """预热当日全部板块成分（供服务启动后台线程调用；失败静默）。

    2026-12-04 根治「板块扫描卡在获取成分 0%」：逐个板块复用 list_codes 的
    缓存/联网逻辑，把板块快照提前写好；任一板块失败不影响其余板块，也不影响服务启动。
    2026-12-17 方案 A：优先读 DB，过期时触发后台刷新，不再同步阻塞启动。
    返回 {"ok": [(board, total), ...], "failed": [board, ...]}。
    """
    ok: List[Any] = []
    failed: List[str] = []
    for key, _label, _a, _b in _BOARD_RULES:
        try:
            payload = list_codes(key, day=day)
            ok.append((key, int(payload.get("total") or len(payload.get("codes") or []))))
        except Exception:  # noqa: BLE001 - 预热失败不中断
            failed.append(key)
    return {"ok": ok, "failed": failed}
