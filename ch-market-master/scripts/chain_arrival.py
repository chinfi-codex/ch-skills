#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
链路到货探测（ch-market-master 的"现在几点、货到了没、任务跑成没"那只手）。

职责：按"现在几点"判断信息链路上每个产物该不该到、到了没有、生产它的 Orca
定时任务跑没跑成。只做事实判定——到货状态是机械算出来的；要不要补取、要不要
派发长任务，由模型依据 references/arrival-and-dispatch.md 决定。

调度真相源是 Orca：任务清单、cron 表达式、启停、最近运行结果都从 Orca 的
profile-state.db 只读出来（以 Orca 内正在运行的为准）。Orca 不可读、或某个域
没匹配到任务时，退回本文件内置的排期快照，并在 schedule.source 里标明。

到货状态（state）说的是"最近一个应到时点"：
  on_time      产物已落地
  in_progress  到点了、还在宽限期内、产物尚未落地（或任务仍在运行）
  no_change    任务跑完了，但它自己汇报本期无需更新（休市、没有新披露）
  not_fired    过了宽限期，Orca 里找不到这个时点的运行记录
  overdue      任务跑了、宽限期也过了，产物仍然没到
  task_failed  任务最近一次运行失败、报错或汇报"受阻"
  unknown      探不到产物也读不到运行结果
  on_demand    没有定时任务，按需取（业绩判分、周复盘这一类）
  unscheduled  Orca 里找不到对应任务（已删除或改名）
  disabled     任务在 Orca 里被停用

"今天排了任务但还没到点"不是一个状态，而是 next_run_at / pending_today 两个字段：
读的时候先看 state（上一期成品能不能用），再看今天还有什么没到。

用法：
  python3 scripts/chain_arrival.py
  python3 scripts/chain_arrival.py --now 2026-11-30T07:40 --indent 2
  python3 scripts/chain_arrival.py --only dms,geo,crawler_macro

环境变量：
  ORCA_PROFILE_DB    Orca profile-state.db 路径（默认 local-default profile）
  ALPHAVAULT_ROOT    金库根目录（必需；也可用 --vault 传。本机私有路径不入库，放 config/local.env）
  ALPHA_PG_URL       PG 连接串；后端固定 postgresql

退出码：0 正常（允许单域 unknown）；2 参数错误；3 数据库后端不是 PostgreSQL。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import statistics
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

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
except Exception:  # pragma: no cover - db_core 缺失时整体降级
    get_connection = None  # type: ignore

_DEFAULT_ORCA = Path(
    "~/Library/Application Support/orca/profiles/local-default/profile-state.db"
).expanduser()

BACK_LOOK_DAYS = 14   # 往前找"最近一个排期时点"的天数（覆盖周更任务）
FWD_LOOK_DAYS = 8     # 往后找"下一次排期"的天数

