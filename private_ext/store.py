# -*- coding: utf-8 -*-
"""数据存储门面：图层级增量存储的 P0 地基（施工单 20261214）。

P0 目标（不动引擎、零网络、纯本地镜像）：
  - bar 表：data/ohlcv_v2/*.parquet 的 sqlite 只读镜像（parquet 仍是真源）；
  - engine_registry / structure_layer / signal/order/fill/position 建表（结构层与
    账本本期只建表不写，P1/P3 启用）；
  - 一致性对账：全市场根数 == parquet 根数，抽样逐字段比对。

设计约束（继承既有纪律）：
  - 数据口径不动：本模块不做第二套清洗，bar 只按 parquet 原样落库；
  - 取数纪律不动：纯本地零网络；
  - 选型：sqlite 为标准库后端（与 chan.py db_util 默认一致、零新依赖），
    backend 参数预留给未来 duckdb 分析侧，本期不装不写；
  - engine_ver 只来自 structure_version() 指纹，禁止人工版本号。

CLI：
  python -m private_ext.store init
  python -m private_ext.store sync [--limit N] [--codes a,b]
  python -m private_ext.store verify [--sample N]
  python -m private_ext.store extent --code sz.000553
  python -m private_ext.store read --code sz.000553 --begin 2026-01-01
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import os
import sqlite3
import struct
import sys
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.environ.get("CHANLUN_DATA_DIR", ROOT / "data"))
OHLCV2_DIR = DATA_DIR / "ohlcv_v2"
DB_PATH = DATA_DIR / "market.db"

# structure_layer 单独成常量：P3 池缓存入库只建这一张表，
# 不因建表把用户已删除的 bar 表重新拉回。
_STRUCTURE_LAYER_DDL = """
CREATE TABLE IF NOT EXISTS structure_layer (
  code TEXT NOT NULL, freq TEXT NOT NULL, asof TEXT NOT NULL,
  engine_ver TEXT NOT NULL, layer TEXT NOT NULL,
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (code, freq, engine_ver, layer, asof)
);
CREATE INDEX IF NOT EXISTS ix_sl_layer_asof ON structure_layer (layer, asof, engine_ver, code);
"""

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS bar (
  market TEXT NOT NULL,
  code   TEXT NOT NULL,
  freq   TEXT NOT NULL,
  adj    TEXT NOT NULL DEFAULT 'none',
  d      TEXT NOT NULL,
  o REAL, h REAL, l REAL, c REAL, v REAL, a REAL, t TEXT,
  PRIMARY KEY (market, code, freq, adj, d)
);
CREATE INDEX IF NOT EXISTS ix_bar_code_d ON bar (market, code, freq, adj, d);

CREATE TABLE IF NOT EXISTS engine_registry (
  engine_ver TEXT PRIMARY KEY,
  structure_fingerprint TEXT NOT NULL,
  created_at TEXT NOT NULL,
  note TEXT
);

""" + _STRUCTURE_LAYER_DDL + """

CREATE TABLE IF NOT EXISTS signal (
  signal_id TEXT PRIMARY KEY,
  market TEXT NOT NULL, code TEXT NOT NULL,
  lv_chain TEXT NOT NULL,
  bstype TEXT, is_buy INTEGER, add_date TEXT,
  open_thred REAL, sl_thred REAL, target_klu_time TEXT,
  watching INTEGER DEFAULT 1, unwatch_reason TEXT, signal_last_modify TEXT,
  engine_ver TEXT, model_version TEXT,
  model_score_before REAL, snapshot_before TEXT,
  model_score_after REAL, snapshot_after TEXT
);

CREATE TABLE IF NOT EXISTS "order" (
  order_id TEXT PRIMARY KEY,
  signal_id TEXT, env TEXT,
  side TEXT, quota INTEGER, price REAL, status TEXT,
  broker_ref TEXT, created_at TEXT, updated_at TEXT,
  FOREIGN KEY (signal_id) REFERENCES signal(signal_id)
);

CREATE TABLE IF NOT EXISTS fill (
  fill_id TEXT PRIMARY KEY,
  order_id TEXT, price REAL, quota INTEGER, filled_at TEXT,
  FOREIGN KEY (order_id) REFERENCES "order"(order_id)
);

CREATE TABLE IF NOT EXISTS position (
  position_id TEXT PRIMARY KEY,
  signal_id TEXT, market TEXT, code TEXT,
  open_price REAL, open_date TEXT, quota INTEGER, avg_cost REAL,
  peak_price_after_open REAL,
  cover_avg_price REAL, cover_quota INTEGER, cover_date TEXT, cover_reason TEXT,
  open_err INTEGER DEFAULT 0, close_err INTEGER DEFAULT 0,
  open_err_reason TEXT, close_err_reason TEXT,
  FOREIGN KEY (signal_id) REFERENCES signal(signal_id)
);
"""

