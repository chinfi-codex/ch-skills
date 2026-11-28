#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
市场结构读数（ch-market-master 的"市场信号板的结构化底数"那只手）。

职责：把 dms（a-stock-daily-market-sense）已经算好、落在 PG 与脚本里的机判读数
原样取出来——趋势轴（六档态 + 五计数器）、极值与集中度原始值、宽度情绪、主线台账、
前瞻脉冲、涨停池。**不重算、不解读**：档位、星级、主线状态都是 dms 那边的模型
判的，这里只读。叙事性的判断（一句话盘面、档位裁决、主线结论）不归本脚本，
在 upstream_digest.py 里。

只读纪律：全程 SELECT，不调任何会写库的脚本。唯一调用的外部脚本是 dms 的
trend_state_card.py（纯读；六档趋势态不在 PG 里，只在它的输出里）。dms 另外三张卡
的脚本会顺带 upsert 当日行，所以不调——要那些分数就去读趋势复盘的正文。

口径提醒（写报告前必看）：
  - dms_* 表的 share / cr / dd 字段都是百分数单位：0.916 表示 0.916%，不要再乘 100。
  - 融资是 T-1：market_history 第 d 行描述的是前一交易日的杠杆，认 margin_data_date。
  - 主线状态由 dms 的模型判定、脚本只校验落库；本脚本不改台账。

用法：
  python3 scripts/market_state.py
  python3 scripts/market_state.py --asof 2026-11-27 --indent 2
  python3 scripts/market_state.py --no-trend-card      # 本机找不到 dms skill 时

环境变量：
  DMS_SKILL_DIR     a-stock-daily-market-sense 的目录（默认按同级目录与常见安装位自动找）
  ALPHA_PG_URL      PG 连接串；后端固定 postgresql

退出码：0 正常（允许单段降级）；2 参数错误；3 数据库不可达或后端不是 PostgreSQL。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

os.environ.setdefault("ALPHA_DB_BACKEND", "postgresql")

_SCRIPT_DIR = Path(__file__).resolve().parent
_BUNDLED_SHARED = _SCRIPT_DIR / "_shared"


def _dev_shared() -> Path:
    for parent in _SCRIPT_DIR.parents:
        if (parent / "skill-sync.yaml").exists():
            return parent / "shared" / "data"
    return _SCRIPT_DIR.parents[1] / "shared" / "data"


sys.path.insert(0, str(_BUNDLED_SHARED if _BUNDLED_SHARED.exists() else _dev_shared()))
try:
    from db_core import get_connection  # noqa: E402
except Exception:  # pragma: no cover
    get_connection = None  # type: ignore

DMS_SKILL = "a-stock-daily-market-sense"
TREND_CARD = Path("scripts") / "trend_state_card.py"
HISTORY_KEEP = 10  # 趋势卡自带 100 日轨迹，主控只留最近 10 日
RECENT_TRADE_DAYS = 5


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def backend_name(module: Any) -> str:
    backend = getattr(module, "BACKEND", None)
    return str(getattr(backend, "value", backend) or "").lower()


def find_dms_skill() -> Optional[Path]:
    """先认环境变量，再按"同级目录"找（各 Agent 安装目录里 skill 都是平级），最后翻常见安装位。"""
    env = os.getenv("DMS_SKILL_DIR")
    candidates: List[Path] = [Path(env).expanduser()] if env else []
    skill_root = _SCRIPT_DIR.parent
    candidates += [
        skill_root.parent / DMS_SKILL,                       # 安装态：<skills>/ch-market-master
        skill_root.parent / "ch-stock-skills" / DMS_SKILL,   # 开发态：仓库根下
    ]
    for home in (".codex", ".zcode", ".claude", ".workbuddy", ".kimi-code"):
        candidates.append((Path("~") / home / "skills" / DMS_SKILL).expanduser())
    for cand in candidates:
        if (cand / TREND_CARD).is_file():
            return cand
    return None


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", "replace")
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def rows_as_dicts(cur: Any) -> List[Dict[str, Any]]:
    cols = [d[0] for d in cur.description]
    return [{c: _jsonable(v) for c, v in zip(cols, row)} for row in cur.fetchall()]


def one(cur: Any, sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
    cur.execute(sql, params)
    rows = rows_as_dicts(cur)
    return rows[0] if rows else None


def run_trend_card(skill: Path, asof: date) -> Dict[str, Any]:
    """调 dms 的趋势状态卡（纯读）。失败只降级，带上 stderr 尾部方便排查。"""
    try:
        env = dict(os.environ, ALPHA_DB_BACKEND="postgresql")
        proc = subprocess.run(
            [sys.executable, str(skill / TREND_CARD), "--asof", asof.strftime("%Y%m%d")],
            capture_output=True, text=True, timeout=120, env=env, cwd=str(skill))
        if proc.returncode != 0:
            return {"available": False, "reason": f"EXIT {proc.returncode}",
                    "stderr_tail": proc.stderr[-300:]}
        data = json.loads(proc.stdout)
        if not data.get("available"):
            return {"available": False, "reason": data.get("reason")}
        history = data.get("history") or []
        if len(history) > HISTORY_KEEP:
            data["history"] = history[-HISTORY_KEEP:]
            data["history_note"] = f"只留最近 {HISTORY_KEEP} 日（原 {len(history)} 日）"
        data["source"] = "dms/scripts/trend_state_card.py"
        return data
    except Exception as exc:
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}