# ---------------------------------------------------------------------------
# 数据域登记：每个产物由哪个 Orca 任务生产、排期是什么、产物落点怎么探
# ---------------------------------------------------------------------------
# match          用来在 Orca 任务名（找不到再看提示词）里认领任务的片段
# cron           Orca 不可读时的排期快照；正式运行一律以 Orca 里的 rrule 为准
# grace_min      到点后等多久才判"没到"；实际取 max(grace_min, 该任务近期耗时中位数 + 5 分钟)
# day_kind       calendar = 产物日期就是任务运行日；trade = 产物日期是运行日当天或之前最近的交易日
# date_offset    产物日期相对运行日再偏移的天数（美股日报在次日凌晨出，报的是前一交易日）
# trust_run      没有稳定产物可探时，以任务自己的四态汇报为准
DOMAINS: List[Dict[str, Any]] = [
    dict(key="usmarket", label="美股观察池日报", critical=True,
         match=["美股观察池日报"], cron="0 6 * * 2-6", grace_min=20, date_offset=-1,
         probes=[{"kind": "file", "dir": "journal/趋势复盘",
                  "pattern": r"^(\d{4}-\d{2}-\d{2})美股观察池日报\.md$"}]),
    dict(key="geo", label="地缘日报", critical=True,
         match=["地缘日报"], cron="15 6 * * *", grace_min=25,
         probes=[{"kind": "file", "dir": "journal/地缘宏观",
                  "pattern": r"^geopolitical_daily_(\d{4}-\d{2}-\d{2})\.md$"}]),
    dict(key="gpu", label="GPU 算力监控", critical=False,
         match=["GPU算力监控"], cron="20 6 * * *", grace_min=25, date_offset=-1,
         # 早 06:20 跑的那一期记的是前一个观测日的价（11-28 06:23 写入的行 obs_date=11-27）
         probes=[{"kind": "pg", "table": "gpu_price_observations", "col": "obs_date"}]),
    dict(key="dc_credit", label="数据中心信用监控", critical=False,
         match=["数据中心信用监控"], cron="30 6 * * 1-5", grace_min=25,
         # 探 obs_date（采集日）而不是 asof_date（数据日）：美股休市时数据日会滞后，
         # 但任务照常跑、照常写行，拿数据日判会把正常休市误判成没到。
         probes=[{"kind": "pg", "table": "dc_observations", "col": "obs_date",
                  "data_date_col": "asof_date"}]),
    dict(key="legacy_brief", label="产业链日报（过渡期；主控接管 07:00 档后下线）", critical=False,
         match=["ch-vault-chain-brief", "产业链日报"], cron="0 7 * * *", grace_min=20,
         probes=[{"kind": "file", "dir": "journal/产业跟踪",
                  "pattern": r"^(\d{4}-\d{2}-\d{2})产业链日报\.md$"}]),
    dict(key="site_deck", label="站点首页数据卡刷新", critical=False,
         match=["Site 首页数据卡"], cron="30 7 * * *", grace_min=20, trust_run=True),
    dict(key="ai_daily", label="AI 日报", critical=False,
         match=["AI 日报"], cron="30 18 * * 0,2,5", grace_min=45,
         probes=[{"kind": "file", "dir": "journal/产业跟踪",
                  "pattern": r"^ai_daily_(\d{4}-\d{2}-\d{2})\.md$"}]),
    dict(key="dms", label="A 股趋势复盘", critical=True,
         match=["A股趋势复盘"], cron="0 19 * * 1-5", grace_min=40, day_kind="trade",
         probes=[{"kind": "pg", "table": "theme_daily_state", "col": "trade_date"},
                 {"kind": "file", "dir": "journal/趋势复盘",
                  "pattern": r"^(\d{4}-\d{2}-\d{2})趋势复盘\.md$"}]),
    dict(key="pool", label="涨停强势池跟踪", critical=False,
         match=["涨停强势池"], cron="30 19 * * 1-5", grace_min=40, day_kind="trade",
         probes=[{"kind": "file", "dir": "journal/趋势复盘/涨停强势池",
                  "pattern": r"^(\d{4}-\d{2}-\d{2})\.md$"}]),
    dict(key="crawler_macro", label="每日爬虫（宏观快照 / 金十 / 互动易 / 巨潮）", critical=True,
         match=["每日爬虫"], cron="0 22 * * *", grace_min=40,
         probes=[{"kind": "pg", "table": "macro_daily_snapshots", "col": "snapshot_date"}]),
    dict(key="ingest", label="inbox 与 crawler 摄取", critical=False,
         match=["crawler 摄取"], cron="30 23 * * *", grace_min=60, trust_run=True),
    dict(key="catalyst", label="催化事件台账", critical=False,
         match=["催化事件台账"], cron="10 0 * * *", grace_min=30, trust_run=True),
    # ---- 没有定时任务、按需取的：只报最新日期与多久没动 ----
    dict(key="earnings_forecast", label="业绩预告判分", scheduled=False,
         probes=[{"kind": "pg", "table": "forecast_verdict", "col": "judged_at"}]),
    dict(key="earnings_report", label="正式财报判分", scheduled=False,
         probes=[{"kind": "pg", "table": "qreport_verdict", "col": "judged_at"}]),
    dict(key="usearn", label="美股 AI 财报判分", scheduled=False,
         probes=[{"kind": "pg", "table": "usearn_verdict", "col": "decided_at"}]),
    dict(key="weekly_review", label="周复盘", scheduled=False,
         probes=[{"kind": "file", "dir": "journal/日周报",
                  "pattern": r"^(\d{4}-\d{2}-\d{2})周复盘\.md$"}]),
]

GAP_STATES = ("overdue", "task_failed", "not_fired", "unknown")


