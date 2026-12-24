"""五板结构序列统一池：只合并已成功任务的结果，不触发扫描或行情更新。"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from .ranking import SCORING_VERSION, combined_sort_key

SCHEMA_VERSION = 1
BOARD_DEFINITIONS = (
    ("sh_a", "上海A股"),
    ("kcb", "科创板"),
    ("sz_a", "深圳A股"),
    ("orig_smb", "原中小板"),
    ("cyb", "创业板"),
)
BOARD_LABELS = dict(BOARD_DEFINITIONS)
DATA_DIR = Path(os.environ.get("CHANLUN_DATA_DIR", Path(__file__).resolve().parents[2] / "data"))
POOL_ROOT = DATA_DIR / "screen_rankings"
# 2026-12-17 P2 收尾：默认落库 market.db 的 screen_ranking_pool；设 file 可回滚文件。
RANKING_POOL_BACKEND = os.environ.get("CHANLUN_RANKING_POOL_BACKEND", "db").strip() or "db"
_PRIVATE_EXT = Path(__file__).resolve().parents[2] / "private_ext"
if str(_PRIVATE_EXT) not in sys.path:
    sys.path.insert(0, str(_PRIVATE_EXT))


def _empty_board(board: str) -> Dict[str, Any]:
    return {
        "board": board,
        "board_label": BOARD_LABELS[board],
        "covered": False,
        "source_task_id": None,
        "total": 0,
        "scanned": 0,
        "hits": 0,
        "errors": 0,
        "update_failed_n": 0,
        "degraded": False,
        "sequence": [],
    }


def empty_snapshot() -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "asof": None,
        "window": None,
        "engine_version": None,
        "scoring_version": SCORING_VERSION,
        "contract_id": None,
        "generated_at": None,
        "coverage": {
            "required_boards": [{"key": key, "label": label} for key, label in BOARD_DEFINITIONS],
            "covered_boards": [],
            "missing_boards": [key for key, _ in BOARD_DEFINITIONS],
            "degraded_boards": [],
            "covered_count": 0,
            "five_board_complete": False,
            "universe_complete": False,
        },
        "boards": {key: _empty_board(key) for key, _ in BOARD_DEFINITIONS},
        "overall": [],
    }


def _read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _db_load(key: str) -> Optional[Dict[str, Any]]:
    if RANKING_POOL_BACKEND == "file":
        return None
    try:
        import store
        conn = store.connect(read_only=True)
        try:
            return store.load_ranking_pool(conn, key)
        finally:
            conn.close()
    except Exception:
        return None


def _db_save(key: str, payload: Dict[str, Any]) -> bool:
    if RANKING_POOL_BACKEND == "file":
        return False
    try:
        import store
        conn = store.connect()
        try:
            store.init_ranking_pool_schema(conn)
            store.save_ranking_pool(conn, key, payload)
        finally:
            conn.close()
        return True
    except Exception:
        return False


def _load_pool(key: str, path: Path) -> Optional[Dict[str, Any]]:
    payload = _db_load(key)
    if payload is not None:
        return payload
    return _read_json(path)


def _save_pool(key: str, path: Path, payload: Dict[str, Any]) -> None:
    if _db_save(key, payload):
        return
    _atomic_write(path, payload)


def load_latest() -> Dict[str, Any]:
    """读取最近发布快照；db 模式优先读库，缺失回退旧文件；都没有返回稳定空结构。"""
    return _load_pool("latest", POOL_ROOT / "latest.json") or empty_snapshot()


def make_contract_id(window: int, engine_version: str, scoring_version: str) -> str:
    raw = f"{window}|{engine_version}|{scoring_version}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"w{window}-{digest}"


def _atomic_write(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _same_contract(payload: Dict[str, Any], asof: str, contract_id: str) -> bool:
    return (
        payload.get("schema_version") == SCHEMA_VERSION
        and payload.get("asof") == asof
        and payload.get("contract_id") == contract_id
    )


def _refresh(snapshot: Dict[str, Any]) -> None:
    boards = snapshot["boards"]
    for key, _ in BOARD_DEFINITIONS:
        boards.setdefault(key, _empty_board(key))
    covered = [key for key, _ in BOARD_DEFINITIONS if boards[key].get("covered")]
    missing = [key for key, _ in BOARD_DEFINITIONS if key not in covered]
    degraded = [key for key in covered if boards[key].get("degraded")]
    complete = len(covered) == len(BOARD_DEFINITIONS)
    snapshot["coverage"] = {
        "required_boards": [{"key": key, "label": label} for key, label in BOARD_DEFINITIONS],
        "covered_boards": covered,
        "missing_boards": missing,
        "degraded_boards": degraded,
        "covered_count": len(covered),
        "five_board_complete": complete,
        "universe_complete": complete and not degraded,
    }
    candidates = []
    for key in covered:
        candidates.extend(copy.deepcopy(boards[key].get("sequence") or []))
    candidates.sort(key=combined_sort_key)
    overall = candidates[:10]
    for index, row in enumerate(overall, 1):
        row["pool_rank"] = index
    snapshot["overall"] = overall


def publish_task(task: Dict[str, Any]) -> Dict[str, Any]:
    """将一个成功板块任务替换进同口径快照，并原子发布 latest.json。"""
    board = str(task.get("board") or "")
    if task.get("scope") != "board" or task.get("status") != "done" or board not in BOARD_LABELS:
        return load_latest()
    result = task.get("result")
    if not isinstance(result, dict):
        return load_latest()

    asof = str(task.get("covered_trading_day") or task.get("asof") or result.get("asof") or "")
    window = int(task.get("window") or 30)
    engine_version = str(result.get("engine_version") or "unknown")
    scoring = result.get("scoring") or {}
    scoring_version = str(scoring.get("version") or SCORING_VERSION)
    contract_id = make_contract_id(window, engine_version, scoring_version)
    snapshot_path = POOL_ROOT / asof / f"{contract_id}.json"
    snapshot_key = f"{asof}/{contract_id}"
    snapshot = _load_pool(snapshot_key, snapshot_path) or empty_snapshot()
    if not _same_contract(snapshot, asof, contract_id):
        snapshot = empty_snapshot()

    label = str(task.get("board_label") or BOARD_LABELS[board])
    source_task_id = str(task.get("task_id") or "")
    rows = []
    for source in (result.get("sequence") or [])[:10]:
        row = copy.deepcopy(source)
        row.update({"board": board, "board_label": label, "source_task_id": source_task_id})
        rows.append(row)
    errors = int(task.get("errors") or len(result.get("errors") or []))
    update_failed_n = int(task.get("update_failed_n") or result.get("update_failed_n") or 0)
    degraded_count = int(result.get("degraded_count") or 0)
    snapshot["boards"][board] = {
        "board": board,
        "board_label": label,
        "covered": True,
        "source_task_id": source_task_id,
        "total": int(task.get("total") or result.get("total") or 0),
        "scanned": int(result.get("total") or task.get("processed") or 0),
        "hits": len(result.get("hits") or []),
        "errors": errors,
        "update_failed_n": update_failed_n,
        "degraded": bool(errors or update_failed_n or degraded_count),
        "sequence": rows,
    }
    snapshot.update({
        "asof": asof,
        "window": window,
        "engine_version": engine_version,
        "scoring_version": scoring_version,
        "contract_id": contract_id,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    })
    _refresh(snapshot)
    _save_pool(snapshot_key, snapshot_path, snapshot)
    _save_pool("latest", POOL_ROOT / "latest.json", snapshot)
    return snapshot