# ---------------------------------------------------------------------------
# PG 各段：每段独立降级
# ---------------------------------------------------------------------------
def section(fn: Any, cur: Any) -> Dict[str, Any]:
    try:
        return {"available": True, **fn(cur)}
    except Exception as exc:
        try:
            # PG 的事务一旦报错，后面的语句都会被拒；单段失败不能拖垮其余各段
            cur.connection.rollback()
        except Exception:
            pass
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}


def latest_trade_date(cur: Any) -> Optional[date]:
    cur.execute("SELECT max(trade_date) FROM theme_daily_state")
    raw = cur.fetchone()[0]
    return raw if isinstance(raw, date) else None


def read_extreme(cur: Any, asof: date) -> Dict[str, Any]:
    row = one(cur, "SELECT * FROM dms_extreme_daily WHERE trade_date = %s", (asof,))
    return {"trade_date": asof, "row": row}


def read_concentration(cur: Any, asof: date) -> Dict[str, Any]:
    row = one(cur, "SELECT * FROM dms_concentration_daily WHERE trade_date = %s", (asof,))
    return {"trade_date": asof, "row": row}


def read_market_history(cur: Any) -> Dict[str, Any]:
    row = one(cur, "SELECT * FROM market_history ORDER BY date DESC LIMIT 1")
    return {"row": row}


def read_theme_days(cur: Any) -> Dict[str, Any]:
    cur.execute("SELECT * FROM theme_market_day ORDER BY trade_date DESC LIMIT 3")
    return {"rows": rows_as_dicts(cur)}


def read_themes_today(cur: Any, asof: date) -> Dict[str, Any]:
    cur.execute(
        "SELECT d.theme_id, coalesce(r.name, d.raw_theme_name) AS name, d.raw_theme_name, "
        "d.stars, d.position, d.crowding, d.state, d.state_prev, d.members_sample "
        "FROM theme_daily_state d LEFT JOIN theme_registry r ON r.theme_id = d.theme_id "
        "WHERE d.trade_date = %s ORDER BY d.stars DESC NULLS LAST, d.theme_id", (asof,))
    rows = rows_as_dicts(cur)
    for row in rows:
        sample = row.pop("members_sample", None)
        row["members_n"] = len(sample) if isinstance(sample, (list, tuple)) else sample
    return {"trade_date": asof, "count": len(rows), "rows": rows}


def read_themes_recent(cur: Any, asof: date) -> Dict[str, Any]:
    cur.execute(
        "SELECT DISTINCT trade_date FROM theme_daily_state WHERE trade_date <= %s "
        "ORDER BY trade_date DESC LIMIT %s", (asof, RECENT_TRADE_DAYS))
    days = sorted(date.fromisoformat(str(row["trade_date"])) for row in rows_as_dicts(cur))
    if not days:
        return {"days": [], "themes": {}}
    cur.execute(
        "SELECT d.trade_date, d.theme_id, coalesce(r.name, d.raw_theme_name) AS name, "
        "d.stars, d.state FROM theme_daily_state d "
        "LEFT JOIN theme_registry r ON r.theme_id = d.theme_id "
        "WHERE d.trade_date = ANY(%s) ORDER BY d.theme_id, d.trade_date", (days,))
    themes: Dict[str, Dict[str, Any]] = {}
    for row in rows_as_dicts(cur):
        entry = themes.setdefault(row["theme_id"], {"name": row["name"], "path": []})
        entry["path"].append({"d": str(row["trade_date"])[5:], "s": row["state"], "stars": row["stars"]})
    # 只留窗口内上过榜（出现过非沉寂状态或带星）的主线
    active = {k: v for k, v in themes.items()
              if any(p["s"] != "沉寂" or p["stars"] for p in v["path"])}
    return {"days": [str(d) for d in days], "count": len(active), "themes": active}


def read_forward_pulse(cur: Any, asof: date) -> Dict[str, Any]:
    row = one(cur, "SELECT signal_key, stats_through, payload FROM dms_forward_odds_stats "
                   "WHERE signal_key = 'pulse_gate'")
    if not row:
        return {"row": None}
    payload = row.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {"raw": payload[:800]}
    text = json.dumps(payload, ensure_ascii=False, default=str)
    stale = None
    through = str(row.get("stats_through") or "")
    if through and asof and through < asof.isoformat():
        # 这张表的统计口径停在哪天要说清：实测有行停在 8 月，hit_today 不能当今天的读数用
        stale = {"stats_through": through, "note": "统计口径早于 asof，hit_today 不作本期读数"}
    if len(text) > 1800:
        keys = list(payload.keys()) if isinstance(payload, dict) else []
        payload = {"_keys": keys, "_omitted": True, "hit_today": (payload or {}).get("hit_today")
                   if isinstance(payload, dict) else None}
    return {"stats_through": row.get("stats_through"), "payload": payload, "stale": stale}