# ---------------------------------------------------------------------------
# cron：只认 Orca 里实际在用的 5 字段写法（分 时 日 月 周）
# ---------------------------------------------------------------------------
def _parse_field(field: str, lo: int, hi: int) -> Tuple[bool, frozenset]:
    """解析一个 cron 字段，返回（是否为 *，命中的整数集合）。支持 * a a-b a,b */n a-b/n。"""
    out: List[int] = []
    star = False
    for part in field.split(","):
        part = part.strip()
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            step = int(step_text)
            if step < 1:
                raise ValueError(f"cron 步长必须 >= 1：{field!r}")
        if part == "*":
            low, high, star = lo, hi, True
        elif "-" in part:
            a, b = part.split("-", 1)
            low, high = int(a), int(b)
        else:
            low = high = int(part)
        if not (lo <= low <= hi and lo <= high <= hi) or high < low:
            raise ValueError(f"cron 字段越界：{field!r}")
        out.extend(range(low, high + 1, step))
    return star, frozenset(out)


def parse_cron(expr: str) -> Dict[str, Any]:
    parts = (expr or "").split()
    if len(parts) != 5:
        raise ValueError(f"只支持 5 字段 cron（分 时 日 月 周），收到：{expr!r}")
    dom_star, dom = _parse_field(parts[2], 1, 31)
    mon_star, mon = _parse_field(parts[3], 1, 12)
    dow_star, dows = _parse_field(parts[4], 0, 7)
    if 7 in dows:  # cron 里 0 和 7 都是周日
        dows = frozenset(dows - {7} | {0})
    _, minutes = _parse_field(parts[0], 0, 59)
    _, hours = _parse_field(parts[1], 0, 23)
    return {
        "expr": expr,
        "minutes": minutes, "hours": hours, "dom": dom, "month": mon,
        # python 的 weekday()：周一=0；cron 的周字段：周日=0
        "dows": frozenset((d + 6) % 7 for d in dows),
        "dom_star": dom_star, "dow_star": dow_star,
    }


def runs_on(spec: Dict[str, Any], day: date) -> bool:
    """cron 的日/周语义：两者都受限时取并集，只限一个时以它为准。"""
    if day.month not in spec["month"]:
        return False
    dom_ok = day.day in spec["dom"]
    dow_ok = day.weekday() in spec["dows"]
    if spec["dom_star"] and spec["dow_star"]:
        return True
    if spec["dom_star"]:
        return dow_ok
    if spec["dow_star"]:
        return dom_ok
    return dom_ok or dow_ok


def run_times(spec: Dict[str, Any], day: date) -> List[datetime]:
    return sorted(datetime.combine(day, time(h, m)) for h in spec["hours"] for m in spec["minutes"])


def scheduled_between(spec: Dict[str, Any], start: datetime, end: datetime) -> List[datetime]:
    out: List[datetime] = []
    day = start.date() - timedelta(days=1)
    last = end.date() + timedelta(days=1)
    while day <= last:
        if runs_on(spec, day):
            out.extend(t for t in run_times(spec, day) if start <= t <= end)
        day += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# Orca：只读 profile-state.db
# ---------------------------------------------------------------------------
_OUTCOME_TOKENS = (("blocked", "受阻"), ("skipped", "已跳过"),
                   ("unchanged", "无变化"), ("updated", "已更新"))
_FAILED_STATUSES = {"failed", "error", "errored", "cancelled", "canceled",
                    "timeout", "timed_out", "aborted"}
_RUNNING_STATUSES = {"running", "started", "dispatched", "queued", "pending", "launched"}