INSERT_BAR_SQL = """
INSERT OR REPLACE INTO bar (market, code, freq, adj, d, o, h, l, c, v, a, t)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def _now_iso() -> str:
    return _dt.datetime.now().isoformat(timespec="seconds")


def connect(path: str | os.PathLike = DB_PATH, read_only: bool = False) -> sqlite3.Connection:
    """打开 sqlite 连接（DELETE journal / busy_timeout / Row 工厂）。

    返回 connection；调用方负责 close。read_only 供对账/只读工具。
    check_same_thread=False：api/预热在多线程下复用同一连接，串行化由调用方负责。
    """
    p = str(path)
    if read_only:
        uri = f"file:{p}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5, check_same_thread=False)
    else:
        conn = sqlite3.connect(p, timeout=5, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if not read_only:
        # 用 DELETE journal 而非 WAL：单机单写者足够，且规避 Windows 杀软对
        # -shm/-wal 旁路文件的实时扫描锁（实测 WAL 会稳定复现 disk I/O error，
        # 见施工单 20261214 P0 风险表）。
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """幂等建表（CREATE TABLE IF NOT EXISTS），不触碰既有数据。"""
    conn.executescript(SCHEMA_SQL)
    conn.commit()


# ---------- 域一：行情 bar 镜像 ----------

def _parquet_files(market: str) -> List[Path]:
    """P0 仅 cn_a 日线：data/ohlcv_v2/*.parquet。market 参数预留，未识别返回空。"""
    if market != "cn_a":
        return []
    return sorted(OHLCV2_DIR.glob("*.parquet"))


def _code_from_parquet(p: Path) -> str:
    """'sz_000553.parquet' → 'sz.000553'。"""
    stem = p.stem  # sz_000553
    ex, _, num = stem.partition("_")
    return f"{ex}.{num}"


def sync_bars_from_parquet(conn: sqlite3.Connection, market: str = "cn_a",
                           freq: str = "1d", limit: Optional[int] = None,
                           codes: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """把 parquet 批量 upsert 进 bar 表（幂等，按主键替换）。

    返回 {"files", "rows", "skipped"}。单大事务 + synchronous=NORMAL（连接已设）。
    """
    import pyarrow.parquet as pq  # 延迟导入：P0 只此函数用 pyarrow

    files = _parquet_files(market)
    if codes:
        want = set(codes)
        files = [p for p in files if _code_from_parquet(p) in want]
    if limit:
        files = files[:limit]
    cur = conn.cursor()
    rows = 0
    skipped = 0
    started = _dt.datetime.now()
    # 单事务批量；10 万行一 commit 控制 WAL 增长，避免长事务阻塞读
    batch_rows: List[tuple] = []
    BATCH = 100_000
    for p in files:
        code = _code_from_parquet(p)
        tbl = pq.read_table(p, columns=["d", "o", "h", "l", "c", "v", "a", "t"])
        n = tbl.num_rows
        arr = tbl.to_pylist()
        for row in arr:
            # 原样落库：parquet 是真源，o/c/v/a 可能为 None（如 2007-09-04 全市场
            # 部分票缺字段），按原样写 NULL，不做推断/清洗（P0 红线）。
            # 仅 d 必须非空（主键），h/l 有值；其余 None 直接透传。
            batch_rows.append((
                market, code, freq, "none",
                str(row["d"]),
                None if row["o"] is None else float(row["o"]),
                None if row["h"] is None else float(row["h"]),
                None if row["l"] is None else float(row["l"]),
                None if row["c"] is None else float(row["c"]),
                None if row["v"] is None else float(row["v"]),
                None if row["a"] is None else float(row["a"]),
                str(row.get("t") or ""),
            ))
        rows += n
        if len(batch_rows) >= BATCH:
            cur.executemany(INSERT_BAR_SQL, batch_rows)
            conn.commit()
            batch_rows = []
    if batch_rows:
        cur.executemany(INSERT_BAR_SQL, batch_rows)
        conn.commit()
    elapsed = (_dt.datetime.now() - started).total_seconds()
    return {"files": len(files), "rows": rows, "skipped": skipped,
            "elapsed_s": round(elapsed, 2)}


def verify_bars(conn: sqlite3.Connection, market: str = "cn_a",
                sample: int = 20) -> Dict[str, Any]:
    """对账：全市场根数 == parquet 根数；抽样 sample 票逐字段比对。

    返回 {"files", "db_rows", "pq_rows", "match", "sample_checks": [...]}。
    """
    import pyarrow.parquet as pq

    files = _parquet_files(market)
    db_rows = conn.execute(
        "SELECT COUNT(*) FROM bar WHERE market=? AND freq='1d' AND adj='none'",
        (market,)).fetchone()[0]
    pq_rows = 0
    for p in files:
        pq_rows += pq.ParquetFile(p).metadata.num_rows
    # 抽样逐字段
    sample_checks = []
    for p in files[:sample]:
        code = _code_from_parquet(p)
        tbl = pq.read_table(p, columns=["d", "o", "h", "l", "c", "v", "a", "t"])
        rows = tbl.to_pylist()
        db = conn.execute(
            "SELECT d,o,h,l,c,v,a FROM bar WHERE market=? AND code=? AND freq='1d' AND adj='none' ORDER BY d",
            (market, code)).fetchall()
        if len(db) != len(rows):
            sample_checks.append({"code": code, "ok": False,
                                  "reason": f"rows {len(db)}!={len(rows)}"})
            continue
        bad = None
        for a, b in zip(rows, db):
            if str(a["d"]) != b["d"]:
                bad = f"d {a['d']}!={b['d']}"; break
            for k in ("o", "h", "l", "c", "v", "a"):
                x, y = a[k], b[k]
                if (x is None) != (y is None) or (x is not None and abs(x - y) > 1e-6):
                    bad = f"{k} {a[k]}!={b[k]}"; break
            if bad:
                break
        sample_checks.append({"code": code, "ok": bad is None,
                              "reason": bad or ""})
    match = (db_rows == pq_rows) and all(c["ok"] for c in sample_checks)
    return {"files": len(files), "db_rows": db_rows, "pq_rows": pq_rows,
            "match": match, "sample_checks": sample_checks}


def bar_extent(conn: sqlite3.Connection, code: str, freq: str = "1d",
               adj: str = "none", market: str = "cn_a"):
    """返回 (首日, 末日, 根数)。"""
    row = conn.execute(
        "SELECT MIN(d), MAX(d), COUNT(*) FROM bar "
        "WHERE market=? AND code=? AND freq=? AND adj=?",
        (market, code, freq, adj)).fetchone()
    if row is None or row[2] is None:
        return (None, None, 0)
    return (row[0], row[1], row[2])


def read_bars(conn: sqlite3.Connection, code: str, freq: str = "1d",
              adj: str = "none", begin: Optional[str] = None,
              end: Optional[str] = None, market: str = "cn_a") -> List[Dict[str, Any]]:
    """返回与 BarSource 同形状 [{d,o,h,l,c,v,a,t}]（升序）。"""
    sql = ("SELECT d,o,h,l,c,v,a,t FROM bar "
           "WHERE market=? AND code=? AND freq=? AND adj=?")
    params: List[Any] = [market, code, freq, adj]
    if begin:
        sql += " AND d>=?"; params.append(begin)
    if end:
        sql += " AND d<=?"; params.append(end)
    sql += " ORDER BY d"
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


# ---------- 域二：结构层快照（P1） ----------

def engine_ver() -> str:
    """当前结构分口径指纹（= result_cache.structure_version()）。

    P1 埋点用它做 engine_ver 列值，保证「口径变 → 版本变 → 新旧并存可 diff」。
    延迟导入避免顶层依赖环（result_cache 依赖 ROOT 常量，本模块已是独立根）。
    """
    from src.chanlun_visual.result_cache import structure_version
    return structure_version()


def register_engine(conn: sqlite3.Connection, *, note: Optional[str] = None) -> str:
    """登记当前 engine_ver 到 engine_registry（幂等）。返回版本号。"""
    ver = engine_ver()
    conn.execute(
        "INSERT OR IGNORE INTO engine_registry (engine_ver, structure_fingerprint, created_at, note) "
        "VALUES (?,?,?,?)",
        (ver, ver, _now_iso(), note))
    conn.commit()
    return ver


# 各层最小 payload 字段（与 engine.analyze 返回的 layers / chan.divergence_points 对齐）。
# 只存最小必要字段，不存全量（全量在 bar 表与文件缓存）。
_LAYER_KEYS: Dict[str, List[str]] = {
    "kline": ["n", "first_d", "last_d"],  # 冗余校验：根数 + 首末日期
    "fractal": ["id", "kind", "price", "merged_index", "raw_index"],
    "bi": ["id", "direction", "start_price", "end_price", "start_index", "end_index"],
    "seg": ["id", "direction", "start_price", "end_price", "start_index", "end_index",
            "method", "confirmed_at"],
    "center": ["id", "zg", "zd", "gg", "dd", "raw_start", "raw_end", "unit_type",
               "confirmed_at"],
    "bsp": ["type", "is_buy", "level", "bar", "date", "price", "nature", "bi_idx",
            "begin_date", "begin_price", "kind", "tier", "standard",
            "divergence_rate", "evidence_id"],
}


def capture_layers(analysis: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """从一次 engine.analyze 结果抽取各层最小 payload。

    输入：engine.analyze() 的完整返回。
    输出：{layer: {payload...}}，layer ∈ {"kline","fractal","bi","seg","center","bsp"}。
    缺层不报错（返回空 dict，调用方按 missing 处理），保证埋点不因结构变化中断主流程。
    """
    out: Dict[str, Dict[str, Any]] = {}
    lay = (analysis or {}).get("layers") or {}
    # kline：根数 + 首末（merged_bars 是合并后；raw 根数用 meta 无则取 merged）
    mb = lay.get("merged_bars") or []
    if mb:
        out["kline"] = {"n": len(mb), "first_d": mb[0].get("date"),
                        "last_d": mb[-1].get("date")}
    # fractal / bi / seg / center（engine layers 键：fractals/strokes/segments/centers）
    for layer, src_key, keys in (
            ("fractal", "fractals", _LAYER_KEYS["fractal"]),
            ("bi", "strokes", _LAYER_KEYS["bi"]),
            ("seg", "segments", _LAYER_KEYS["seg"]),
            ("center", "centers", _LAYER_KEYS["center"])):
        items = lay.get(src_key) or []
        if items:
            out[layer] = [{k: p.get(k) for k in keys} for p in items]
    # bsp：从 chan.divergence_points 取（含 nature 的完整口径），按 (date, level, bi_idx) 升序
    chan = ((analysis or {}).get("state") or {}).get("chan") or {}
    dp = chan.get("divergence_points") or []
    if dp:
        keys = _LAYER_KEYS["bsp"]
        items = [{k: p.get(k) for k in keys} for p in dp]
        items.sort(key=lambda p: (str(p.get("date") or ""),
                                  str(p.get("level") or ""),
                                  int(p.get("bi_idx") or 0)))
        out["bsp"] = items
    return out


def save_structure(conn: sqlite3.Connection, *, code: str, freq: str,
                   asof: str, engine_ver: str, layers: Dict[str, Any]) -> int:
    """写结构层快照（版本化，按主键 INSERT OR REPLACE，不覆盖其它版本）。

    layers 为 capture_layers 的输出；每层一行。返回写入层数。
    注：code 前缀（sz.000553 / AAPL / EURUSD）已承载市场维度，无需 market 列。
    """
    cur = conn.cursor()
    now = _now_iso()
    n = 0
    for layer, payload in layers.items():
        if payload is None:
            continue
        cur.execute(
            "INSERT OR REPLACE INTO structure_layer "
            "(code, freq, asof, engine_ver, layer, payload, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (code, freq, asof, engine_ver, layer,
             json.dumps(payload, ensure_ascii=False, separators=(",", ":")), now))
        n += 1
    conn.commit()
    return n


def load_structure(conn: sqlite3.Connection, *, code: str, freq: str,
                   asof: str, engine_ver: Optional[str] = None,
                   layer: Optional[str] = None) -> Dict[str, Any]:
    """读结构层快照。engine_ver=None 取最新；layer=None 取全部层。

    返回 {layer: payload}（payload 已反序列化）。无记录返回 {}。
    """
    sql = ("SELECT layer, payload FROM structure_layer "
           "WHERE code=? AND freq=? AND asof=?")
    params: List[Any] = [code, freq, asof]
    if engine_ver:
        sql += " AND engine_ver=?"; params.append(engine_ver)
    if layer:
        sql += " AND layer=?"; params.append(layer)
    sql += " ORDER BY engine_ver DESC"
    out: Dict[str, Any] = {}
    for row in conn.execute(sql, params).fetchall():
        try:
            out[row["layer"]] = json.loads(row["payload"])
        except (ValueError, TypeError):
            out[row["layer"]] = row["payload"]
    return out


def diff_structure(conn: sqlite3.Connection, *, code: str, asof: str,
                   ver_a: str, ver_b: str, layer: str = "bsp",
                   freq: str = "1d") -> Dict[str, Any]:
    """对比同一 asof 下两个 engine_ver 的结构差异（000553 口径变更演示用）。

    layer 用 "bsp" 或 "bi"/"seg"/"center"。点按 (date, level, bi_idx) 对齐比较。
    返回 {"changed": [...], "same": [...], "a_only": [...], "b_only": [...]}。
    """
    a = load_structure(conn, code=code, freq=freq, asof=asof,
                       engine_ver=ver_a, layer=layer).get(layer) or []
    b = load_structure(conn, code=code, freq=freq, asof=asof,
                       engine_ver=ver_b, layer=layer).get(layer) or []

    def _key(p: Dict[str, Any]):
        # bsp 点用 (date, level, bi_idx)；其余层（bi/seg/center）自带稳定 id
        if p.get("id") is not None:
            return ("id", p.get("id"))
        return (str(p.get("date") or ""), str(p.get("level") or ""),
                int(p.get("bi_idx") or 0))
    da = {_key(p): p for p in a}
    db = {_key(p): p for p in b}
    changed, same, a_only, b_only = [], [], [], []
    for k, pa in da.items():
        if k in db:
            (changed if pa != db[k] else same).append({"key": k, "a": pa, "b": db[k]})
        else:
            a_only.append({"key": k, "a": pa})
    for k, pb in db.items():
        if k not in da:
            b_only.append({"key": k, "b": pb})
    return {"changed": changed, "same": same, "a_only": a_only, "b_only": b_only}


# ---------- 域三：池缓存入库（P3） ----------
# 把 screener 的 data/pool_cache/<want_end>/chunk_NN.json 改存 structure_layer(layer='pool')。
# 一票一行，按 (code, freq, engine_ver, layer, asof) 主键；读/写/清理都走 SQL，
# 不再有「每日一个目录、每日 16 个 80MB 大块」的文件管理负担。
# 口径零变化：payload 就是原 chunk 里的 entry（_bundle_snapshot 原样输出），
# 读回后与文件缓存逐字段等价。

POOL_LAYER = "pool"
PICK_LAYER = "pick"


def pool_engine_ver(bundle_version: str, pool_version: str) -> str:
    """池层版本键：bundle 版本 + 池口径版本。

    任一升版 → 该列值变化 → 旧行不再被选中（等价于原「按目录/版本整体失效」）。
    用独立前缀 `pool:` 与 structure_version() 指纹行区隔，互不干扰。
    """
    return f"pool:{bundle_version}:{pool_version}"


def pick_engine_ver(engine_version: str, bundle_version: str,
                    pool_version: str) -> str:
    """结果层版本键：引擎版本 + 池/bundle 版本；任一升版旧结果行不再命中。"""
    return f"pick:{engine_version}:{bundle_version}:{pool_version}"


def init_pool_schema(conn: sqlite3.Connection) -> None:
    """只建 structure_layer（含池层索引），不触碰 bar / 账本表。幂等。"""
    conn.executescript(_STRUCTURE_LAYER_DDL)
    conn.commit()


def save_pool_entries(conn: sqlite3.Connection, entries: Dict[str, Any], *,
                      asof: str, engine_ver: str, freq: str = "1d",
                      layer: str = POOL_LAYER) -> int:
    """批量写 layer 层（单事务）。返回写入行数。坏 entry 跳过，绝不中断扫描。

    layer 默认 pool（池缓存）；结果层传 layer='pick'，表结构完全复用。
    """
    if not entries:
        return 0
    now = _now_iso()
    rows: List[tuple] = []
    for code, entry in entries.items():
        if not isinstance(entry, dict) or not code:
            continue
        try:
            payload = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            continue
        rows.append((str(code), freq, str(asof), engine_ver, layer,
                     payload, now))
    if not rows:
        return 0
    conn.executemany(
        "INSERT OR REPLACE INTO structure_layer "
        "(code, freq, asof, engine_ver, layer, payload, created_at) "
        "VALUES (?,?,?,?,?,?,?)", rows)
    conn.commit()
    return len(rows)


def load_pool_entries(conn: sqlite3.Connection, codes: Sequence[str], *,
                      asof: str, engine_ver: str,
                      freq: str = "1d",
                      layer: str = POOL_LAYER) -> Dict[str, Dict[str, Any]]:
    """按 code 批量读 layer 层。返回 {code: entry}；坏行按未命中跳过。"""
    out: Dict[str, Dict[str, Any]] = {}
    want = [str(c) for c in codes if c]
    if not want:
        return out
    BATCH = 500   # 避开 sqlite 变量上限（999），同时保持单次查询足够大
    for i in range(0, len(want), BATCH):
        part = want[i:i + BATCH]
        sql = ("SELECT code, payload FROM structure_layer "
               "WHERE freq=? AND asof=? AND engine_ver=? AND layer=? "
               "AND code IN (%s)" % ",".join("?" * len(part)))
        params: List[Any] = [freq, str(asof), engine_ver, layer] + part
        for row in conn.execute(sql, params).fetchall():
            try:
                out[row["code"]] = json.loads(row["payload"])
            except (ValueError, TypeError):
                continue
    return out


def prune_pool_entries(conn: sqlite3.Connection, *, engine_ver: str,
                       keep: int = 3, protect: Optional[str] = None,
                       freq: str = "1d", layer: str = POOL_LAYER) -> int:
    """只保留最近 keep 个 asof 的 layer 层，并清掉非当前 engine_ver 的旧行。

    protect 指定的 asof 永不删除（当前 want_end，兼容对历史交易日回补）。
    返回删除行数。语义与原 _prune_pool_cache（按目录保留 N 天）一一对应。
    """
    if keep < 1:
        keep = 1
    asofs = [r[0] for r in conn.execute(
        "SELECT DISTINCT asof FROM structure_layer WHERE layer=? AND engine_ver=? AND freq=? "
        "ORDER BY asof DESC", (layer, engine_ver, freq)).fetchall()]
    drop = [a for a in asofs[keep:] if protect is None or a != str(protect)]
    n = 0
    if drop:
        cur = conn.execute(
            "DELETE FROM structure_layer WHERE layer=? AND engine_ver=? AND freq=? "
            "AND asof IN (%s)" % ",".join("?" * len(drop)),
            [layer, engine_ver, freq] + drop)
        n += cur.rowcount
    cur = conn.execute(
        "DELETE FROM structure_layer WHERE layer=? AND engine_ver<>?",
        (layer, engine_ver))
    n += cur.rowcount
    conn.commit()
    return n


# ---------- 域五：选股任务结果层（screen_result，整任务结果压缩落库） ----------
# 2026-12-14 用户裁定：每天行情更新后选股结果（数字层 hits + 结构层结构分）即固定；
# 第二次及以后的重复扫描不必重算，按 result_key 直接从库取回首算结果。
# 一份结果 7~25MB（含 observed），zlib 压缩后约 1~4MB，BLOB 存 sqlite。
_SCREEN_RESULT_DDL = """
CREATE TABLE IF NOT EXISTS screen_result (
  result_key TEXT PRIMARY KEY,
  asof TEXT NOT NULL,
  window INTEGER NOT NULL,
  engine_ver TEXT NOT NULL,
  payload BLOB NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sr_created ON screen_result (created_at);
"""


def init_screen_result_schema(conn: sqlite3.Connection) -> None:
    """只建 screen_result 表（幂等）。"""
    conn.executescript(_SCREEN_RESULT_DDL)
    conn.commit()


def save_screen_result(conn: sqlite3.Connection, result_key: str, *,
                       asof: str, window: int, engine_ver: str,
                       payload: Dict[str, Any]) -> int:
    """写一份任务结果（zlib 压缩 BLOB）。返回压缩后字节数；失败抛异常由调用方降级。"""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    blob = zlib.compress(raw, 1)
    conn.execute(
        "INSERT OR REPLACE INTO screen_result "
        "(result_key, asof, window, engine_ver, payload, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (str(result_key), str(asof), int(window), str(engine_ver),
         sqlite3.Binary(blob), _now_iso()))
    conn.commit()
    return len(blob)


def load_screen_result(conn: sqlite3.Connection, result_key: str, *,
                       engine_ver: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """按 key 读任务结果；表缺失/版本不符/损坏一律返回 None（按未命中处理）。"""
    try:
        row = conn.execute(
            "SELECT engine_ver, payload FROM screen_result WHERE result_key=?",
            (str(result_key),)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    if engine_ver is not None and str(row["engine_ver"]) != str(engine_ver):
        return None
    try:
        doc = json.loads(zlib.decompress(row["payload"]).decode("utf-8"))
    except Exception:  # noqa: BLE001 - 坏行按未命中
        return None
    return doc if isinstance(doc, dict) else None


def prune_screen_results(conn: sqlite3.Connection, keep: int = 50) -> int:
    """按创建时间保留最近 keep 份结果，删除更早的行。返回删除行数。"""
    if keep < 1:
        keep = 1
    rows = conn.execute(
        "SELECT result_key FROM screen_result ORDER BY created_at DESC").fetchall()
    drop = [r[0] for r in rows[keep:]]
    if not drop:
        return 0
    cur = conn.execute(
        "DELETE FROM screen_result WHERE result_key IN (%s)" % ",".join("?" * len(drop)),
        drop)
    conn.commit()
    return cur.rowcount


# ---------- 域五a：每日数字层规范表（2026-12-17 P2） ----------
_SCREEN_DAILY_DDL = """
CREATE TABLE IF NOT EXISTS screen_task (
  task_id TEXT PRIMARY KEY,
  trade_date TEXT NOT NULL,
  scope TEXT,
  board TEXT,
  window INTEGER,
  engine_ver TEXT,
  status TEXT,
  total INTEGER,
  hits_count INTEGER,
  rejected_count INTEGER,
  errors_count INTEGER,
  meta_json TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_st_date_board ON screen_task (trade_date, board);
CREATE TABLE IF NOT EXISTS screen_daily_result (
  task_id TEXT NOT NULL,
  code TEXT NOT NULL,
  trade_date TEXT NOT NULL,
  board TEXT,
  window INTEGER,
  engine_ver TEXT,
  status TEXT,
  payload BLOB NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (task_id, code)
);
CREATE INDEX IF NOT EXISTS ix_sdr_date_board ON screen_daily_result (trade_date, board, code);
"""


def init_screen_daily_schema(conn: sqlite3.Connection) -> None:
    """建每日数字层规范表（幂等）。"""
    conn.executescript(_SCREEN_DAILY_DDL)
    conn.commit()


def save_screen_daily_result(conn: sqlite3.Connection, task_id: str, *,
                             trade_date: str, scope: Optional[str], board: Optional[str],
                             window: int, engine_ver: str, status: str, total: int,
                             hits_count: int, rejected_count: int, errors_count: int,
                             meta: Dict[str, Any],
                             rows: Sequence[Tuple[str, str, Dict[str, Any]]]) -> int:
    """整任务元数据 + 逐票明细落库；同一 task_id 幂等替换。返回写入票数。"""
    now = _now_iso()
    conn.execute(
        "INSERT OR REPLACE INTO screen_task "
        "(task_id, trade_date, scope, board, window, engine_ver, status, total, "
        " hits_count, rejected_count, errors_count, meta_json, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (str(task_id), str(trade_date), scope, board, int(window), str(engine_ver),
         str(status), int(total), int(hits_count), int(rejected_count),
         int(errors_count), json.dumps(meta, ensure_ascii=False, default=str), now))
    conn.execute("DELETE FROM screen_daily_result WHERE task_id=?", (str(task_id),))
    batch = []
    for code, row_status, payload in rows:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
        blob = zlib.compress(raw, 1)
        batch.append((str(task_id), str(code), str(trade_date), board, int(window),
                      str(engine_ver), str(row_status), sqlite3.Binary(blob), now))
    if batch:
        conn.executemany(
            "INSERT OR REPLACE INTO screen_daily_result "
            "(task_id, code, trade_date, board, window, engine_ver, status, payload, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)", batch)
    conn.commit()
    return len(batch)


def load_screen_daily_task(conn: sqlite3.Connection, task_id: str) -> Optional[Dict[str, Any]]:
    """读每日数字层任务元数据；无记录返回 None。"""
    try:
        row = conn.execute(
            "SELECT * FROM screen_task WHERE task_id=?", (str(task_id),)).fetchone()
    except sqlite3.Error:
        return None
    return dict(row) if row is not None else None


# ---------- 域五c：统一排序池（screen_ranking_pool，2026-12-17 P2 收尾） ----------
_SCREEN_RANKING_DDL = """
CREATE TABLE IF NOT EXISTS screen_ranking_pool (
  pool_key TEXT PRIMARY KEY,
  payload BLOB NOT NULL,
  updated_at TEXT NOT NULL
);
"""


def init_ranking_pool_schema(conn: sqlite3.Connection) -> None:
    """建统一排序池表（幂等）。"""
    conn.executescript(_SCREEN_RANKING_DDL)
    conn.commit()


def save_ranking_pool(conn: sqlite3.Connection, pool_key: str,
                      payload: Dict[str, Any], commit: bool = True) -> int:
    """保存一份排序池快照（zlib JSON BLOB），返回压缩后字节数。"""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    blob = zlib.compress(raw, 1)
    conn.execute(
        "INSERT OR REPLACE INTO screen_ranking_pool (pool_key, payload, updated_at) "
        "VALUES (?,?,?)",
        (str(pool_key), sqlite3.Binary(blob), _now_iso()))
    if commit:
        conn.commit()
    return len(blob)


def load_ranking_pool(conn: sqlite3.Connection, pool_key: str) -> Optional[Dict[str, Any]]:
    """读排序池快照；表缺失/无记录/损坏返回 None。"""
    try:
        row = conn.execute(
            "SELECT payload FROM screen_ranking_pool WHERE pool_key=?", (str(pool_key),)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        doc = json.loads(zlib.decompress(row["payload"]).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return doc if isinstance(doc, dict) else None


# ---------- 域五b：逐票选股快速缓存（screen_fast_result，2026-12-17 落库） ----------
# 目标：消掉 data/screen_fast_cache 的 3.4 万个小文件，把「快照 stat + 引擎版本」
# 命中的整票结果改为 sqlite BLOB；读路径仍先于快照读取，语义与文件版一致。
_SCREEN_FAST_DDL = """
CREATE TABLE IF NOT EXISTS screen_fast_result (
  fast_key TEXT PRIMARY KEY,
  payload BLOB NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sfr_created ON screen_fast_result (created_at);
"""


def init_screen_fast_schema(conn: sqlite3.Connection) -> None:
    """只建 screen_fast_result 表（幂等）。"""
    conn.executescript(_SCREEN_FAST_DDL)
    conn.commit()


def save_screen_fast_batch(conn: sqlite3.Connection,
                           items: Sequence[Tuple[str, Dict[str, Any], str]]) -> int:
    """批量写逐票快速缓存；items 为 (fast_key, payload, created_at)。返回写入条数。"""
    if not items:
        return 0
    rows = []
    for key, payload, created_at in items:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        rows.append((str(key), sqlite3.Binary(zlib.compress(raw, 1)), str(created_at)))
    conn.executemany(
        "INSERT OR REPLACE INTO screen_fast_result (fast_key, payload, created_at) VALUES (?,?,?)",
        rows)
    conn.commit()
    return len(rows)


def load_screen_fast(conn: sqlite3.Connection, fast_key: str) -> Optional[Dict[str, Any]]:
    """按 fast_key 读逐票快速缓存；表缺失/损坏返回 None。"""
    try:
        row = conn.execute(
            "SELECT payload FROM screen_fast_result WHERE fast_key=?",
            (str(fast_key),)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        doc = json.loads(zlib.decompress(row["payload"]).decode("utf-8"))
    except Exception:  # noqa: BLE001 - 坏行按未命中
        return None
    return doc if isinstance(doc, dict) else None


def prune_screen_fast(conn: sqlite3.Connection, keep_days: int = 3) -> int:
    """按 created_at 清理超过 keep_days 的快速缓存，返回删除行数。"""
    if keep_days < 1:
        keep_days = 1
    cutoff = (_dt.datetime.now() - _dt.timedelta(days=keep_days)).isoformat(timespec="seconds")
    try:
        cur = conn.execute(
            "DELETE FROM screen_fast_result WHERE created_at < ?", (cutoff,))
        conn.commit()
        return cur.rowcount
    except sqlite3.Error:
        return 0


# ---------- 域六：结构层结果缓存（analysis_result） ----------
# 2026-12-14 用户裁定：结构层独立请求（详情页 /api/structure、/api/quote 的 analyze 与
# 共振页 /api/resonance 的结果缓存 analysis_cache）也纳入数据库。
# 通用 key → zlib(compact JSON) 表：result_cache 的缓存键与 engine.analyze 的键共用本表。
_ANALYSIS_RESULT_DDL = """
CREATE TABLE IF NOT EXISTS analysis_result (
  result_key TEXT PRIMARY KEY,
  kind TEXT NOT NULL DEFAULT '',
  code TEXT NOT NULL DEFAULT '',
  tf TEXT NOT NULL DEFAULT '',
  asof TEXT NOT NULL DEFAULT '',
  engine_ver TEXT NOT NULL DEFAULT '',
  payload BLOB NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ar_created ON analysis_result (created_at);
"""


def init_analysis_result_schema(conn: sqlite3.Connection) -> None:
    """只建 analysis_result 表（幂等）。"""
    conn.executescript(_ANALYSIS_RESULT_DDL)
    conn.commit()


def save_analysis_result(conn: sqlite3.Connection, result_key: str,
                         payload: Dict[str, Any], *, kind: str = "",
                         code: str = "", tf: str = "", asof: str = "",
                         engine_ver: str = "") -> int:
    """写一条结构层结果缓存（zlib 压缩 BLOB）。返回压缩后字节数。"""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    blob = zlib.compress(raw, 1)
    conn.execute(
        "INSERT OR REPLACE INTO analysis_result "
        "(result_key, kind, code, tf, asof, engine_ver, payload, created_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (str(result_key), str(kind or ""), str(code or ""), str(tf or ""),
         str(asof or ""), str(engine_ver or ""), sqlite3.Binary(blob), _now_iso()))
    conn.commit()
    return len(blob)


def load_analysis_result(conn: sqlite3.Connection,
                         result_key: str) -> Optional[Dict[str, Any]]:
    """按 key 读结构层结果缓存；表缺失/损坏返回 None（按未命中处理）。"""
    try:
        row = conn.execute(
            "SELECT payload FROM analysis_result WHERE result_key=?",
            (str(result_key),)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        doc = json.loads(zlib.decompress(row["payload"]).decode("utf-8"))
    except Exception:  # noqa: BLE001 - 坏行按未命中
        return None
    return doc if isinstance(doc, dict) else None


def prune_analysis_results(conn: sqlite3.Connection, keep: int = 40000) -> int:
    """按创建时间保留最近 keep 条结构层结果缓存，删除更早的行。返回删除条数。"""
    if keep < 1:
        keep = 1
    try:
        rows = conn.execute(
            "SELECT result_key FROM analysis_result ORDER BY created_at DESC").fetchall()
    except sqlite3.Error:
        return 0
    drop = [r[0] for r in rows[keep:]]
    if not drop:
        return 0
    total = 0
    for i in range(0, len(drop), 500):
        part = drop[i:i + 500]
        cur = conn.execute(
            "DELETE FROM analysis_result WHERE result_key IN (%s)"
            % ",".join("?" * len(part)), part)
        total += cur.rowcount
    conn.commit()
    return total


# ---------- 域四：K 线列存（一票一行压缩 blob，P4） ----------
# 动机：data/screen_cache 5110 个 JSON / 1552MB，单票读+解析 12.2ms。
# 实测（150 票 / 74.4 万行）：一票一行 blob 原始 37B/行，zlib 后 17.4B/行（比 47%），
# 全量外推约 0.42GB（-73%）；单票解包 2.31ms（比 JSON 快 5 倍）。
# 编码无损：价格 ×100 整数（全库实测最多 2 位小数），v/a 用 float64 原值，
# 另存 null/nan 两套位图，解码后与 JSON 逐字段相同（含 None 与 NaN 的区别）。
# 独立 data/kline.db，不与 market.db 抢锁；本期只建库，不改任何现有读写路径。
KLINE_DB_PATH = DATA_DIR / "kline.db"
KLINE_CODEC_VERSION = 1
KLINE_ZLIB_LEVEL = 1     # 实测 level1 比 level6 快 4.5x、体积仅 +2%
PRICE_SCALE = 100
_NULL_BITS = ("o", "h", "l", "c", "v", "a", "t")
_NAN = float("nan")
# numpy 惰性加载（首次打包时初始化；缺失则走纯 Python 回退）
_NP: Any = None
_NP_TRIED = False
# 日期整数 → "YYYY-MM-DD" 全局缓存：全库只有数千个不同交易日，
# 解码时避免逐行做字符串格式化（实测占总解码开销约 1/3）。
_DATE_STR_CACHE: Dict[int, str] = {}

_KLINE_DDL = """
CREATE TABLE IF NOT EXISTS kline (
  code TEXT PRIMARY KEY,
  last_d INTEGER NOT NULL,
  n INTEGER NOT NULL,
  raw_n INTEGER NOT NULL,
  codec INTEGER NOT NULL,
  updated_at TEXT NOT NULL,
  z BLOB NOT NULL
);
"""


def kline_connect(path: str | os.PathLike | None = None,
                  read_only: bool = False) -> sqlite3.Connection:
    """K 线库连接。DELETE journal（同 market.db 的 Windows 杀软规避策略）。"""
    p = str(path or KLINE_DB_PATH).replace(os.sep, "/")
    if read_only:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5,
                               check_same_thread=False)
    else:
        conn = sqlite3.connect(p, timeout=5, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        Path(path or KLINE_DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn.row_factory = sqlite3.Row
    return conn


def init_kline_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_KLINE_DDL)
    conn.commit()


def _is_null(x: Any) -> bool:
    return x is None or (isinstance(x, float) and math.isnan(x))


def _numpy():
    """按需加载 numpy（不装也能跑纯 Python 回退）。"""
    global _NP, _NP_TRIED
    if not _NP_TRIED:
        _NP_TRIED = True
        try:
            import numpy as _m
            _NP = _m
        except Exception:  # noqa: BLE001 - 缺 numpy 走纯 Python 打包
            _NP = None
    return _NP


def pack_kline_rows(rows: List[Dict[str, Any]]) -> bytes:
    """rows → 一票一个二进制块（有 numpy 走向量化，字节与纯 Python 版完全一致）。

    布局：d:int32[n] | o,h,l,c:int32[n](×100) | v,a:float64[n] | t:int8[n]
         | null:uint8[n] | nan:uint8[n]
    null/nan 位图按 _NULL_BITS 顺序逐位对应，保证 None 与 NaN 可区分。
    """
    np = _numpy()
    if np is not None:
        try:
            return _pack_kline_rows_np(rows, np)
        except Exception:  # noqa: BLE001 - 向量化异常时回退，保证写入不中断
            pass
    return _pack_kline_rows_py(rows)


def _pack_kline_rows_np(rows: List[Dict[str, Any]], np) -> bytes:
    """numpy 版打包：实测比纯 Python 快 3x（25.9→8.6 ms/票），字节完全一致。"""
    n = len(rows)
    ds = np.fromiter((int(str(r.get("d")).replace("-", "")) for r in rows),
                     dtype=np.int32, count=n)
    null = np.zeros(n, dtype=np.uint8)
    nan = np.zeros(n, dtype=np.uint8)
    parts = [ds.tobytes()]
    for bit, k in enumerate(_NULL_BITS):
        col = [r.get(k) for r in rows]
        if k == "t":
            tcol = np.array([-1 if x is None else int(str(x)) for x in col],
                            dtype=np.int8)
            if None in col:
                nz = np.fromiter((1 if x is None else 0 for x in col),
                                 dtype=np.uint8, count=n)
                null |= nz << np.uint8(bit)
            parts.append(tcol.tobytes())
            continue
        arr = np.array(col, dtype=np.float64)     # None 自动转 nan
        nm = np.isnan(arr)
        if None in col:
            nz = np.fromiter((1 if x is None else 0 for x in col),
                             dtype=np.uint8, count=n)
            null |= nz << np.uint8(bit)
            nan |= (nm & (nz == 0)).astype(np.uint8) << np.uint8(bit)
        elif nm.any():
            nan |= nm.astype(np.uint8) << np.uint8(bit)
        if bit < 4:
            parts.append(np.where(nm, 0, np.rint(arr * PRICE_SCALE))
                         .astype(np.int32).tobytes())
        else:
            parts.append(np.where(nm, 0.0, arr).astype(np.float64).tobytes())
    parts.append(null.tobytes())
    parts.append(nan.tobytes())
    return b"".join(parts)


def _pack_kline_rows_py(rows: List[Dict[str, Any]]) -> bytes:
    n = len(rows)
    ds = [int(str(r.get("d")).replace("-", "")) for r in rows]
    null = bytearray(n)
    nan = bytearray(n)
    for i, r in enumerate(rows):
        for bit, k in enumerate(_NULL_BITS):
            v = r.get(k)
            if v is None:
                null[i] |= (1 << bit)
            elif isinstance(v, float) and math.isnan(v):
                nan[i] |= (1 << bit)
    body = bytearray()
    body += struct.pack("<%di" % n, *ds)
    for k in ("o", "h", "l", "c"):
        body += struct.pack("<%di" % n, *[
            0 if _is_null(r.get(k)) else int(round(float(r[k]) * PRICE_SCALE))
            for r in rows])
    for k in ("v", "a"):
        body += struct.pack("<%dd" % n, *[
            0.0 if _is_null(r.get(k)) else float(r[k]) for r in rows])
    body += struct.pack("<%db" % n, *[
        -1 if _is_null(r.get("t")) else int(str(r["t"])) for r in rows])
    body += bytes(null)
    body += bytes(nan)
    return bytes(body)


def unpack_kline_blob(blob: bytes, n: int) -> List[Dict[str, Any]]:
    """二进制块 → rows（与 screen_cache 的 rows 同形状，d/t 还原为字符串/原类型）。

    性能要点：日期字符串按「交易日整数」全局缓存（全库仅数千个不同值），
    `t` 只有 0/1 两态，均走查表；字段判定内联，避免逐字段函数调用。
    """
    off = 0
    ds = struct.unpack_from("<%di" % n, blob, off); off += 4 * n
    o = struct.unpack_from("<%di" % n, blob, off); off += 4 * n
    h = struct.unpack_from("<%di" % n, blob, off); off += 4 * n
    lo = struct.unpack_from("<%di" % n, blob, off); off += 4 * n
    c = struct.unpack_from("<%di" % n, blob, off); off += 4 * n
    v = struct.unpack_from("<%dd" % n, blob, off); off += 8 * n
    a = struct.unpack_from("<%dd" % n, blob, off); off += 8 * n
    tt = struct.unpack_from("<%db" % n, blob, off); off += n
    null = blob[off:off + n]; off += n
    nan = blob[off:off + n]

    dcache = _DATE_STR_CACHE
    out: List[Dict[str, Any]] = []
    ap = out.append
    for i in range(n):
        m = null[i]
        q = nan[i]
        di = ds[i]
        dsr = dcache.get(di)
        if dsr is None:
            dsr = "%04d-%02d-%02d" % (di // 10000, di // 100 % 100, di % 100)
            dcache[di] = dsr
        if m & 1:
            oo = None
        elif q & 1:
            oo = _NAN
        else:
            oo = o[i] / PRICE_SCALE
        if m & 2:
            hh = None
        elif q & 2:
            hh = _NAN
        else:
            hh = h[i] / PRICE_SCALE
        if m & 4:
            ll = None
        elif q & 4:
            ll = _NAN
        else:
            ll = lo[i] / PRICE_SCALE
        if m & 8:
            cc = None
        elif q & 8:
            cc = _NAN
        else:
            cc = c[i] / PRICE_SCALE
        ap({"d": dsr,
            "o": oo, "h": hh, "l": ll, "c": cc,
            "v": None if m & 16 else (_NAN if q & 16 else v[i]),
            "a": None if m & 32 else (_NAN if q & 32 else a[i]),
            "t": None if m & 64 else ("1" if tt[i] == 1 else "0")})
    return out


def save_kline(conn: sqlite3.Connection, code: str, rows: List[Dict[str, Any]],
               *, now: Optional[str] = None, commit: bool = True) -> int:
    """整票覆盖写（一票一行）。返回写入行数。"""
    n = len(rows)
    if n == 0:
        return 0
    raw = pack_kline_rows(rows)
    z = zlib.compress(raw, KLINE_ZLIB_LEVEL)
    last_d = int(str(rows[-1].get("d")).replace("-", ""))
    conn.execute(
        "INSERT OR REPLACE INTO kline (code,last_d,n,raw_n,codec,updated_at,z) "
        "VALUES (?,?,?,?,?,?,?)",
        (str(code), last_d, n, len(raw), KLINE_CODEC_VERSION,
         now or _now_iso(), z))
    if commit:
        conn.commit()
    return n


def load_kline(conn: sqlite3.Connection,
               code: str) -> Optional[List[Dict[str, Any]]]:
    """读整票 K 线；无记录 / 版本不符 / 解压失败一律返回 None（按未命中处理）。"""
    row = conn.execute("SELECT n, codec, z FROM kline WHERE code = ?",
                       (str(code),)).fetchone()
    if row is None or int(row["codec"]) != KLINE_CODEC_VERSION:
        return None
    try:
        raw = zlib.decompress(row["z"])
    except (zlib.error, TypeError):
        return None
    return unpack_kline_blob(raw, int(row["n"]))


def init_struct_bundle_schema(conn: sqlite3.Connection) -> None:
    """建四池结构 bundle 表（幂等，不触碰既有数据）。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS struct_bundle (
            engine_ver TEXT NOT NULL,
            code TEXT NOT NULL,
            payload BLOB NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (engine_ver, code)
        );
        """
    )
    conn.commit()


def save_struct_bundle(conn: sqlite3.Connection, engine_ver: str, code: str,
                       payload: Dict[str, Any], updated_at: Optional[str] = None,
                       commit: bool = True) -> None:
    """保存一票四池结构 bundle（zlib JSON BLOB）。"""
    raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    blob = zlib.compress(raw, 6)
    stamp = updated_at or str(payload.get("written_at") or _now_iso())
    conn.execute(
        "INSERT OR REPLACE INTO struct_bundle(engine_ver, code, payload, updated_at) "
        "VALUES(?, ?, ?, ?)",
        (str(engine_ver), str(code), sqlite3.Binary(blob), stamp),
    )
    if commit:
        conn.commit()


def load_struct_bundle(conn: sqlite3.Connection, engine_ver: str,
                       code: str) -> Optional[Dict[str, Any]]:
    """读一票四池结构 bundle；无记录/解码失败返回 None。"""
    row = conn.execute(
        "SELECT payload FROM struct_bundle WHERE engine_ver = ? AND code = ?",
        (str(engine_ver), str(code)),
    ).fetchone()
    if row is None:
        return None
    try:
        obj = json.loads(zlib.decompress(row["payload"]).decode("utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001
        return None


def get_kline_meta(conn: sqlite3.Connection, code: str) -> Optional[Dict[str, Any]]:
    """读一票 K 线元信息（不降压整块）；无记录/版本不符返回 None。"""
    row = conn.execute(
        "SELECT last_d, n, raw_n, codec, updated_at FROM kline WHERE code = ?",
        (str(code),)).fetchone()
    if row is None or int(row["codec"]) != KLINE_CODEC_VERSION:
        return None
    ld = str(int(row["last_d"]))
    last_date = f"{ld[:4]}-{ld[4:6]}-{ld[6:8]}" if len(ld) == 8 else ""
    return {
        "last_date": last_date,
        "n": int(row["n"]),
        "raw_n": int(row["raw_n"]),
        "updated_at": str(row["updated_at"]),
    }


def load_kline_meta_map(conn: sqlite3.Connection,
                        codes: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """批量读多票元信息（不减压整块），返回 {code: {last_date, n, raw_n, updated_at}}。

    与逐票 get_kline_meta 同口径；单条 SQL 分块 IN 查询，供更新趟跳过判定用。
    """
    out: Dict[str, Dict[str, Any]] = {}
    uniq = [str(c) for c in dict.fromkeys(codes)]
    step = 500
    for i in range(0, len(uniq), step):
        part = uniq[i:i + step]
        try:
            rows = conn.execute(
                "SELECT code, last_d, n, raw_n, codec, updated_at FROM kline WHERE code IN (%s)"
                % ",".join("?" * len(part)), part).fetchall()
        except sqlite3.Error:
            continue
        for row in rows:
            if int(row["codec"]) != KLINE_CODEC_VERSION:
                continue
            ld = str(int(row["last_d"]))
            last_date = f"{ld[:4]}-{ld[4:6]}-{ld[6:8]}" if len(ld) == 8 else ""
            out[str(row["code"])] = {
                "last_date": last_date,
                "n": int(row["n"]),
                "raw_n": int(row["raw_n"]),
                "updated_at": str(row["updated_at"]),
            }
    return out


def _kline_segment_slices(blob: bytes, n: int) -> Optional[List[bytes]]:
    """按打包布局切出各列字节段；长度不符返回 None。"""
    sizes = (4 * n, 4 * n, 4 * n, 4 * n, 4 * n, 8 * n, 8 * n, n, n, n)
    if len(blob) != sum(sizes):
        return None
    out: List[bytes] = []
    off = 0
    for sz in sizes:
        out.append(blob[off:off + sz])
        off += sz
    return out


def append_kline_rows(conn: sqlite3.Connection, code: str,
                      new_rows: List[Dict[str, Any]], *,
                      now: Optional[str] = None, commit: bool = True) -> int:
    """在既有 kline 行尾追加新 bar（列段拼接，不整票解包/重打包）。

    返回追加后的总根数；任一前提不满足返回 0（调用方回落整票 save_kline）：
      - 旧行不存在 / codec 不符 / 解压失败；
      - new_rows 为空或首日 <= 旧末日（非严格追加）；
      - 旧块含 t=0 或空值行（保持 _write_cache 过滤口径，交回慢路径处理）；
      - 列段长度与 n 不符。
    字节等价于 save_kline(conn, code, old_rows + new_rows)。
    """
    if not new_rows:
        return 0
    row = conn.execute(
        "SELECT n, codec, z, last_d FROM kline WHERE code = ?", (str(code),)).fetchone()
    if row is None or int(row["codec"]) != KLINE_CODEC_VERSION:
        return 0
    n_old = int(row["n"])
    try:
        first_new = int(str(new_rows[0].get("d")).replace("-", ""))
        last_new = int(str(new_rows[-1].get("d")).replace("-", ""))
    except (TypeError, ValueError):
        return 0
    if first_new <= int(row["last_d"]):
        return 0
    if any("_fb" in r for r in new_rows):
        return 0
    try:
        old_blob = zlib.decompress(row["z"])
    except (zlib.error, TypeError):
        return 0
    old_segs = _kline_segment_slices(old_blob, n_old)
    if old_segs is None:
        return 0
    # 旧块 t 列只允许 1（无停牌/空值），否则交回 _write_cache 慢路径做过滤
    t_seg = old_segs[7]
    if t_seg.count(b"\x01") != len(t_seg):
        return 0
    new_blob = pack_kline_rows(new_rows)
    new_segs = _kline_segment_slices(new_blob, len(new_rows))
    if new_segs is None:
        return 0
    merged = b"".join(a + b for a, b in zip(old_segs, new_segs))
    n_new = n_old + len(new_rows)
    z = zlib.compress(merged, KLINE_ZLIB_LEVEL)
    conn.execute(
        "UPDATE kline SET last_d=?, n=?, raw_n=?, updated_at=?, z=? WHERE code=?",
        (last_new, n_new, len(merged), now or _now_iso(), z, str(code)))
    if commit:
        conn.commit()
    return n_new


def ingest_kline_from_screen_cache(conn: sqlite3.Connection,
                                   *, limit: Optional[int] = None,
                                   codes: Optional[Sequence[str]] = None,
                                   batch: int = 500) -> Dict[str, Any]:
    """把 data/screen_cache/*.json 的 rows 批量导入 kline 表（可重入、幂等）。

    文件名 sh_600000.json → code sh.600000（与 screener 的 _cache_key 同形）。
    """
    import time as _time
    src = DATA_DIR / "screen_cache"
    files = sorted(src.glob("*.json"))
    if codes:
        want = {c.replace(".", "_") for c in codes}
        files = [p for p in files if p.stem in want]
    if limit:
        files = files[:limit]
    started = _time.time()
    done = skipped = rows_total = 0
    for i, p in enumerate(files, 1):
        code = p.stem.replace("_", ".", 1)
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            skipped += 1
            continue
        rows = payload.get("rows") or []
        if not rows:
            skipped += 1
            continue
        rows_total += save_kline(conn, code, rows, commit=False,
                                 now=str(payload.get("updated_at") or _now_iso()))
        done += 1
        if i % batch == 0:
            conn.commit()
    conn.commit()
    return {"files": len(files), "ingested": done, "skipped": skipped,
            "rows": rows_total,
            "elapsed_s": round(_time.time() - started, 2),
            "db_mb": round(Path(KLINE_DB_PATH).stat().st_size / 1048576, 1)
            if Path(KLINE_DB_PATH).exists() else 0.0}


def verify_kline(conn: sqlite3.Connection, *, sample: int = 20) -> Dict[str, Any]:
    """对拍：抽样逐行比对 kline 表与 screen_cache JSON（字段级，含 None/NaN）。"""
    src = DATA_DIR / "screen_cache"
    files = sorted(src.glob("*.json"))[:sample]
    checks: List[Dict[str, Any]] = []
    for p in files:
        code = p.stem.replace("_", ".", 1)
        try:
            want_rows = (json.loads(p.read_text(encoding="utf-8")).get("rows") or [])
        except (OSError, ValueError):
            checks.append({"code": code, "ok": False, "reason": "json_unreadable"})
            continue
        got_rows = load_kline(conn, code)
        if got_rows is None:
            checks.append({"code": code, "ok": False, "reason": "db_missing"})
            continue
        if len(got_rows) != len(want_rows):
            checks.append({"code": code, "ok": False,
                           "reason": "rows %d!=%d" % (len(got_rows), len(want_rows))})
            continue
        bad = None
        for j, (gr, wr) in enumerate(zip(got_rows, want_rows)):
            for k in ("d", "o", "h", "l", "c", "v", "a", "t"):
                x, y = wr.get(k), gr.get(k)
                if _is_null(x) and _is_null(y):
                    if (isinstance(x, float) != isinstance(y, float)):
                        bad = "row%d %s nan/null 混淆" % (j, k); break
                    continue
                if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                    if abs(float(x) - float(y)) > 1e-9:
                        bad = "row%d %s %r!=%r" % (j, k, x, y); break
                elif x != y:
                    bad = "row%d %s %r!=%r" % (j, k, x, y); break
            if bad:
                break
        checks.append({"code": code, "ok": bad is None, "reason": bad or ""})
    return {"checked": len(files), "pass": sum(1 for c in checks if c["ok"]),
            "all_ok": all(c["ok"] for c in checks), "checks": checks}




# ---------- 域七：板块成分（universe_raw / board_member，方案 A 20261217） ----------
_UNIVERSE_DDL = """
CREATE TABLE IF NOT EXISTS universe_raw (
  kind TEXT NOT NULL,
  trade_date TEXT NOT NULL,
  payload BLOB NOT NULL,
  fetched_at TEXT NOT NULL,
  PRIMARY KEY (kind, trade_date)
);
CREATE TABLE IF NOT EXISTS board_member (
  board TEXT NOT NULL,
  snapshot_date TEXT NOT NULL,
  code TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  PRIMARY KEY (board, snapshot_date, code)
);
CREATE INDEX IF NOT EXISTS ix_bm_board_date ON board_member (board, snapshot_date);
"""


def init_universe_schema(conn: sqlite3.Connection) -> None:
    """只建板块成分相关表（幂等）。"""
    conn.executescript(_UNIVERSE_DDL)
    conn.commit()


def save_universe_raw(conn: sqlite3.Connection, kind: str, trade_date: str,
                      payload: Dict[str, Any], fetched_at: Optional[str] = None) -> int:
    """写一份原始清单（zlib 压缩 JSON BLOB），返回压缩后字节数。"""
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    blob = zlib.compress(raw, 1)
    conn.execute(
        "INSERT OR REPLACE INTO universe_raw (kind, trade_date, payload, fetched_at) "
        "VALUES (?,?,?,?)",
        (str(kind), str(trade_date), sqlite3.Binary(blob), fetched_at or _now_iso()))
    conn.commit()
    return len(blob)


def load_universe_raw(conn: sqlite3.Connection, kind: str, trade_date: str) -> Optional[Dict[str, Any]]:
    try:
        row = conn.execute(
            "SELECT payload FROM universe_raw WHERE kind=? AND trade_date=?",
            (str(kind), str(trade_date))).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        doc = json.loads(zlib.decompress(row["payload"]).decode("utf-8"))
    except Exception:  # noqa: BLE001 - 坏行按未命中
        return None
    return doc if isinstance(doc, dict) else None


def load_latest_universe_raw(conn: sqlite3.Connection, kind: str,
                             max_date: Optional[str] = None) -> Optional[Tuple[str, Dict[str, Any]]]:
    try:
        if max_date:
            row = conn.execute(
                "SELECT trade_date, payload FROM universe_raw "
                "WHERE kind=? AND trade_date<=? ORDER BY trade_date DESC LIMIT 1",
                (str(kind), str(max_date))).fetchone()
        else:
            row = conn.execute(
                "SELECT trade_date, payload FROM universe_raw "
                "WHERE kind=? ORDER BY trade_date DESC LIMIT 1",
                (str(kind),)).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        doc = json.loads(zlib.decompress(row["payload"]).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(doc, dict):
        return None
    return str(row["trade_date"]), doc


def save_board_member(conn: sqlite3.Connection, board: str, snapshot_date: str,
                      codes: Sequence[str], names: Optional[Dict[str, str]] = None,
                      created_at: Optional[str] = None) -> int:
    """整板块替换某快照日的成员（先删同日旧行，再批量插入）。"""
    if not codes:
        return 0
    ts = created_at or _now_iso()
    nm = names or {}
    conn.execute("DELETE FROM board_member WHERE board=? AND snapshot_date=?",
                 (str(board), str(snapshot_date)))
    conn.executemany(
        "INSERT OR REPLACE INTO board_member (board, snapshot_date, code, name, created_at) "
        "VALUES (?,?,?,?,?)",
        [(str(board), str(snapshot_date), str(c), str(nm.get(c, "")), ts) for c in codes])
    conn.commit()
    return len(codes)


def load_latest_board_member(conn: sqlite3.Connection, board: str,
                             max_date: Optional[str] = None) -> Optional[Tuple[str, List[Tuple[str, str]]]]:
    try:
        if max_date:
            row = conn.execute(
                "SELECT snapshot_date FROM board_member "
                "WHERE board=? AND snapshot_date<=? ORDER BY snapshot_date DESC LIMIT 1",
                (str(board), str(max_date))).fetchone()
        else:
            row = conn.execute(
                "SELECT snapshot_date FROM board_member "
                "WHERE board=? ORDER BY snapshot_date DESC LIMIT 1",
                (str(board),)).fetchone()
        if row is None:
            return None
        snap = str(row["snapshot_date"])
        rows = conn.execute(
            "SELECT code, name FROM board_member WHERE board=? AND snapshot_date=? ORDER BY code",
            (str(board), snap)).fetchall()
    except sqlite3.Error:
        return None
    if not rows:
        return None
    return snap, [(str(r["code"]), str(r["name"] or "")) for r in rows]


def prune_universe(conn: sqlite3.Connection, keep: int = 30) -> int:
    """每个 kind / board 只保留最近 keep 个快照日，返回删除行数。"""
    if keep < 1:
        keep = 1
    dropped = 0
    try:
        for kind in ("all", "basic"):
            rows = conn.execute(
                "SELECT DISTINCT trade_date FROM universe_raw WHERE kind=? "
                "ORDER BY trade_date DESC", (str(kind),)).fetchall()
            old = [r[0] for r in rows[keep:]]
            if old:
                cur = conn.execute(
                    "DELETE FROM universe_raw WHERE kind=? AND trade_date IN (%s)"
                    % ",".join("?" * len(old)), [str(kind)] + old)
                dropped += cur.rowcount
        boards = [r[0] for r in conn.execute(
            "SELECT DISTINCT board FROM board_member").fetchall()]
        for b in boards:
            rows = conn.execute(
                "SELECT DISTINCT snapshot_date FROM board_member WHERE board=? "
                "ORDER BY snapshot_date DESC", (str(b),)).fetchall()
            old = [r[0] for r in rows[keep:]]
            if old:
                cur = conn.execute(
                    "DELETE FROM board_member WHERE board=? AND snapshot_date IN (%s)"
                    % ",".join("?" * len(old)), [str(b)] + old)
                dropped += cur.rowcount
        if dropped:
            conn.commit()
    except sqlite3.Error:
        return dropped
    return dropped


def _cmd_structure_capture(args) -> int:
    """跑一次 analyze 并落结构层快照（P1 验收用，独立于服务）。"""
    import sys
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    from src.chanlun_visual.engine import analyze

    conn = connect()
    try:
        init_schema(conn)
        raw = read_bars(conn, args.code, args.freq, args.adj, market=args.market)
        rows = [{"date": r["d"], "open": r["o"], "high": r["h"], "low": r["l"],
                 "close": r["c"], "volume": r["v"]} for r in raw
                if None not in (r["o"], r["h"], r["l"], r["c"])]
        res = analyze(rows, symbol=args.code, timeframe=args.freq, source="store_cli")
        layers = capture_layers(res)
        ver = register_engine(conn, note="structure-capture")
        n = save_structure(conn, code=args.code, freq=args.freq,
                           asof=res["meta"]["as_of"], engine_ver=ver, layers=layers)
        print(json.dumps({"code": args.code, "asof": res["meta"]["as_of"],
                          "engine_ver": ver, "layers": n,
                          "points": {k: len(v) if isinstance(v, list) else 1
                                     for k, v in layers.items()}},
                         ensure_ascii=False))
    finally:
        conn.close()
    return 0


def _cmd_structure_load(args) -> int:
    conn = connect(read_only=True)
    try:
        got = load_structure(conn, code=args.code, freq=args.freq, asof=args.asof,
                             engine_ver=args.ver, layer=args.layer)
        summary = {k: (len(v) if isinstance(v, list) else 1) for k, v in got.items()}
        print(json.dumps({"code": args.code, "asof": args.asof,
                          "layers": summary}, ensure_ascii=False))
    finally:
        conn.close()
    return 0


def _cmd_structure_diff(args) -> int:
    conn = connect(read_only=True)
    try:
        d = diff_structure(conn, code=args.code, asof=args.asof,
                           ver_a=args.ver_a, ver_b=args.ver_b, layer=args.layer,
                           freq=args.freq)
        if args.full:
            print(json.dumps(d, ensure_ascii=False, indent=2))
        else:
            print(json.dumps({"changed": len(d["changed"]), "same": len(d["same"]),
                              "a_only": len(d["a_only"]), "b_only": len(d["b_only"]),
                              "changed_items": d["changed"], "b_only_items": d["b_only"]},
                             ensure_ascii=False, indent=2))
    finally:
        conn.close()
    return 0


def _cmd_init(args) -> int:
    conn = connect()
    try:
        init_schema(conn)
        print("schema ok")
    finally:
        conn.close()
    return 0


def _cmd_sync(args) -> int:
    conn = connect()
    try:
        init_schema(conn)
        r = sync_bars_from_parquet(conn, market=args.market, freq=args.freq,
                                   limit=args.limit,
                                   codes=args.codes.split(",") if args.codes else None)
        print(json.dumps(r, ensure_ascii=False))
    finally:
        conn.close()
    return 0


def _cmd_verify(args) -> int:
    conn = connect(read_only=True)
    try:
        r = verify_bars(conn, market=args.market, sample=args.sample)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0 if r["match"] else 1
    finally:
        conn.close()


def _cmd_extent(args) -> int:
    conn = connect(read_only=True)
    try:
        print(bar_extent(conn, args.code, args.freq, args.adj, args.market))
    finally:
        conn.close()
    return 0


def _cmd_read(args) -> int:
    conn = connect(read_only=True)
    try:
        rows = read_bars(conn, args.code, args.freq, args.adj,
                         args.begin, args.end, args.market)
        print(json.dumps({"code": args.code, "rows": len(rows),
                          "head": rows[:2], "tail": rows[-2:]} if rows
                         else {"code": args.code, "rows": 0},
                         ensure_ascii=False))
    finally:
        conn.close()
    return 0


def _cmd_kline_ingest(args) -> int:
    conn = kline_connect()
    try:
        init_kline_schema(conn)
        r = ingest_kline_from_screen_cache(
            conn, limit=args.limit,
            codes=args.codes.split(",") if args.codes else None)
        print(json.dumps(r, ensure_ascii=False))
    finally:
        conn.close()
    return 0


def _cmd_kline_verify(args) -> int:
    conn = kline_connect(read_only=True)
    try:
        r = verify_kline(conn, sample=args.sample)
        out = {k: v for k, v in r.items() if k != "checks"}
        out["failed"] = [c for c in r["checks"] if not c["ok"]]
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if r["all_ok"] else 1
    finally:
        conn.close()


def _cmd_kline_stats(args) -> int:
    conn = kline_connect(read_only=True)
    try:
        row = conn.execute(
            "SELECT COUNT(1), SUM(n), SUM(raw_n), SUM(LENGTH(z)) FROM kline").fetchone()
        db_mb = (round(Path(KLINE_DB_PATH).stat().st_size / 1048576, 1)
                 if Path(KLINE_DB_PATH).exists() else 0.0)
        print(json.dumps({"codes": row[0] or 0, "rows": row[1] or 0,
                          "raw_mb": round((row[2] or 0) / 1048576, 1),
                          "blob_mb": round((row[3] or 0) / 1048576, 1),
                          "db_mb": db_mb}, ensure_ascii=False))
    finally:
        conn.close()
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m private_ext.store")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init"); p.set_defaults(fn=_cmd_init)
    p = sub.add_parser("sync")
    p.add_argument("--market", default="cn_a")
    p.add_argument("--freq", default="1d")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--codes", default=None)
    p.set_defaults(fn=_cmd_sync)
    p = sub.add_parser("verify")
    p.add_argument("--market", default="cn_a")
    p.add_argument("--sample", type=int, default=20)
    p.set_defaults(fn=_cmd_verify)
    p = sub.add_parser("extent")
    p.add_argument("--market", default="cn_a")
    p.add_argument("--code", required=True)
    p.add_argument("--freq", default="1d")
    p.add_argument("--adj", default="none")
    p.set_defaults(fn=_cmd_extent)
    p = sub.add_parser("read")
    p.add_argument("--market", default="cn_a")
    p.add_argument("--code", required=True)
    p.add_argument("--freq", default="1d")
    p.add_argument("--adj", default="none")
    p.add_argument("--begin", default=None)
    p.add_argument("--end", default=None)
    p.set_defaults(fn=_cmd_read)

    p = sub.add_parser("structure-capture")
    p.add_argument("--market", default="cn_a")
    p.add_argument("--code", required=True)
    p.add_argument("--freq", default="1d")
    p.add_argument("--adj", default="none")
    p.set_defaults(fn=_cmd_structure_capture)
    p = sub.add_parser("structure-load")
    p.add_argument("--code", required=True)
    p.add_argument("--freq", default="1d")
    p.add_argument("--asof", required=True)
    p.add_argument("--ver", default=None)
    p.add_argument("--layer", default=None)
    p.set_defaults(fn=_cmd_structure_load)
    p = sub.add_parser("structure-diff")
    p.add_argument("--code", required=True)
    p.add_argument("--freq", default="1d")
    p.add_argument("--asof", required=True)
    p.add_argument("--ver-a", dest="ver_a", required=True)
    p.add_argument("--ver-b", dest="ver_b", required=True)
    p.add_argument("--layer", default="bsp")
    p.add_argument("--full", action="store_true")
    p.set_defaults(fn=_cmd_structure_diff)

    p = sub.add_parser("kline-ingest")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--codes", default=None)
    p.set_defaults(fn=_cmd_kline_ingest)
    p = sub.add_parser("kline-verify")
    p.add_argument("--sample", type=int, default=20)
    p.set_defaults(fn=_cmd_kline_verify)
    p = sub.add_parser("kline-stats")
    p.set_defaults(fn=_cmd_kline_stats)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