def read_pool(cur: Any) -> Dict[str, Any]:
    cur.execute("SELECT status, count(*) AS n FROM pool_member GROUP BY status ORDER BY n DESC")
    by_status = rows_as_dicts(cur)
    cur.execute(
        "SELECT coalesce(theme_name, '（未挂主线）') AS theme, count(*) AS n FROM pool_member "
        "WHERE status IN ('active', 'watch') GROUP BY 1 ORDER BY n DESC")
    by_theme = rows_as_dicts(cur)
    latest = one(cur, "SELECT max(trade_date) AS d FROM pool_daily")
    verdicts: List[Dict[str, Any]] = []
    if latest and latest.get("d"):
        cur.execute("SELECT verdict, count(*) AS n FROM pool_daily WHERE trade_date = %s "
                    "GROUP BY verdict ORDER BY n DESC", (latest["d"],))
        verdicts = rows_as_dicts(cur)
    cur.execute(
        "SELECT trade_date, ts_code, signal_type, quality, recommendation_status, theme_state "
        "FROM pool_signal ORDER BY trade_date DESC, created_at DESC LIMIT 6")
    signals = rows_as_dicts(cur)
    cur.execute(
        "SELECT ts_code, name FROM pool_member WHERE status = 'active' "
        "AND coalesce(suggest_remove::text, '') NOT IN ('', 'false', '0', 'f') ORDER BY updated_at DESC LIMIT 8")
    removal_hints = rows_as_dicts(cur)
    return {"by_status": by_status, "by_theme": by_theme, "latest_trade_date": latest.get("d") if latest else None,
            "verdicts_latest": verdicts, "recent_signals": signals, "removal_hints": removal_hints}


def build(conn: Any, asof: Optional[date], with_card: bool) -> Dict[str, Any]:
    import db_core

    cur = conn.cursor()
    latest = latest_trade_date(cur)
    effective = asof or latest
    out: Dict[str, Any] = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "db": {"backend": backend_name(db_core), "available": True},
        "asof": _jsonable(effective),
        "latest_trade_date": _jsonable(latest),
        "pg": {},
    }
    if effective is None:
        out["pg"]["themes_today"] = {"available": False, "reason": "EMPTY theme_daily_state"}
        out["trend_state"] = {"available": False, "reason": "NO_TRADE_DATE"}
        return out

    out["pg"]["extreme_daily"] = section(lambda c: read_extreme(c, effective), cur)
    out["pg"]["concentration_daily"] = section(lambda c: read_concentration(c, effective), cur)
    out["pg"]["market_history"] = section(read_market_history, cur)
    out["pg"]["theme_market_day"] = section(read_theme_days, cur)
    out["pg"]["themes_today"] = section(lambda c: read_themes_today(c, effective), cur)
    out["pg"]["themes_recent"] = section(lambda c: read_themes_recent(c, effective), cur)
    out["pg"]["forward_pulse"] = section(lambda c: read_forward_pulse(c, effective), cur)
    out["pg"]["pool"] = section(read_pool, cur)

    if not with_card:
        out["trend_state"] = {"available": False, "reason": "DISABLED by --no-trend-card"}
    else:
        skill = find_dms_skill()
        if skill is None:
            out["trend_state"] = {"available": False,
                                  "reason": f"DMS_SKILL_NOT_FOUND（{DMS_SKILL}）；可设 DMS_SKILL_DIR"}
        else:
            out["trend_state"] = run_trend_card(skill, effective)
    return out


def iso_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid date {text!r}") from exc


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="市场结构读数：原样取 dms 落在 PG 与趋势卡里的机判读数（只读）")
    parser.add_argument("--asof", type=iso_date, default=None, help="交易日（默认取主线台账最新一日）")
    parser.add_argument("--no-trend-card", action="store_true", help="不调 dms 的趋势状态卡")
    parser.add_argument("--indent", type=int, default=None)
    args = parser.parse_args(argv)

    if get_connection is None:
        print("db_core 不可用：请确认 scripts/_shared 已随 skill 同步", file=sys.stderr)
        return 3
    import db_core

    if backend_name(db_core) != "postgresql":
        print(f"数据库后端不是 PostgreSQL（BACKEND={getattr(db_core, 'BACKEND', None)}）："
              "请 export ALPHA_DB_BACKEND=postgresql", file=sys.stderr)
        return 3
    try:
        ctx = get_connection()
        conn = ctx.__enter__()
    except Exception as exc:
        print(f"PG 不可达：{exc}", file=sys.stderr)
        return 3
    try:
        out = build(conn, args.asof, not args.no_trend_card)
    finally:
        try:
            ctx.__exit__(None, None, None)
        except Exception:
            pass

    print(json.dumps(out, ensure_ascii=False, indent=args.indent, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