def _from_ms(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(int(value) / 1000)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def parse_outcome(text: str) -> str:
    """从任务最终汇报里认四态。取最先出现的那个词；认不出就是"未知"。"""
    hits: List[Tuple[int, str]] = []
    for token, label in _OUTCOME_TOKENS:
        found = re.search(rf"(?<![A-Za-z_]){token}(?![A-Za-z_])", text or "", re.I)
        if found:
            hits.append((found.start(), label))
    return min(hits)[1] if hits else "未知"


def normalize_run(raw: Dict[str, Any]) -> Dict[str, Any]:
    status = str(raw.get("status") or "").lower()
    if raw.get("error") or status in _FAILED_STATUSES:
        norm = "failed"
    elif status in _RUNNING_STATUSES:
        norm = "running"
    elif status == "completed":
        norm = "completed"
    else:
        norm = status or "unknown"
    snapshot = raw.get("outputSnapshot") or {}
    content = str(snapshot.get("content") or "")
    started = _from_ms(raw.get("startedAt"))
    finished = _from_ms(snapshot.get("capturedAt")) or _from_ms(raw.get("launchedAt")) or started
    duration = (finished - started).total_seconds() if started and finished else None
    return {
        "run_number": raw.get("runNumber"),
        "title": raw.get("title"),
        "scheduled_for": _from_ms(raw.get("scheduledFor")),
        "started_at": started,
        "finished_at": finished,
        "duration_sec": round(duration) if duration is not None and duration >= 0 else None,
        "status": norm,
        "raw_status": raw.get("status"),
        "outcome": parse_outcome(content),
        "error": raw.get("error"),
        "output_head": content[:240],
    }


def read_orca(db_path: Path) -> Dict[str, Any]:
    """读 Orca 的任务定义与运行记录。库不可读时返回 available=false，不抛异常。"""
    out: Dict[str, Any] = {"available": False, "db": str(db_path),
                           "automations": [], "runs_by_automation": {}}
    if not db_path.is_file():
        out["reason"] = "ORCA_DB_NOT_FOUND"
        return out
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            cur = conn.cursor()
            for (payload,) in cur.execute(
                    "SELECT payload FROM profile_state_documents WHERE domain='automations'"):
                for a in json.loads(payload):
                    out["automations"].append({
                        "id": a.get("id"),
                        "name": a.get("name") or "",
                        "rrule": a.get("rrule") or "",
                        "enabled": bool(a.get("enabled")),
                        "timezone": a.get("timezone"),
                        "last_run_at": _from_ms(a.get("lastRunAt")),
                        "next_run_at": _from_ms(a.get("nextRunAt")),
                        "search_text": f"{a.get('name') or ''}\n{a.get('prompt') or ''}",
                    })
            runs: Dict[str, List[Dict[str, Any]]] = {}
            for (payload,) in cur.execute("SELECT payload FROM profile_state_automation_runs"):
                raw = json.loads(payload)
                run = normalize_run(raw)
                runs.setdefault(str(raw.get("automationId")), []).append(run)
            for lst in runs.values():
                lst.sort(key=lambda r: (r["scheduled_for"] or r["started_at"]
                                        or datetime.min), reverse=True)
            out["runs_by_automation"] = runs
            out["available"] = True
        finally:
            conn.close()
    except Exception as exc:  # Orca 库被占用、结构变了，都只降级
        out["reason"] = f"{type(exc).__name__}: {exc}"
        out["automations"] = []
        out["runs_by_automation"] = {}
    return out


def match_automation(dom: Dict[str, Any], orca: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """先按任务名认领，认不到再看提示词——名字会改，提示词里的 skill 名更稳。"""
    autos = orca.get("automations") or []
    for field in ("name", "search_text"):
        for auto in autos:
            if any(frag in (auto.get(field) or "") for frag in dom["match"]):
                return auto
    return None


# ---------------------------------------------------------------------------
# 产物探测与交易日历
# ---------------------------------------------------------------------------
def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    return text[:10] if text else None


def _to_date(value: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip().replace("-", "")[:8]
    try:
        return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    except (ValueError, IndexError):
        return None


def probe_file(vault: Path, probe: Dict[str, Any]) -> Dict[str, Any]:
    folder = vault / probe["dir"]
    pattern = re.compile(probe["pattern"])
    best: Optional[Tuple[date, Path]] = None
    if folder.is_dir():
        for path in folder.iterdir():
            found = pattern.match(path.name)
            if found:
                day = _to_date(found.group(1))
                if day and (best is None or day > best[0]):
                    best = (day, path)
    if best is None:
        return {"available": False, "reason": f"NO_MATCH in {probe['dir']}"}
    mtime = datetime.fromtimestamp(best[1].stat().st_mtime)
    return {"available": True, "kind": "file", "as_of": best[0].isoformat(),
            "file": str(best[1].relative_to(vault)), "file_mtime": mtime.isoformat(timespec="seconds")}


def probe_pg(conn: Any, probe: Dict[str, Any]) -> Dict[str, Any]:
    cur = conn.cursor()
    cur.execute(f'SELECT max("{probe["col"]}") FROM {probe["table"]}')
    value = cur.fetchone()[0]
    if value is None:
        return {"available": False, "reason": f"EMPTY {probe['table']}.{probe['col']}"}
    out: Dict[str, Any] = {"available": True, "kind": "pg",
                           "table": probe["table"], "col": probe["col"], "as_of": _iso(value)}
    if probe.get("data_date_col"):
        cur.execute(f'SELECT max("{probe["data_date_col"]}") FROM {probe["table"]}')
        out["data_date"] = _iso(cur.fetchone()[0])
    return out


def load_trade_days(conn: Any, start: date, end: date) -> Optional[set]:
    try:
        cur = conn.cursor()
        cur.execute("SELECT cal_date, is_open FROM stock_trade_cal "
                    "WHERE cal_date >= %s AND cal_date <= %s", (start, end))
        return {_to_date(raw) for raw, is_open in cur.fetchall() if int(is_open) == 1}
    except Exception:
        return None


def last_trade_day_on_or_before(day: date, trade_days: Optional[set]) -> date:
    """交易日历可用就用日历（能处理节假日），不可用退回周一到周五。"""
    cursor = day
    for _ in range(14):
        if trade_days is not None:
            if cursor in trade_days:
                return cursor
        elif cursor.weekday() < 5:
            return cursor
        cursor -= timedelta(days=1)
    return day


# ---------------------------------------------------------------------------
# 单域判定
# ---------------------------------------------------------------------------
def find_run(runs: List[Dict[str, Any]], sched_at: datetime) -> Optional[Dict[str, Any]]:
    """认领"这个排期时点"的那次运行：先比对计划时间，比对不上再看实际开始时间。"""
    for run in runs:
        planned = run.get("scheduled_for")
        if planned and abs((planned - sched_at).total_seconds()) <= 120:
            return run
    for run in runs:
        started = run.get("started_at")
        if started and sched_at - timedelta(minutes=2) <= started <= sched_at + timedelta(hours=2):
            return run
    return None


def grace_for(dom: Dict[str, Any], runs: List[Dict[str, Any]]) -> Dict[str, Any]:
    base = int(dom.get("grace_min", 30))
    durations = [r["duration_sec"] for r in runs if r.get("duration_sec")]
    if not durations:
        return {"minutes": base, "basis": "builtin"}
    observed = statistics.median(durations) / 60.0
    minutes = max(base, int(observed) + 5)
    return {"minutes": minutes, "basis": "orca",
            "observed_median_min": round(observed, 1), "runs": len(durations)}


def evaluate_domain(dom: Dict[str, Any], now: datetime, orca: Dict[str, Any],
                    vault: Path, conn: Any, trade_days: Optional[set]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"key": dom["key"], "label": dom["label"],
                           "critical": bool(dom.get("critical"))}

    # 产物先探出来，后面所有分支都要用
    artifact: Dict[str, Any] = {"available": False, "reason": "NO_PROBE"}
    for probe in dom.get("probes", []):
        try:
            if probe["kind"] == "file":
                found = probe_file(vault, probe)
            elif probe["kind"] == "pg":
                found = probe_pg(conn, probe) if conn is not None else {
                    "available": False, "reason": "PG_UNAVAILABLE"}
            else:
                found = {"available": False, "reason": f"UNKNOWN_PROBE {probe['kind']}"}
        except Exception as exc:
            found = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
        if found.get("available"):
            artifact = found
            break
        artifact = found  # 记下最后一个失败原因
    out["artifact"] = artifact

    if dom.get("scheduled") is False:
        as_of = _to_date(artifact.get("as_of"))
        age = (now.date() - as_of).days if as_of else None
        out["state"] = "on_demand"
        out["age_days"] = age
        out["note"] = ("没有定时任务；超过 30 天没动在披露季外属常态，要不要补取看当天有没有披露"
                       if age is None or age > 30 else "没有定时任务，按需取")
        return out

    auto = match_automation(dom, orca)
    orca_ok = bool(orca.get("available"))
    if auto is not None:
        out["schedule"] = {"source": "orca", "cron": auto["rrule"], "enabled": auto["enabled"],
                           "automation": auto["name"], "automation_id": auto["id"]}
        out["orca_last_run_at"] = _iso(auto.get("last_run_at"))
    elif orca_ok:
        out["schedule"] = {"source": "none"}
        out["state"] = "unscheduled"
        out["note"] = "Orca 里找不到对应任务：已删除或改名，本期不依赖它"
        return out
    else:
        out["schedule"] = {"source": "builtin_snapshot", "cron": dom["cron"],
                           "enabled": None, "automation": None, "automation_id": None,
                           "note": "Orca 不可读，按内置排期快照判断：" + str(orca.get("reason"))}

    if auto is not None and not auto["enabled"]:
        out["state"] = "disabled"
        out["note"] = "任务在 Orca 里被停用"
        return out

    try:
        spec = parse_cron(out["schedule"]["cron"])
    except ValueError as exc:
        out["state"] = "unknown"
        out["note"] = f"cron 解析失败：{exc}"
        return out

    past = scheduled_between(spec, now - timedelta(days=BACK_LOOK_DAYS), now)
    sched_at = past[-1] if past else None
    future = scheduled_between(spec, now + timedelta(seconds=1), now + timedelta(days=FWD_LOOK_DAYS))
    out["next_run_at"] = future[0].isoformat(timespec="minutes") if future else None
    out["pending_today"] = bool(future and future[0].date() == now.date())
    if sched_at is None:
        out["state"] = "unscheduled"
        out["note"] = f"最近 {BACK_LOOK_DAYS} 天没有排期时点"
        return out

    runs = (orca.get("runs_by_automation") or {}).get(str(auto["id"]), []) if auto else []
    run = find_run(runs, sched_at)
    grace = grace_for(dom, runs)
    out["scheduled_at"] = sched_at.isoformat(timespec="minutes")
    out["grace_min"] = grace["minutes"]
    out["grace_basis"] = grace["basis"]
    out["run"] = run

    expected = sched_at.date() + timedelta(days=int(dom.get("date_offset", 0)))
    if dom.get("day_kind") == "trade":
        expected = last_trade_day_on_or_before(expected, trade_days)
    out["expected_date"] = expected.isoformat()

    as_of = _to_date(artifact.get("as_of"))
    out["artifact"]["age_days"] = (now.date() - as_of).days if as_of else None
    # 三态：探到了（比日期）/ 探过了确实没有 / 没法探（PG 不可达、探测出错）
    artifact_ok: Optional[bool]
    if artifact.get("available") and as_of:
        artifact_ok = as_of >= expected
    elif str(artifact.get("reason", "")).startswith(("NO_MATCH", "EMPTY")):
        artifact_ok = False
    else:
        artifact_ok = None

    status = run["status"] if run else "missing"
    if status == "failed":
        state = "task_failed"
    elif status == "running":
        state = "in_progress"
    elif artifact_ok is True:
        state = "on_time"
    elif now < sched_at + timedelta(minutes=grace["minutes"]):
        state = "in_progress"
    elif run is None:
        # Orca 可读却找不到这个时点的运行记录 = 任务没触发；Orca 读不到时无从判断，只能说没到
        state = "not_fired" if orca_ok else "overdue"
    elif run["outcome"] == "受阻":
        state = "task_failed"
    elif artifact_ok is False and run["outcome"] in ("已跳过", "无变化"):
        state = "no_change"
    elif artifact_ok is False:
        state = "overdue"
    elif dom.get("trust_run"):
        state = "on_time"  # 没有稳定产物可探，以任务自己的汇报为准
    else:
        state = "unknown"
    out["state"] = state
    out["state_basis"] = ("artifact" if artifact_ok is not None else "run") if state == "on_time" else None
    if run and state == "on_time":
        # 一切正常时不必带任务汇报原文，省给模型；出了缺口才留 output_head 供排查
        out["run"] = {k: v for k, v in run.items() if k != "output_head"}
    return out


def build(now: datetime, orca: Dict[str, Any], vault: Path, conn: Any,
          only: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    wanted = {k.strip() for k in only} if only else None
    trade_days = None
    if conn is not None:
        trade_days = load_trade_days(conn, now.date() - timedelta(days=BACK_LOOK_DAYS + 14),
                                     now.date() + timedelta(days=2))
    domains = [evaluate_domain(d, now, orca, vault, conn, trade_days)
               for d in DOMAINS if wanted is None or d["key"] in wanted]
    for item in domains:
        if item["state"] in ("on_time", "on_demand"):
            # 一切正常的域只留定位与时间，排障用的字段不进证据包
            item.pop("state_basis", None)
            item.pop("grace_basis", None)
            item.pop("orca_last_run_at", None)
            item.get("artifact", {}).pop("file_mtime", None)

    counts: Dict[str, int] = {}
    for item in domains:
        counts[item["state"]] = counts.get(item["state"], 0) + 1
    claimed = {d.get("schedule", {}).get("automation_id")
               for d in domains if d.get("schedule", {}).get("automation_id")}
    unmatched = [a["name"] for a in orca.get("automations", [])
                 if a["id"] not in claimed]
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "now": now.isoformat(timespec="minutes"),
        "vault_root": str(vault),
        "db": {"available": conn is not None},
        "orca": {
            "available": orca.get("available"),
            "reason": orca.get("reason"),
            "automations_total": len(orca.get("automations", [])),
            "automations_claimed": len(claimed),
            "automations_unmatched": unmatched,
        },
        "summary": {
            "counts": counts,
            "critical_ready": all(d["state"] == "on_time" for d in domains if d["critical"]),
            "gaps": [{"key": d["key"], "label": d["label"], "state": d["state"],
                      "critical": d["critical"]} for d in domains if d["state"] in GAP_STATES],
            "no_change": [d["key"] for d in domains if d["state"] == "no_change"],
            "pending_today": [{"key": d["key"], "label": d["label"],
                               "at": (d.get("next_run_at") or "")[11:16]}
                              for d in domains if d.get("pending_today")],
        },
        "domains": domains,
    }


def iso_now(text: str) -> datetime:
    try:
        return datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"invalid datetime {text!r}; expected YYYY-MM-DDTHH:MM") from exc


def backend_name(module: Any) -> str:
    """db_core.BACKEND 可能是枚举也可能是字符串，统一取成小写名字。"""
    backend = getattr(module, "BACKEND", None)
    return str(getattr(backend, "value", backend) or "").lower()


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="链路到货探测：按调用时刻判断各数据域该不该到、到了没、Orca 任务跑成没")
    parser.add_argument("--now", type=iso_now, default=None,
                        help="模拟的调用时刻（YYYY-MM-DDTHH:MM），默认取当前时间")
    parser.add_argument("--only", type=str, default=None, help="逗号分隔的数据域 key")
    parser.add_argument("--vault", type=str, default=None, help="金库根目录（默认取 ALPHAVAULT_ROOT）")
    parser.add_argument("--orca-db", type=str, default=None, help="Orca profile-state.db 路径")
    parser.add_argument("--no-pg", action="store_true", help="不连 PG，只看文件类产物与 Orca 运行记录")
    parser.add_argument("--indent", type=int, default=None)
    args = parser.parse_args(argv)

    vault_raw = args.vault or os.getenv("ALPHAVAULT_ROOT")
    if not vault_raw:
        print("金库根目录未配置：用 --vault、或 export ALPHAVAULT_ROOT（本机路径可放 config/local.env，由 evidence_pack 代传）",
              file=sys.stderr)
        return 2
    vault = Path(vault_raw).expanduser()
    orca_raw = args.orca_db or os.getenv("ORCA_PROFILE_DB")
    orca = read_orca(Path(orca_raw).expanduser() if orca_raw else _DEFAULT_ORCA)

    conn = None
    if not args.no_pg:
        if get_connection is None:
            print("db_core 不可用：请确认 scripts/_shared 已随 skill 同步", file=sys.stderr)
            return 3
        try:
            import db_core
            if backend_name(db_core) != "postgresql":
                print(f"数据库后端不是 PostgreSQL（BACKEND={getattr(db_core, 'BACKEND', None)}）："
                      "请 export ALPHA_DB_BACKEND=postgresql", file=sys.stderr)
                return 3
            ctx = get_connection()
            conn = ctx.__enter__()
        except Exception as exc:
            print(f"PG 不可达：{exc}", file=sys.stderr)
            return 3
    try:
        now = args.now or datetime.now()
        only = args.only.split(",") if args.only else None
        out = build(now, orca, vault, conn, only)
    finally:
        if conn is not None:
            try:
                ctx.__exit__(None, None, None)
            except Exception:
                pass

    print(json.dumps(out, ensure_ascii=False, indent=args.indent, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
