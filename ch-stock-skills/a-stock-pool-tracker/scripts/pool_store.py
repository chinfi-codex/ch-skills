#!/usr/bin/env python3
"""Persistence for pool_member / pool_daily / pool_event / pool_signal.

One active/watch row in pool_member is one *episode*.  candidate/rejected rows
are scan audit records and never count as formal pool membership.  The store
validates and persists; deterministic scores live in pool_rules.py and final
signal judgement remains an explicit review.
Schema mirror: scripts/_shared/init_alpha_data.sql §16.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
_BUNDLED_SHARED = SCRIPT_DIR / "_shared"
_DEV_SHARED = SCRIPT_DIR.parents[2] / "shared" / "data"
sys.path.insert(0, str(_BUNDLED_SHARED if _BUNDLED_SHARED.exists() else _DEV_SHARED))

from db_core import BACKEND, Backend, get_connection, placeholder, table_exists  # noqa: E402

STATUSES = ("active", "watch", "candidate", "removed", "rejected")
OPEN_STATUSES = ("active", "watch", "candidate")
SOURCES = ("auto", "manual")
EVENT_KINDS = ("entry", "relimit", "status", "signal", "news", "note")
RECOMMENDATION_STATUSES = ("pending", "recommended", "watch", "rejected", "unrecorded")
SIGNAL_QUALITIES = ("高", "中", "低", "待确认")

_TS = "TIMESTAMPTZ NOT NULL DEFAULT NOW()" if BACKEND == Backend.POSTGRESQL else "TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP"
_DATE = "DATE" if BACKEND == Backend.POSTGRESQL else "TEXT"
_NUM = "DOUBLE PRECISION" if BACKEND == Backend.POSTGRESQL else "REAL"
_ID = "BIGSERIAL PRIMARY KEY" if BACKEND == Backend.POSTGRESQL else "INTEGER PRIMARY KEY AUTOINCREMENT"

SCHEMA = [
    f"""
    CREATE TABLE IF NOT EXISTS pool_member (
        ts_code           TEXT NOT NULL,
        entry_date        {_DATE} NOT NULL,
        name              TEXT,
        source            TEXT NOT NULL DEFAULT 'auto',
        status            TEXT NOT NULL DEFAULT 'active',
        limit_price       {_NUM},
        entry_low         {_NUM},
        launch_price      {_NUM},
        entry_amount      {_NUM},
        entry_turnover    {_NUM},
        entry_gain_5d     {_NUM},
        entry_sentiment   {_NUM},
        entry_adj_factor  {_NUM},
        first_limit_time  TEXT,
        reason            TEXT,
        theme_id          TEXT,
        theme_name        TEXT,
        watch_since       {_DATE},
        suggest_remove    INTEGER NOT NULL DEFAULT 0,
        removed_date      {_DATE},
        removed_reason    TEXT,
        created_at        {_TS},
        updated_at        {_TS},
        PRIMARY KEY (ts_code, entry_date)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_pool_member_status ON pool_member(status)",
    f"""
    CREATE TABLE IF NOT EXISTS pool_daily (
        ts_code      TEXT NOT NULL,
        entry_date   {_DATE} NOT NULL,
        trade_date   {_DATE} NOT NULL,
        status       TEXT NOT NULL,
        metrics      TEXT NOT NULL,
        exit_hits    TEXT,
        signals      TEXT,
        verdict      TEXT,
        note         TEXT,
        capacity_score {_NUM},
        capacity_rank INTEGER,
        created_at   {_TS},
        PRIMARY KEY (ts_code, entry_date, trade_date)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_pool_daily_date ON pool_daily(trade_date)",
    f"""
    CREATE TABLE IF NOT EXISTS pool_event (
        id           {_ID},
        ts_code      TEXT NOT NULL,
        entry_date   {_DATE} NOT NULL,
        event_date   {_DATE} NOT NULL,
        kind         TEXT NOT NULL,
        category     TEXT,
        title        TEXT NOT NULL,
        detail       TEXT,
        source       TEXT,
        url          TEXT,
        created_at   {_TS}
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_pool_event_stock ON pool_event(ts_code, entry_date, event_date)",
    f"""
    CREATE TABLE IF NOT EXISTS pool_signal (
        id                  {_ID},
        ts_code             TEXT NOT NULL,
        entry_date          {_DATE} NOT NULL,
        trade_date          {_DATE} NOT NULL,
        signal_type         TEXT NOT NULL,
        support_key         TEXT NOT NULL DEFAULT '',
        trigger_price       {_NUM},
        invalidation_price  {_NUM},
        fact                TEXT NOT NULL,
        setup_id            TEXT NOT NULL,
        formal_eligible     INTEGER NOT NULL DEFAULT 0,
        shadow_eligible     INTEGER NOT NULL DEFAULT 0,
        policy_status       TEXT NOT NULL,
        policy_reasons      TEXT NOT NULL,
        policy_facts        TEXT NOT NULL,
        quality             TEXT,
        recommendation_status TEXT NOT NULL DEFAULT 'pending',
        review_reason       TEXT,
        theme_id            TEXT,
        theme_state         TEXT,
        theme_asof          {_DATE},
        theme_stale_days    INTEGER,
        created_at          {_TS},
        reviewed_at         {"TIMESTAMPTZ" if BACKEND == Backend.POSTGRESQL else "TEXT"},
        UNIQUE (ts_code, entry_date, trade_date, signal_type, support_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_pool_signal_date ON pool_signal(trade_date, signal_type)",
    "CREATE INDEX IF NOT EXISTS idx_pool_signal_setup ON pool_signal(setup_id, trade_date)",
]


class PoolError(ValueError):
    pass


def _iso(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()[:10]
    raw = str(value)
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
    return raw[:10]


def _rows(conn: Any, sql: str, params: tuple = ()) -> list[dict]:
    cur = conn.cursor()
    cur.execute(sql, params)
    cols = [d[0] for d in cur.description]
    out = []
    for row in cur.fetchall():
        item = dict(zip(cols, row))
        for key in ("entry_date", "trade_date", "event_date", "watch_since", "removed_date", "theme_asof"):
            if key in item:
                item[key] = _iso(item[key])
        for key in ("metrics", "exit_hits", "signals", "policy_reasons", "policy_facts"):
            if isinstance(item.get(key), str):
                item[key] = json.loads(item[key])
        out.append(item)
    return out


def _exec(conn: Any, sql: str, params: tuple = ()) -> None:
    conn.cursor().execute(sql, params)


def ensure_schema() -> None:
    with get_connection() as conn:
        for stmt in SCHEMA:
            _exec(conn, stmt)
        # CREATE TABLE IF NOT EXISTS does not migrate an existing installation.
        additions = {
            "pool_member": {
                "entry_gain_5d": _NUM,
                "entry_sentiment": _NUM,
            },
            "pool_daily": {
                "capacity_score": _NUM,
                "capacity_rank": "INTEGER",
            },
        }
        for table, columns in additions.items():
            if BACKEND == Backend.POSTGRESQL:
                cur = conn.cursor()
                cur.execute("SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema=current_schema() AND table_name=%s", (table,))
                existing = {r[0] for r in cur.fetchall()}
            else:
                existing = {r[1] for r in conn.cursor().execute(f"PRAGMA table_info({table})").fetchall()}
            for name, data_type in columns.items():
                if name not in existing:
                    _exec(conn, f"ALTER TABLE {table} ADD COLUMN {name} {data_type}")


# --------------------------------------------------------------------------- #
# Members
# --------------------------------------------------------------------------- #
def list_members(statuses: tuple[str, ...] = ("active", "watch"), ts_code: Optional[str] = None) -> list[dict]:
    ph = placeholder()
    where, params = [], []
    if statuses:
        where.append(f"status IN ({', '.join([ph] * len(statuses))})")
        params.extend(statuses)
    if ts_code:
        where.append(f"ts_code = {ph}")
        params.append(ts_code)
    sql = "SELECT * FROM pool_member"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY entry_date, ts_code"
    with get_connection() as conn:
        return _rows(conn, sql, tuple(params))


def open_member(ts_code: str) -> Optional[dict]:
    """Latest active/watch episode, or a candidate awaiting capacity review."""
    rows = list_members(OPEN_STATUSES, ts_code)
    return rows[-1] if rows else None


def add_member(rec: dict) -> dict:
    if rec.get("source", "auto") not in SOURCES:
        raise PoolError(f"source 必须是 {SOURCES}")
    status = rec.get("status") or "active"
    if status not in STATUSES or status in ("removed", "rejected"):
        raise PoolError(f"新增状态只能是 active/watch/candidate，收到 {status}")
    if open_member(rec["ts_code"]):
        raise PoolError(f"{rec['ts_code']} 已有 active/watch/candidate 记录，不重复入池")
    cols = ["ts_code", "entry_date", "name", "source", "status", "limit_price", "entry_low",
            "launch_price", "entry_amount", "entry_turnover", "entry_gain_5d", "entry_sentiment",
            "entry_adj_factor", "first_limit_time", "reason", "theme_id", "theme_name"]
    values = [rec.get(c) for c in cols]
    values[cols.index("status")] = status
    values[cols.index("source")] = rec.get("source") or "auto"
    ph = placeholder()
    with get_connection() as conn:
        _exec(conn, f"INSERT INTO pool_member ({', '.join(cols)}) VALUES ({', '.join([ph] * len(cols))})",
              tuple(values))
    default_title = ("手动入池" if rec.get("source") == "manual"
                     else "规则候选" if status == "candidate" else "规则入池")
    add_event(rec["ts_code"], rec["entry_date"], rec["entry_date"], "entry",
              rec.get("entry_title") or default_title, detail=rec.get("reason"))
    return open_member(rec["ts_code"])


def update_member(ts_code: str, entry_date: str, **fields: Any) -> None:
    allowed = {"name", "status", "reason", "theme_id", "theme_name", "watch_since",
               "suggest_remove", "removed_date", "removed_reason"}
    bad = set(fields) - allowed
    if bad:
        raise PoolError(f"不可更新字段: {sorted(bad)}")
    if "status" in fields and fields["status"] not in STATUSES:
        raise PoolError(f"status 必须是 {STATUSES}")
    if not fields:
        return
    ph = placeholder()
    sets = ", ".join(f"{k} = {ph}" for k in fields) + ", updated_at = CURRENT_TIMESTAMP"
    with get_connection() as conn:
        _exec(conn, f"UPDATE pool_member SET {sets} WHERE ts_code = {ph} AND entry_date = {ph}",
              tuple(fields.values()) + (ts_code, entry_date))


def backfill_member_facts(ts_code: str, entry_date: str, gain_5d: Optional[float],
                          sentiment: Optional[float]) -> None:
    """Fill immutable entry facts only where the old schema left them empty."""
    ph = placeholder()
    with get_connection() as conn:
        _exec(conn, f"UPDATE pool_member SET entry_gain_5d = COALESCE(entry_gain_5d, {ph}), "
                    f"entry_sentiment = COALESCE(entry_sentiment, {ph}) "
                    f"WHERE ts_code = {ph} AND entry_date = {ph}",
              (gain_5d, sentiment, ts_code, entry_date))


def set_daily_capacity(ts_code: str, entry_date: str, trade_date: str,
                       score: float, rank: int, status: Optional[str] = None) -> None:
    ph = placeholder()
    with get_connection() as conn:
        if status:
            _exec(conn, f"UPDATE pool_daily SET capacity_score={ph}, capacity_rank={ph}, status={ph} "
                        f"WHERE ts_code={ph} AND entry_date={ph} AND trade_date={ph}",
                  (score, rank, status, ts_code, entry_date, trade_date))
        else:
            _exec(conn, f"UPDATE pool_daily SET capacity_score={ph}, capacity_rank={ph} "
                        f"WHERE ts_code={ph} AND entry_date={ph} AND trade_date={ph}",
                  (score, rank, ts_code, entry_date, trade_date))


# --------------------------------------------------------------------------- #
# Daily snapshots & events
# --------------------------------------------------------------------------- #
def upsert_daily(ts_code: str, entry_date: str, trade_date: str, status: str,
                 metrics: dict, exit_hits: list, signals: list) -> None:
    ph = placeholder()
    payload = (ts_code, entry_date, trade_date, status,
               json.dumps(metrics, ensure_ascii=False),
               json.dumps(exit_hits, ensure_ascii=False),
               json.dumps(signals, ensure_ascii=False))
    with get_connection() as conn:
        _exec(conn,
              f"INSERT INTO pool_daily (ts_code, entry_date, trade_date, status, metrics, exit_hits, signals) "
              f"VALUES ({', '.join([ph] * 7)}) "
              f"ON CONFLICT (ts_code, entry_date, trade_date) DO UPDATE SET status = EXCLUDED.status, "
              f"metrics = EXCLUDED.metrics, exit_hits = EXCLUDED.exit_hits, signals = EXCLUDED.signals",
              payload)


def set_verdict(ts_code: str, trade_date: str, verdict: str, note: Optional[str] = None) -> int:
    member = open_member(ts_code) or (list_members((), ts_code) or [None])[-1]
    if not member:
        raise PoolError(f"{ts_code} 不在池中")
    ph = placeholder()
    with get_connection() as conn:
        cur = conn.cursor()
        cur.execute(f"UPDATE pool_daily SET verdict = {ph}, note = {ph} "
                    f"WHERE ts_code = {ph} AND entry_date = {ph} AND trade_date = {ph}",
                    (verdict, note, ts_code, member["entry_date"], trade_date))
        return cur.rowcount


def daily_history(ts_code: str, entry_date: str, limit: int = 30) -> list[dict]:
    ph = placeholder()
    with get_connection() as conn:
        rows = _rows(conn, f"SELECT * FROM pool_daily WHERE ts_code = {ph} AND entry_date = {ph} "
                           f"ORDER BY trade_date DESC LIMIT {int(limit)}", (ts_code, entry_date))
    return list(reversed(rows))


def add_event(ts_code: str, entry_date: str, event_date: str, kind: str, title: str,
              detail: Optional[str] = None, category: Optional[str] = None,
              source: Optional[str] = None, url: Optional[str] = None) -> None:
    if kind not in EVENT_KINDS:
        raise PoolError(f"kind 必须是 {EVENT_KINDS}")
    ph = placeholder()
    with get_connection() as conn:
        # 同一天重跑不重复记事件
        if _rows(conn, f"SELECT 1 AS x FROM pool_event WHERE ts_code = {ph} AND entry_date = {ph} "
                       f"AND event_date = {ph} AND kind = {ph} AND title = {ph}",
                 (ts_code, entry_date, event_date, kind, title)):
            return
        _exec(conn,
              f"INSERT INTO pool_event (ts_code, entry_date, event_date, kind, category, title, detail, source, url) "
              f"VALUES ({', '.join([ph] * 9)})",
              (ts_code, entry_date, event_date, kind, category, title, detail, source, url))


def events(ts_code: str, entry_date: Optional[str] = None, since: Optional[str] = None) -> list[dict]:
    ph = placeholder()
    sql, params = f"SELECT * FROM pool_event WHERE ts_code = {ph}", [ts_code]
    if entry_date:
        sql += f" AND entry_date = {ph}"
        params.append(entry_date)
    if since:
        sql += f" AND event_date >= {ph}"
        params.append(since)
    with get_connection() as conn:
        return _rows(conn, sql + " ORDER BY event_date, id", tuple(params))


# --------------------------------------------------------------------------- #
# Structured signal audit
# --------------------------------------------------------------------------- #
def upsert_signal(member: dict, trade_date: str, signal: dict, policy: dict,
                  theme: Optional[dict], historical: bool = False) -> None:
    """Persist raw + policy facts while preserving an existing final review."""
    ph = placeholder()
    support_key = signal.get("support") or ""
    theme = theme or {}
    values = (
        member["ts_code"], member["entry_date"], trade_date, signal["type"], support_key,
        signal.get("trigger_price"), signal.get("invalidation_price"), signal["fact"],
        policy["setup_id"], int(bool(policy["formal_eligible"])), int(bool(policy["shadow_eligible"])),
        policy["policy_status"], json.dumps(policy["policy_reasons"], ensure_ascii=False),
        json.dumps(policy["policy_facts"], ensure_ascii=False), member.get("theme_id"),
        theme.get("state"), theme.get("asof"), theme.get("stale_days"),
    )
    with get_connection() as conn:
        found = _rows(conn, f"SELECT id FROM pool_signal WHERE ts_code={ph} AND entry_date={ph} "
                            f"AND trade_date={ph} AND signal_type={ph} AND support_key={ph}",
                      (member["ts_code"], member["entry_date"], trade_date, signal["type"], support_key))
        if found:
            _exec(conn, "UPDATE pool_signal SET trigger_price=%s, invalidation_price=%s, fact=%s, setup_id=%s, "
                        "formal_eligible=%s, shadow_eligible=%s, policy_status=%s, policy_reasons=%s, "
                        "policy_facts=%s, theme_id=%s, theme_state=%s, theme_asof=%s, theme_stale_days=%s "
                        "WHERE id=%s" if BACKEND == Backend.POSTGRESQL else
                        "UPDATE pool_signal SET trigger_price=?, invalidation_price=?, fact=?, setup_id=?, "
                        "formal_eligible=?, shadow_eligible=?, policy_status=?, policy_reasons=?, "
                        "policy_facts=?, theme_id=?, theme_state=?, theme_asof=?, theme_stale_days=? WHERE id=?",
                  values[5:] + (found[0]["id"],))
            return
        status = "unrecorded" if historical else "pending"
        _exec(conn, f"INSERT INTO pool_signal (ts_code,entry_date,trade_date,signal_type,support_key,"
                    f"trigger_price,invalidation_price,fact,setup_id,formal_eligible,shadow_eligible,"
                    f"policy_status,policy_reasons,policy_facts,theme_id,theme_state,theme_asof,theme_stale_days,"
                    f"recommendation_status) VALUES ({', '.join([ph] * 18)}, {ph})",
              values + (status,))


def list_signals(trade_date: Optional[str] = None, ts_code: Optional[str] = None,
                 entry_date: Optional[str] = None) -> list[dict]:
    ph = placeholder()
    sql = ("SELECT s.*, m.name, m.status AS member_status, m.theme_name FROM pool_signal s "
           "JOIN pool_member m ON m.ts_code=s.ts_code AND m.entry_date=s.entry_date")
    clauses, params = [], []
    if trade_date:
        clauses.append(f"s.trade_date={ph}")
        params.append(trade_date)
    if ts_code:
        clauses.append(f"s.ts_code={ph}")
        params.append(ts_code)
    if entry_date:
        clauses.append(f"s.entry_date={ph}")
        params.append(entry_date)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY s.trade_date, s.ts_code, s.signal_type, s.support_key"
    with get_connection() as conn:
        return _rows(conn, sql, tuple(params))


def review_signal(ts_code: str, trade_date: str, signal_type: str, quality: str,
                  recommendation_status: str, reason: str,
                  entry_date: Optional[str] = None, support_key: Optional[str] = None) -> dict:
    if quality not in SIGNAL_QUALITIES:
        raise PoolError(f"quality 必须是 {SIGNAL_QUALITIES}")
    if recommendation_status not in ("recommended", "watch", "rejected"):
        raise PoolError("最终裁决只能是 recommended / watch / rejected")
    if not reason.strip():
        raise PoolError("信号裁决必须写理由")
    ph = placeholder()
    where = f"ts_code={ph} AND trade_date={ph} AND signal_type={ph}"
    params: list[Any] = [ts_code, trade_date, signal_type]
    if entry_date:
        where += f" AND entry_date={ph}"
        params.append(entry_date)
    if support_key is not None:
        where += f" AND support_key={ph}"
        params.append(support_key)
    with get_connection() as conn:
        rows = _rows(conn, f"SELECT * FROM pool_signal WHERE {where} ORDER BY entry_date DESC", tuple(params))
        if len(rows) != 1:
            raise PoolError(f"信号匹配数为 {len(rows)}，请补 --entry-date 或 --support")
        row = rows[0]
        if recommendation_status == "recommended" and not row["formal_eligible"]:
            raise PoolError("该信号 formal_eligible=false，只能 watch/rejected，不能正式推荐")
        _exec(conn, f"UPDATE pool_signal SET quality={ph}, recommendation_status={ph}, review_reason={ph}, "
                    f"reviewed_at=CURRENT_TIMESTAMP WHERE id={ph}",
              (quality, recommendation_status, reason.strip(), row["id"]))
        updated = _rows(conn, f"SELECT * FROM pool_signal WHERE id={ph}", (row["id"],))
        return updated[0]


# --------------------------------------------------------------------------- #
# Theme context（a-stock-daily-market-sense 主线生命周期，只读）
# --------------------------------------------------------------------------- #
def theme_context(asof: str) -> dict:
    """Latest state *per theme* on/before asof, with an explicit freshness age."""
    from datetime import date

    with get_connection() as conn:
        if not (table_exists(conn, "theme_daily_state") and table_exists(conn, "theme_registry")):
            return {"available": False, "reason": "theme_daily_state 表不存在（daily-market-sense 未跑过主线生命周期）"}
        ph = placeholder()
        latest = _rows(conn, f"SELECT MAX(trade_date) AS d FROM theme_daily_state WHERE trade_date <= {ph}", (asof,))
        day = latest[0]["d"] if latest else None
        if not day:
            return {"available": False, "reason": f"{asof} 及之前没有主线生命周期记录"}
        day = _iso(day)
        rows = _rows(conn,
                     "SELECT s.theme_id, r.name, r.aliases, s.raw_theme_name, s.stars, s.state, s.state_prev, "
                     "s.position, s.crowding, s.members_sample, s.trade_date AS theme_asof "
                     "FROM theme_daily_state s JOIN theme_registry r ON r.theme_id=s.theme_id "
                     f"WHERE s.trade_date=(SELECT MAX(t.trade_date) FROM theme_daily_state t "
                     f"WHERE t.theme_id=s.theme_id AND t.trade_date<={ph}) "
                     "ORDER BY s.stars DESC, s.theme_id", (asof,))
        open_days = set()
        if table_exists(conn, "stock_trade_cal"):
            calendar_rows = _rows(conn, f"SELECT cal_date FROM stock_trade_cal WHERE is_open=1 AND cal_date<={ph}", (asof,))
            open_days = {_iso(r["cal_date"]) for r in calendar_rows}
    for row in rows:
        theme_day = _iso(row.pop("theme_asof"))
        if open_days:
            stale_days = sum(theme_day < d <= asof for d in open_days)
        else:
            stale_days = (date.fromisoformat(asof) - date.fromisoformat(theme_day)).days
        row.update(asof=theme_day, stale_days=stale_days,
                   stale=stale_days > 0, usable=stale_days <= 1)
        for key in ("aliases", "members_sample"):
            if isinstance(row.get(key), str):
                try:
                    row[key] = json.loads(row[key])
                except ValueError:
                    pass
    return {"available": True, "asof": day, "stale": day != asof, "themes": rows}
