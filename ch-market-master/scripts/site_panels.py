#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
站点数据域探测器（ch-market-master 的"各数据域到了什么"那只手）。

职责：对 AlphaVault 站点当前所有日常更新的数据域做一次确定性扫描——
每个域的最新数据日期（新鲜度）、窗口内增量、关键读数，以及按固定规则
机械判出的异动信号（signals）。**不做任何解读、归因或文字结论**——
信号的含义、重要性排序、是否写进报告，全部交给模型。

"某域今天该不该到、到了没有"不归本脚本管，那是 chain_arrival.py 的活；
本脚本只回答"到了的话，读数是什么"。

覆盖的数据域（--part 可单选）：
  journals          时序产物新鲜度（地缘日报/趋势复盘/美股观察池/产业链日报/AI日报/周复盘/盘前简报/交易计划）
  site_deck         站点首页卡组 status-deck.json 与业绩 JSON 产物新鲜度
  earnings_report   正式季报（qreport_*：判分增量、分层分布、主线趋势）
  earnings_forecast 业绩预告（forecast_*：披露增量、正负向分布、判分簇）
  macro             宏观快照新鲜度与核心指标最新读数（区间变动归 macro_snapshot.py）
  trend_review      A 股复盘机判读数（dms_*：极值/集中度/主线状态迁移/融资）
  gpu               GPU 算力价格与供给（gpu_*：7 日价格/供给变动 + 告警表穿透 + token 应用榜）
  dc_credit         数据中心信用（dc_*：关键利差 5 日变动 + 事件表穿透）
  usmarket          美股观察池 RAW 文件（最新交易日、QQQ、异动票数）

用法：
  python3 scripts/site_panels.py --days 2 --indent 2
  python3 scripts/site_panels.py --start 2026-10-20 --end 2026-10-22
  python3 scripts/site_panels.py --part gpu,dc_credit
  python3 scripts/site_panels.py --days 2 --compact      # 证据包默认用这个：体量砍掉一大半

环境变量：
  ALPHAVAULT_ROOT   金库根目录（文件类探测必需；也可用 --vault 传；本机路径建议放 config/local.env）
  ALPHA_PG_URL      PG 连接串（走 _shared/db_core；默认本机 socket）
  ALPHA_DB_BACKEND  主控只认本地 PostgreSQL；未设置时本脚本自行钉死为 postgresql

退出码：0 正常（允许部分域降级 available=false）；2 参数/配置错误。
PG 不可达时文件类域照常输出，PG 类域整体降级，不硬失败。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

_SCRIPT_DIR = Path(__file__).resolve().parent
_BUNDLED_SHARED = _SCRIPT_DIR / "_shared"


def _dev_shared() -> Path:
    for parent in _SCRIPT_DIR.parents:
        if (parent / "skill-sync.yaml").exists():
            return parent / "shared" / "data"
    return _SCRIPT_DIR.parents[1] / "shared" / "data"


sys.path.insert(0, str(_BUNDLED_SHARED if _BUNDLED_SHARED.exists() else _dev_shared()))
# 主控只认本地 PostgreSQL：抢在 db_core 读 ~/.ch-skills/config.env 之前把默认值钉死
# （config.env 里若写着 sqlite，环境变量为空时 db_core 会静默切过去，读到的全是空表）。
os.environ.setdefault("ALPHA_DB_BACKEND", "postgresql")
try:
    from db_core import get_connection  # noqa: E402
except Exception:  # pragma: no cover - db_core 缺失时整体降级
    get_connection = None  # type: ignore


ALL_PARTS = (
    "journals",
    "site_deck",
    "earnings_report",
    "earnings_forecast",
    "macro",
    "trend_review",
    "gpu",
    "dc_credit",
    "usmarket",
)

# ---------------------------------------------------------------------------
# 信号规则阈值（唯一调参入口；改动只影响信号触发，不影响读数）
# ---------------------------------------------------------------------------
RULES: Dict[str, Any] = {
    # 通用：journal 产物滞后超过 cadence_slack 天记 stale；滞后超过 dormant_days
    # 天降级为「长期未更新」提示（疑似停更，不再当异动）
    "journal_dormant_days": 21,
    # site deck：07:30 自动化每天刷，超过 36 小时未刷新视为异常
    "deck_stale_hours_medium": 24,
    "deck_stale_hours_high": 36,
    # 业绩报告（qreport）：窗口内同主线聚簇阈值
    "er_out_cluster_n": 2,        # 剔除 ≥N 只同主线
    "er_quality_cluster_n": 3,    # 虚高/存疑 ≥N 只同主线
    "er_miss_cluster_n": 3,       # 低于预告/落区间下沿 ≥N 只同主线
    "er_stale_days": 2,           # judged_at 滞后（21:00 自动化每日跑）
    # 业绩预告（forecast）
    "ef_strong_cluster_n": 3,     # 窗口内强档判分同主线 ≥N
    "ef_warn_min_n": 5,           # 窗口负向预告最少条数
    "ef_warn_ratio": 2.0,         # 负向 ≥ 正向 × 倍率
    "ef_stale_trade_days": 5,     # 预告无每日自动化，放宽
    # 宏观快照
    "macro_stale_days": 1,
    # 复盘（dms）。注意：dms_* 的 share/cr/dd 字段都是百分数单位（0.916 = 0.916%）
    "tr_limit_down_medium": 0.5,     # 跌停占比 %
    "tr_limit_down_high": 1.0,       # 跌停占比 %
    "tr_limit_up_hot": 3.0,          # 涨停占比 %（过热参考）
    "tr_amt_spike": 1.30,            # 5/20 日成交额比 放量
    "tr_amt_shrink": 0.75,           # 缩量
    "tr_cr_jump_pp": 3.0,            # CR5 单日跳变 pp
    "tr_star3_swing": 2,             # ★★★ 主线数单日变化
    "tr_transition_n": 3,            # 主线状态迁移数（单日）
    "tr_margin_down_days": 3,        # 融资余额连降天数
    "tr_stale_trade_days": 1,
    # GPU
    "gpu_price_7d_pct": 8.0,         # 7 日价格变动 %
    "gpu_supply_7d_pct": 30.0,       # 7 日可售张数变动 %
    "gpu_supply_min_ref": 5,         # 供给基数低于此张数不出信号（小样本百分比无意义）
    "gpu_alert_ratio_high": 2.0,     # 告警 observed 超阈值倍数 → high
    "gpu_top1_share": 25.0,          # token 应用榜榜首份额 %
    "gpu_stale_days": 1,
    # 数据中心信用（单位 bp；IG 单日大跳变历史上多为数据回滚假信号，先核数据）
    "dc_move_medium_bp": 15.0,
    "dc_move_high_bp": 40.0,
    "dc_stale_days": 1,
    # 美股观察池
    "us_qqq_move_pct": 2.0,
}

# 正向 / 负向业绩预告类型分组
FORECAST_POSITIVE = ("预增", "略增", "扭亏", "减亏")
FORECAST_NEGATIVE = ("预减", "略减", "首亏", "续亏")

# DC 信用盯的关键利差/结构指标（metric 名 → 人话标签，证据文本里用）
DC_WATCH_METRICS = {
    "bench.index_oas_ig": "投资级指数利差",
    "bench.index_oas_hy": "高收益指数利差",
    "drv.cm_spread_5y": "5 年 CMBS 利差",
    "drv.cm_spread_10y": "10 年 CMBS 利差",
    "drv.dispersion_bp": "个券离散度",
    "drv.rung_median_5_10y": "5-10 年档中位利差",
}

# 宏观核心指标（与 macro_snapshot.py 同一组，取最新值做新鲜度参照）
MACRO_SCALARS = ("BRENT", "GOLD", "US_TREASURY_10Y", "USD_CNY", "WTI", "NATURAL_GAS", "BTC")

# journal 产物登记表：(key, 人话标签, 目录, 文件名日期正则, 节奏)
# 节奏：daily=每个自然日；cn_trade=A股交易日；us_trade=美股交易日（文件日落盘约为周二至周六）；
#       tue_fri_sun=周二/五/日；weekly=每周；report=只报告不判 stale
# 注：产业链日报（0700 自动化）与盘前简报均已停用，按用户口径不纳入扫描范围。
JOURNAL_PRODUCTS = [
    ("geo_daily", "地缘日报", "journal/地缘宏观", r"geopolitical_daily_(\d{4}-\d{2}-\d{2})\.md$", "daily"),
    ("trend_review", "趋势复盘", "journal/趋势复盘", r"^(\d{4}-\d{2}-\d{2})趋势复盘\.md$", "cn_trade"),
    ("usmarket_daily", "美股观察池日报", "journal/趋势复盘", r"^(\d{4}-\d{2}-\d{2})美股观察池日报\.md$", "us_trade"),
    ("ai_daily", "AI 日报", "journal/产业跟踪", r"ai_daily_(\d{4}-\d{2}-\d{2})\.md$", "tue_fri_sun"),
    ("weekly_review", "周复盘", "journal/日周报", r"^(\d{4}-\d{2}-\d{2})周复盘\.md$", "weekly"),
    ("trade_plan", "交易计划", "journal/交易计划", r"^(\d{4}-\d{2}-\d{2})交易计划\.md$", "report"),
]

_SEV_ORDER = {"high": 0, "medium": 1, "low": 2}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
class JsonEncoder(json.JSONEncoder):
    def default(self, o: Any) -> Any:
        if isinstance(o, (date, datetime)):
            return o.isoformat()
        if isinstance(o, Decimal):
            return float(o)
        return super().default(o)


def iso_date(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid date {value!r}; expected YYYY-MM-DD") from exc


def resolve_window(args: argparse.Namespace) -> Tuple[str, str]:
    if args.start and args.end:
        return args.start, args.end
    end = date.fromisoformat(args.end) if args.end else date.today()
    start = end - timedelta(days=args.days - 1)
    if args.start:
        start = date.fromisoformat(args.start)
    return start.isoformat(), end.isoformat()


def _sig(domain: str, rule_id: str, severity: str, title: str, evidence: str,
         observed: Any = None, threshold: Any = None, as_of: Optional[str] = None) -> Dict[str, Any]:
    return {
        "domain": domain,
        "rule_id": rule_id,
        "severity": severity,
        "title": title,
        "evidence": evidence,
        "observed": observed,
        "threshold": threshold,
        "as_of": as_of,
    }


def _unavailable(reason: str) -> Dict[str, Any]:
    return {"available": False, "reason": reason, "signals": []}


def _rows(cur) -> List[Dict[str, Any]]:
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _lag_days(latest: Optional[date], end: date) -> Optional[int]:
    if latest is None:
        return None
    return (end - latest).days


# ---------------------------------------------------------------------------
# 交易日历（PG stock_trade_cal；失败时退化为周一~周五启发式）
# ---------------------------------------------------------------------------
def load_trade_days(conn, start: date, end: date) -> Optional[set]:
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT cal_date, is_open FROM stock_trade_cal WHERE cal_date >= %s AND cal_date <= %s",
            (start - timedelta(days=20), end),
        )
        days = set()
        for raw, is_open in cur.fetchall():
            s = str(raw).replace("-", "")
            d = date(int(s[:4]), int(s[4:6]), int(s[6:8]))
            if int(is_open) == 1:
                days.add(d)
        return days
    except Exception:
        return None


def expected_fresh(cadence: str, latest: date, end: date, trade_days: Optional[set]) -> bool:
    """latest 是否满足节奏要求。trade_days 为 None 时退化为周一~周五启发式。

    end 为今天时只要求 end 之前的排期日：当日产物可能还没到发布时点
    （如 19:00 的复盘在 08:00 扫描时不该被判滞后）。历史回扫（end 早于今天）
    则严格要求，end 当天的产物必须存在。
    """
    if latest >= end:
        return True
    inclusive_end = end if end < date.today() else end - timedelta(days=1)
    cursor = latest + timedelta(days=1)
    while cursor <= inclusive_end:
        if cadence == "daily":
            return False
        if cadence in ("cn_trade", "us_trade"):
            if trade_days is not None:
                if cursor in trade_days:
                    return False
            elif cursor.weekday() < 5:
                return False
        elif cadence == "tue_fri_sun":
            if cursor.weekday() in (1, 4, 6):
                return False
        elif cadence == "weekly":
            if (end - latest).days > 8:
                return False
        cursor += timedelta(days=1)
    return True


# ---------------------------------------------------------------------------
# 探测：journals（时序产物新鲜度）
# ---------------------------------------------------------------------------
def probe_journals(vault: Path, window: Dict[str, Any], trade_days: Optional[set]) -> Dict[str, Any]:
    end = date.fromisoformat(window["end"])
    products = []
    signals: List[Dict[str, Any]] = []
    for key, label, rel, pattern, cadence in JOURNAL_PRODUCTS:
        folder = vault / rel
        latest: Optional[date] = None
        latest_file: Optional[str] = None
        if folder.is_dir():
            rx = re.compile(pattern)
            for name in os.listdir(folder):
                m = rx.search(name)
                if not m:
                    continue
                try:
                    d = date.fromisoformat(m.group(1))
                except ValueError:
                    continue
                if latest is None or d > latest:
                    latest, latest_file = d, name
        lag = _lag_days(latest, end)
        fresh = None
        if latest is not None and cadence != "report":
            fresh = expected_fresh(cadence, latest, end, trade_days)
        products.append({
            "key": key, "label": label, "dir": rel, "cadence": cadence,
            "latest_date": latest.isoformat() if latest else None,
            "latest_file": latest_file, "lag_days": lag, "fresh": fresh,
        })
        if latest is None:
            signals.append(_sig("journals", "JOURNAL_MISSING", "low",
                                f"{label}：目录内未找到任何产物", f"目录 {rel} 无匹配文件"))
        elif cadence != "report" and fresh is False:
            if lag is not None and lag > RULES["journal_dormant_days"]:
                signals.append(_sig("journals", "JOURNAL_DORMANT", "low",
                                    f"{label}长期未更新（{lag} 天），疑似停更或迁移",
                                    f"最新 {latest.isoformat()}（{latest_file}）",
                                    observed=lag, threshold=RULES["journal_dormant_days"],
                                    as_of=latest.isoformat()))
            else:
                signals.append(_sig("journals", "JOURNAL_STALE", "medium",
                                    f"{label}未按节奏更新（滞后 {lag} 天）",
                                    f"节奏={cadence}，最新 {latest.isoformat()}（{latest_file}）",
                                    observed=lag, as_of=latest.isoformat()))
    return {"available": True, "products": products, "signals": signals}


# ---------------------------------------------------------------------------
# 探测：site_deck（站点卡组与静态产物新鲜度）
# ---------------------------------------------------------------------------
def probe_site_deck(vault: Path, window: Dict[str, Any]) -> Dict[str, Any]:
    now = datetime.now().astimezone()
    signals: List[Dict[str, Any]] = []
    deck_path = vault / "site" / "data" / "status-deck.json"
    deck: Dict[str, Any] = {"path": str(deck_path.relative_to(vault)), "exists": deck_path.exists()}
    if deck_path.exists():
        try:
            payload = json.loads(deck_path.read_text(encoding="utf-8"))
            gen = payload.get("generated_at")
            deck["generated_at"] = gen
            deck["target_date"] = payload.get("target_date")
            if gen:
                try:
                    gen_dt = datetime.fromisoformat(str(gen))
                    if gen_dt.tzinfo is None:
                        gen_dt = gen_dt.astimezone()
                    hours = (now - gen_dt).total_seconds() / 3600
                    deck["age_hours"] = round(hours, 1)
                    if hours > RULES["deck_stale_hours_high"]:
                        signals.append(_sig("site_deck", "DECK_STALE", "high",
                                            f"站点卡组 {hours:.0f} 小时未刷新",
                                            f"generated_at={gen}", observed=round(hours, 1),
                                            threshold=RULES["deck_stale_hours_high"]))
                    elif hours > RULES["deck_stale_hours_medium"]:
                        signals.append(_sig("site_deck", "DECK_STALE", "medium",
                                            f"站点卡组 {hours:.0f} 小时未刷新",
                                            f"generated_at={gen}", observed=round(hours, 1),
                                            threshold=RULES["deck_stale_hours_medium"]))
                except ValueError:
                    deck["age_hours"] = None
        except Exception as exc:
            deck["parse_error"] = str(exc)
    else:
        signals.append(_sig("site_deck", "DECK_MISSING", "high", "站点卡组文件缺失", str(deck_path)))

    extras = []
    for rel in ("site/data/earnings", "site/data/earnings-report"):
        folder = vault / rel
        if not folder.is_dir():
            continue
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".json"):
                continue
            mtime = datetime.fromtimestamp((folder / name).stat().st_mtime).astimezone()
            extras.append({
                "file": f"{rel}/{name}",
                "mtime": mtime.isoformat(timespec="seconds"),
                "age_hours": round((now - mtime).total_seconds() / 3600, 1),
            })
    return {"available": True, "deck": deck, "data_files": extras, "signals": signals}


# ---------------------------------------------------------------------------
# PG 类探测
# ---------------------------------------------------------------------------
def _theme_names(conn) -> Dict[str, str]:
    try:
        cur = conn.cursor()
        cur.execute("SELECT theme_id, name FROM theme_registry")
        return {tid: name for tid, name in cur.fetchall()}
    except Exception:
        return {}


def probe_earnings_report(conn, window: Dict[str, Any]) -> Dict[str, Any]:
    start, end = window["start"], window["end"]
    cur = conn.cursor()
    cur.execute("SELECT max(period), max(evidence_ann_date), max(judged_at), count(*) FROM qreport_verdict")
    period, max_ann, max_judged, total = cur.fetchone()
    if period is None:
        return _unavailable("qreport_verdict 为空")

    def dist(sql: str, args: Tuple[Any, ...]) -> Dict[str, int]:
        cur.execute(sql, args)
        return {str(k) if k is not None else "null": int(v) for k, v in cur.fetchall()}

    tier_dist = dist("SELECT tier, count(*) FROM qreport_verdict WHERE period=%s GROUP BY 1", (period,))
    quality_dist = dist("SELECT quality_call, count(*) FROM qreport_verdict WHERE period=%s GROUP BY 1", (period,))
    fulfill_dist = dist("SELECT fulfillment, count(*) FROM qreport_verdict WHERE period=%s GROUP BY 1", (period,))

    cur.execute(
        "SELECT * FROM qreport_verdict WHERE period=%s AND substr(judged_at,1,10) >= %s AND substr(judged_at,1,10) <= %s",
        (period, start, end),
    )
    in_window = _rows(cur)
    win_tier: Dict[str, int] = {}
    for r in in_window:
        win_tier[str(r.get("tier"))] = win_tier.get(str(r.get("tier")), 0) + 1

    names = _theme_names(conn)
    signals: List[Dict[str, Any]] = []

    def cluster(rows: Iterable[Dict[str, Any]], key: str, values: Tuple[str, ...],
                n: int, rule: str, sev: str, label: str) -> None:
        buckets: Dict[str, List[str]] = {}
        for r in rows:
            if str(r.get(key)) in values and r.get("theme_id"):
                # 未归主线的个股不构成「主线聚簇」，只进计数不进信号
                tid = str(r["theme_id"])
                buckets.setdefault(tid, []).append(str(r.get("ts_code")))
        for tid, codes in buckets.items():
            if len(codes) >= n:
                tname = names.get(tid, tid)
                signals.append(_sig("earnings_report", rule, sev,
                                    f"业绩报告窗口内「{tname}」{label}聚簇 {len(codes)} 只",
                                    f"{label}标的：{', '.join(sorted(codes))}",
                                    observed=len(codes), threshold=n, as_of=end))

    cluster(in_window, "tier", ("剔除",), RULES["er_out_cluster_n"],
            "ER_OUT_CLUSTER", "high", "剔除档")
    cluster(in_window, "quality_call", ("虚高", "存疑"), RULES["er_quality_cluster_n"],
            "ER_QUALITY_CLUSTER", "medium", "质量存疑/虚高")
    cluster(in_window, "fulfillment", ("低于预告", "落区间下沿"), RULES["er_miss_cluster_n"],
            "ER_MISS_CLUSTER", "medium", "兑现低于预告")

    cur.execute(
        "SELECT theme_id, direction, confidence, evidence_member_n FROM qreport_theme_trend "
        "WHERE period=%s ORDER BY judged_at DESC",
        (period,),
    )
    trends = _rows(cur)
    seen: set = set()
    trend_list = []
    for t in trends:
        tid = str(t["theme_id"])
        if tid in seen:
            continue
        seen.add(tid)
        trend_list.append({
            "theme_id": tid, "theme": names.get(tid, tid),
            "direction": t["direction"], "confidence": t["confidence"],
            "members": t["evidence_member_n"],
        })
    down = [t for t in trend_list if t["direction"] == "向下" and (t["members"] or 0) >= 2]
    for t in down[:5]:
        signals.append(_sig("earnings_report", "ER_THEME_DOWN", "medium",
                            f"业绩报告主线「{t['theme']}」趋势判向下",
                            f"样本 {t['members']} 只，置信 {t['confidence']}",
                            as_of=end))

    judged_date = str(max_judged)[:10] if max_judged else None
    lag = _lag_days(date.fromisoformat(judged_date), date.fromisoformat(end)) if judged_date else None
    if lag is not None and lag > RULES["er_stale_days"]:
        signals.append(_sig("earnings_report", "ER_STALE", "medium",
                            f"业绩报告判分 {lag} 天未更新",
                            f"最近 judged_at={max_judged}", observed=lag,
                            threshold=RULES["er_stale_days"], as_of=judged_date))

    return {
        "available": True,
        "period": period,
        "as_of_ann_date": max_ann,
        "last_judged_at": str(max_judged) if max_judged else None,
        "totals": {"verdicts": int(total), "tier": tier_dist,
                   "quality_call": quality_dist, "fulfillment": fulfill_dist},
        "in_window": {"judged": len(in_window), "tier": win_tier},
        "theme_trends": trend_list,
        "signals": signals,
    }


def probe_earnings_forecast(conn, window: Dict[str, Any], trade_days: Optional[set]) -> Dict[str, Any]:
    start, end = window["start"], window["end"]
    cur = conn.cursor()
    cur.execute("SELECT max(ann_date), count(*) FROM forecast_cache")
    max_ann, total_ann = cur.fetchone()
    if max_ann is None:
        return _unavailable("forecast_cache 为空")

    def ymd(d: str) -> str:
        return d.replace("-", "")

    cur.execute(
        "SELECT type, count(*) FROM forecast_cache WHERE ann_date >= %s AND ann_date <= %s GROUP BY 1",
        (ymd(start), ymd(end)),
    )
    type_dist = {str(k or "未标注"): int(v) for k, v in cur.fetchall()}
    pos = sum(v for k, v in type_dist.items() if k in FORECAST_POSITIVE)
    neg = sum(v for k, v in type_dist.items() if k in FORECAST_NEGATIVE)

    cur.execute("SELECT max(period) FROM forecast_verdict")
    period = cur.fetchone()[0]
    win_verdicts: List[Dict[str, Any]] = []
    if period:
        cur.execute(
            "SELECT * FROM forecast_verdict WHERE period=%s AND substr(judged_at,1,10) >= %s AND substr(judged_at,1,10) <= %s",
            (period, start, end),
        )
        win_verdicts = _rows(cur)

    names = _theme_names(conn)
    signals: List[Dict[str, Any]] = []
    strong: Dict[str, List[str]] = {}
    for r in win_verdicts:
        if str(r.get("tier")) == "强":
            strong.setdefault(str(r.get("theme_id") or "未归主线"), []).append(str(r.get("ts_code")))
    for tid, codes in strong.items():
        if len(codes) >= RULES["ef_strong_cluster_n"]:
            tname = names.get(tid, tid)
            signals.append(_sig("earnings_forecast", "EF_STRONG_CLUSTER", "medium",
                                f"业绩预告窗口内「{tname}」强档聚簇 {len(codes)} 只",
                                f"强档标的：{', '.join(sorted(codes))}",
                                observed=len(codes), threshold=RULES["ef_strong_cluster_n"], as_of=end))
    if neg >= RULES["ef_warn_min_n"] and neg >= RULES["ef_warn_ratio"] * max(pos, 1):
        signals.append(_sig("earnings_forecast", "EF_WARN_SPIKE", "high",
                            f"窗口内负向业绩预告 {neg} 条，为正向 {pos} 条的 {neg / max(pos, 1):.1f} 倍",
                            f"类型分布：{json.dumps(type_dist, ensure_ascii=False)}",
                            observed=neg, threshold=f">={RULES['ef_warn_min_n']} 且 >={RULES['ef_warn_ratio']}x 正向",
                            as_of=end))

    trend_list: List[Dict[str, Any]] = []
    if period:
        cur.execute(
            "SELECT theme_id, direction, confidence, evidence_member_n FROM forecast_theme_trend "
            "WHERE period=%s ORDER BY judged_at DESC",
            (period,),
        )
        seen2: set = set()
        for t in _rows(cur):
            tid = str(t["theme_id"])
            if tid in seen2:
                continue
            seen2.add(tid)
            trend_list.append({"theme_id": tid, "theme": names.get(tid, tid),
                               "direction": t["direction"], "confidence": t["confidence"],
                               "members": t["evidence_member_n"]})
    for t in [x for x in trend_list if x["direction"] == "向下" and (x["members"] or 0) >= 2][:5]:
        signals.append(_sig("earnings_forecast", "EF_THEME_DOWN", "medium",
                            f"业绩预告主线「{t['theme']}」趋势判向下",
                            f"样本 {t['members']} 只，置信 {t['confidence']}", as_of=end))

    try:
        latest_ann = date(int(max_ann[:4]), int(max_ann[4:6]), int(max_ann[6:8]))
        if not expected_fresh("cn_trade", latest_ann, date.fromisoformat(end) - timedelta(days=0), trade_days):
            # 预告披露本身有季节节奏，滞后只在超阈值时提示
            lag_trade = RULES["ef_stale_trade_days"]
            cursor = latest_ann + timedelta(days=1)
            stale_count = 0
            end_d = date.fromisoformat(end)
            while cursor <= end_d:
                if trade_days is None:
                    if cursor.weekday() < 5:
                        stale_count += 1
                elif cursor in trade_days:
                    stale_count += 1
                cursor += timedelta(days=1)
            if stale_count > lag_trade:
                signals.append(_sig("earnings_forecast", "EF_STALE", "low",
                                    f"预告披露已 {stale_count} 个交易日无新增（淡季或断采）",
                                    f"最近 ann_date={max_ann}", observed=stale_count,
                                    threshold=lag_trade, as_of=max_ann))
    except Exception:
        pass

    return {
        "available": True,
        "period": period,
        "as_of_ann_date": max_ann,
        "total_announced": int(total_ann),
        "in_window": {
            "announced": sum(type_dist.values()),
            "type_dist": type_dist,
            "positive": pos,
            "negative": neg,
            "verdicts_judged": len(win_verdicts),
        },
        "theme_trends": trend_list,
        "signals": signals,
    }


def probe_macro(conn, window: Dict[str, Any]) -> Dict[str, Any]:
    start, end = window["start"], window["end"]
    cur = conn.cursor()
    cur.execute("SELECT max(snapshot_date) FROM macro_daily_snapshots")
    max_snap = cur.fetchone()[0]
    if max_snap is None:
        return _unavailable("macro_daily_snapshots 为空")
    # 当天快照尚未到采集时点：新鲜度与缺日判定只考到「已到期」的日期
    due_end = min(date.fromisoformat(end), date.today() - timedelta(days=1))
    cur.execute(
        "SELECT snapshot_date FROM macro_daily_snapshots WHERE snapshot_date >= %s AND snapshot_date <= %s",
        (start, due_end),
    )
    have_days = {r[0].isoformat() for r in cur.fetchall()}
    cursor = date.fromisoformat(start)
    missing = []
    while cursor <= due_end:
        if cursor.isoformat() not in have_days:
            missing.append(cursor.isoformat())
        cursor += timedelta(days=1)

    cur.execute("SELECT data FROM macro_daily_snapshots WHERE snapshot_date=%s ORDER BY fetched_at DESC LIMIT 1", (max_snap,))
    row = cur.fetchone()
    latest_values: Dict[str, Any] = {}
    if row and row[0]:
        data = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        for key in MACRO_SCALARS:
            node = data.get(key)
            if isinstance(node, dict):
                latest_values[key] = node.get("value", node.get("price", node))
            elif node is not None:
                latest_values[key] = node

    lag = max(0, (due_end - max_snap).days)
    signals: List[Dict[str, Any]] = []
    if lag is not None and lag > RULES["macro_stale_days"]:
        signals.append(_sig("macro", "MACRO_STALE", "medium",
                            f"宏观快照滞后 {lag} 天",
                            f"最近 snapshot_date={max_snap.isoformat()}", observed=lag,
                            threshold=RULES["macro_stale_days"], as_of=max_snap.isoformat()))
    if missing:
        signals.append(_sig("macro", "MACRO_GAP", "low",
                            f"窗口内宏观快照缺 {len(missing)} 天",
                            f"缺：{', '.join(missing)}", observed=len(missing), as_of=end))
    return {
        "available": True,
        "as_of": max_snap.isoformat(),
        "lag_days": lag,
        "latest_values": latest_values,
        "missing_days_in_window": missing,
        "note": "区间变动与数据健康（卡值/缺日/中国宏观滞后）归 macro_snapshot.py，本探测只管新鲜度与最新读数",
        "signals": signals,
    }


def probe_trend_review(conn, window: Dict[str, Any], trade_days: Optional[set]) -> Dict[str, Any]:
    end_d = date.fromisoformat(window["end"])
    cur = conn.cursor()
    cur.execute("SELECT max(trade_date) FROM dms_extreme_daily")
    t_max = cur.fetchone()[0]
    if t_max is None:
        return _unavailable("dms_extreme_daily 为空")

    cur.execute("SELECT * FROM dms_extreme_daily WHERE trade_date=%s", (t_max,))
    ext = _rows(cur)[0]
    cur.execute("SELECT * FROM dms_extreme_daily WHERE trade_date < %s ORDER BY trade_date DESC LIMIT 1", (t_max,))
    ext_prev_rows = _rows(cur)
    ext_prev = ext_prev_rows[0] if ext_prev_rows else None

    cur.execute("SELECT * FROM dms_concentration_daily WHERE trade_date=%s", (t_max,))
    conc_rows = _rows(cur)
    conc = conc_rows[0] if conc_rows else None
    cur.execute("SELECT * FROM dms_concentration_daily WHERE trade_date < %s ORDER BY trade_date DESC LIMIT 1", (t_max,))
    conc_prev_rows = _rows(cur)
    conc_prev = conc_prev_rows[0] if conc_prev_rows else None

    cur.execute(
        "SELECT trade_date, rzye_yi FROM dms_extreme_daily ORDER BY trade_date DESC LIMIT %s",
        (RULES["tr_margin_down_days"],),
    )
    rzye_series = [(r["trade_date"], r["rzye_yi"]) for r in _rows(cur)]

    cur.execute("SELECT stars, count(*) FROM theme_daily_state WHERE trade_date=%s GROUP BY 1", (t_max,))
    stars_dist = {str(k): int(v) for k, v in cur.fetchall()}
    cur.execute("SELECT state, count(*) FROM theme_daily_state WHERE trade_date=%s GROUP BY 1", (t_max,))
    state_dist = {str(k): int(v) for k, v in cur.fetchall()}
    cur.execute(
        "SELECT raw_theme_name, state, state_prev, stars FROM theme_daily_state "
        "WHERE trade_date=%s AND state IS DISTINCT FROM state_prev",
        (t_max,),
    )
    transitions = _rows(cur)
    # 前一交易日 ★★★ 数
    cur.execute(
        "SELECT count(*) FROM theme_daily_state WHERE trade_date < %s AND stars=3 "
        "GROUP BY trade_date ORDER BY trade_date DESC LIMIT 1",
        (t_max,),
    )
    prev_star3_rows = cur.fetchall()
    star3_now = int(stars_dist.get("3", 0))
    star3_prev = int(prev_star3_rows[0][0]) if prev_star3_rows else None

    signals: List[Dict[str, Any]] = []
    as_of = t_max.isoformat()

    lds = ext.get("limit_down_share")
    if lds is not None:
        if lds >= RULES["tr_limit_down_high"]:
            signals.append(_sig("trend_review", "TR_LIMIT_DOWN", "high",
                                f"跌停占比 {lds:.2f}%（恐慌级）",
                                f"trade_date={as_of}，limit_down_share={lds}%",
                                observed=lds, threshold=RULES["tr_limit_down_high"], as_of=as_of))
        elif lds >= RULES["tr_limit_down_medium"]:
            signals.append(_sig("trend_review", "TR_LIMIT_DOWN", "medium",
                                f"跌停占比 {lds:.2f}% 抬升",
                                f"trade_date={as_of}，limit_down_share={lds}%",
                                observed=lds, threshold=RULES["tr_limit_down_medium"], as_of=as_of))
    lus = ext.get("limit_up_share")
    if lus is not None and lus >= RULES["tr_limit_up_hot"]:
        signals.append(_sig("trend_review", "TR_LIMIT_UP_HOT", "medium",
                            f"涨停占比 {lus:.2f}%（情绪过热参考）",
                            f"trade_date={as_of}，limit_up_share={lus}%",
                            observed=lus, threshold=RULES["tr_limit_up_hot"], as_of=as_of))
    amt_ratio = ext.get("amt_ratio_5_20")
    if amt_ratio is not None:
        if amt_ratio >= RULES["tr_amt_spike"]:
            signals.append(_sig("trend_review", "TR_AMT_SPIKE", "medium",
                                f"5/20 日成交额比 {amt_ratio:.2f}（显著放量）",
                                f"trade_date={as_of}", observed=amt_ratio,
                                threshold=RULES["tr_amt_spike"], as_of=as_of))
        elif amt_ratio <= RULES["tr_amt_shrink"]:
            signals.append(_sig("trend_review", "TR_AMT_SHRINK", "medium",
                                f"5/20 日成交额比 {amt_ratio:.2f}（显著缩量）",
                                f"trade_date={as_of}", observed=amt_ratio,
                                threshold=RULES["tr_amt_shrink"], as_of=as_of))
    if conc and conc_prev and conc.get("cr_5pct") is not None and conc_prev.get("cr_5pct") is not None:
        jump = conc["cr_5pct"] - conc_prev["cr_5pct"]  # 百分数单位，差值即 pp
        if abs(jump) >= RULES["tr_cr_jump_pp"]:
            signals.append(_sig("trend_review", "TR_CR_JUMP", "medium",
                                f"头部集中度 CR5 单日 {'+' if jump > 0 else ''}{jump:.1f}pp",
                                f"{conc_prev['trade_date']}={conc_prev['cr_5pct']:.1f}% → {as_of}={conc['cr_5pct']:.1f}%",
                                observed=round(jump, 2), threshold=RULES["tr_cr_jump_pp"], as_of=as_of))
    if conc and conc_prev and conc.get("env_bucket") and conc_prev.get("env_bucket") \
            and conc["env_bucket"] != conc_prev["env_bucket"]:
        signals.append(_sig("trend_review", "TR_ENV_CHANGE", "low",
                            f"成交额环境分档切换：{conc_prev['env_bucket']} → {conc['env_bucket']}",
                            f"amt_env_ratio={conc.get('amt_env_ratio')}", as_of=as_of))
    if star3_prev is not None and abs(star3_now - star3_prev) >= RULES["tr_star3_swing"]:
        signals.append(_sig("trend_review", "TR_STAR3_SWING", "medium",
                            f"★★★ 主线数单日 {star3_prev} → {star3_now}",
                            f"trade_date={as_of}", observed=star3_now, as_of=as_of))
    if len(transitions) >= RULES["tr_transition_n"]:
        sample = "；".join(f"{t['raw_theme_name']}:{t['state_prev']}→{t['state']}" for t in transitions[:5])
        signals.append(_sig("trend_review", "TR_TRANSITION", "medium",
                            f"主线状态集中迁移 {len(transitions)} 条",
                            sample, observed=len(transitions),
                            threshold=RULES["tr_transition_n"], as_of=as_of))
    if len(rzye_series) >= RULES["tr_margin_down_days"]:
        vals = [v for _, v in rzye_series if v is not None]
        if len(vals) >= RULES["tr_margin_down_days"] and all(
                vals[i] < vals[i + 1] for i in range(len(vals) - 1)):
            days = "、".join(str(d) for d, _ in rzye_series)
            signals.append(_sig("trend_review", "TR_MARGIN_DOWN", "medium",
                                f"融资余额连续 {len(vals)} 个交易日下降",
                                f"交易日：{days}；最新 rzye_yi={vals[0]}",
                                observed=len(vals), threshold=RULES["tr_margin_down_days"], as_of=as_of))
    if trade_days is not None and not expected_fresh("cn_trade", t_max, end_d, trade_days):
        signals.append(_sig("trend_review", "TR_STALE", "high",
                            "复盘机判数据未覆盖最近交易日",
                            f"dms 最新 trade_date={as_of}", as_of=as_of))

    return {
        "available": True,
        "as_of": as_of,
        "readings": {
            "index_close": ext.get("index_close"),
            "index_dd250": ext.get("index_dd250"),
            "index_high20": ext.get("index_high20"),
            "limit_up_share": lus,
            "limit_down_share": lds,
            "breadth_ma20": ext.get("breadth_ma20"),
            "amt_ratio_5_20": amt_ratio,
            "new_low_share": ext.get("new_low_share"),
            "median_dd250": ext.get("median_dd250"),
            "margin_bp": ext.get("margin_bp"),
            "rzye_yi": ext.get("rzye_yi"),
            "rzye_chg20": ext.get("rzye_chg20"),
            "cr_1pct": conc.get("cr_1pct") if conc else None,
            "cr_5pct": conc.get("cr_5pct") if conc else None,
            "amt_env_ratio": conc.get("amt_env_ratio") if conc else None,
            "env_bucket": conc.get("env_bucket") if conc else None,
            "themes_total": sum(state_dist.values()),
            "stars_dist": stars_dist,
            "state_dist": state_dist,
            "star3_prev_trade_day": star3_prev,
        },
        "transitions": transitions[:20],
        "signals": signals,
    }


def probe_gpu(conn, window: Dict[str, Any]) -> Dict[str, Any]:
    start, end = window["start"], window["end"]
    end_d = date.fromisoformat(end)
    cur = conn.cursor()
    cur.execute("SELECT max(obs_date) FROM gpu_price_observations")
    px_max = cur.fetchone()[0]
    if px_max is None:
        return _unavailable("gpu_price_observations 为空")

    # 价格：on_demand 口径，逐型号最新中位数 vs 7 天前（最近可得日）
    cur.execute(
        "SELECT gpu_model, obs_date, percentile_cont(0.5) WITHIN GROUP (ORDER BY price_usd_gpu_hour) AS med "
        "FROM gpu_price_observations WHERE price_type='on_demand' AND obs_date >= %s "
        "GROUP BY gpu_model, obs_date",
        (px_max - timedelta(days=10),),
    )
    by_model: Dict[str, List[Tuple[date, float]]] = {}
    for r in cur.fetchall():
        by_model.setdefault(r[0], []).append((r[1], float(r[2])))
    prices: List[Dict[str, Any]] = []
    signals: List[Dict[str, Any]] = []
    for model, series in sorted(by_model.items()):
        series.sort()
        latest_d, latest_v = series[-1]
        ref_target = latest_d - timedelta(days=7)
        ref = None
        for d, v in series:
            if d <= ref_target:
                ref = (d, v)
        pct = None
        if ref and ref[1]:
            pct = (latest_v - ref[1]) / ref[1] * 100
        prices.append({"model": model, "as_of": latest_d.isoformat(),
                       "price": round(latest_v, 4), "ref_date": ref[0].isoformat() if ref else None,
                       "chg_7d_pct": round(pct, 2) if pct is not None else None})
        if pct is not None and abs(pct) >= RULES["gpu_price_7d_pct"]:
            signals.append(_sig("gpu", "GPU_PRICE_7D", "medium",
                                f"{model} 按需价 7 日 {'+' if pct > 0 else ''}{pct:.1f}%",
                                f"{ref[0]}={ref[1]:.4f} → {latest_d}={latest_v:.4f} USD/GPU·h（on_demand 中位）",
                                observed=round(pct, 2), threshold=RULES["gpu_price_7d_pct"],
                                as_of=latest_d.isoformat()))

    # 供给：可售张数按型号 7 日变动
    cur.execute(
        "SELECT gpu_model, obs_date, sum(available_gpu_count) AS avail "
        "FROM gpu_supply_observations WHERE obs_date >= %s GROUP BY gpu_model, obs_date",
        (px_max - timedelta(days=10),),
    )
    sup_model: Dict[str, List[Tuple[date, float]]] = {}
    for r in cur.fetchall():
        sup_model.setdefault(r[0], []).append((r[1], float(r[2] or 0)))
    supply: List[Dict[str, Any]] = []
    for model, series in sorted(sup_model.items()):
        series.sort()
        latest_d, latest_v = series[-1]
        ref_target = latest_d - timedelta(days=7)
        ref = None
        for d, v in series:
            if d <= ref_target:
                ref = (d, v)
        pct = None
        if ref and ref[1]:
            pct = (latest_v - ref[1]) / ref[1] * 100
        supply.append({"model": model, "as_of": latest_d.isoformat(),
                       "available": int(latest_v), "ref_date": ref[0].isoformat() if ref else None,
                       "chg_7d_pct": round(pct, 2) if pct is not None else None})
        if pct is not None and abs(pct) >= RULES["gpu_supply_7d_pct"] \
                and ref and ref[1] >= RULES["gpu_supply_min_ref"]:
            signals.append(_sig("gpu", "GPU_SUPPLY_7D", "medium",
                                f"{model} 可售张数 7 日 {'+' if pct > 0 else ''}{pct:.0f}%",
                                f"{ref[0]}={int(ref[1])} → {latest_d}={int(latest_v)} 张",
                                observed=round(pct, 1), threshold=RULES["gpu_supply_7d_pct"],
                                as_of=latest_d.isoformat()))

    # 告警表穿透（告警本身即规则产物，原样透传）
    cur.execute(
        "SELECT obs_date, gpu_model, rule_id, label, direction, metric, observed, threshold "
        "FROM gpu_alerts WHERE obs_date >= %s AND obs_date <= %s ORDER BY obs_date DESC",
        (start, end),
    )
    alerts = _rows(cur)
    for a in alerts:
        obs = float(a["observed"]) if a["observed"] is not None else None
        thr = float(a["threshold"]) if a["threshold"] is not None else None
        sev = "medium"
        if obs is not None and thr not in (None, 0) and abs(obs) >= RULES["gpu_alert_ratio_high"] * abs(thr):
            sev = "high"
        signals.append(_sig("gpu", f"GPU_ALERT_{str(a['rule_id']).upper()}",
                            sev,
                            f"{a['gpu_model']} {a['label']}（{a['direction']}）",
                            f"{a['obs_date']} {a['metric']} 实测 {obs} vs 阈值 {thr}",
                            observed=obs, threshold=thr, as_of=str(a["obs_date"])))

    # token 应用榜：最新日 top5 份额
    cur.execute("SELECT max(obs_date) FROM token_app_observations")
    tok_max = cur.fetchone()[0]
    top_apps: List[Dict[str, Any]] = []
    if tok_max is not None:
        cur.execute(
            "SELECT app_title, app_slug, total_tokens, total_requests FROM token_app_observations "
            "WHERE obs_date=%s ORDER BY total_tokens DESC NULLS LAST LIMIT 8",
            (tok_max,),
        )
        rows = _rows(cur)
        total_tokens = sum(float(r["total_tokens"] or 0) for r in rows) or None
        cur.execute(
            "SELECT sum(total_tokens) FROM token_app_observations WHERE obs_date=%s", (tok_max,))
        all_tokens = float(cur.fetchone()[0] or 0) or None
        for r in rows[:5]:
            share = (float(r["total_tokens"] or 0) / all_tokens * 100) if all_tokens else None
            top_apps.append({"app": r["app_title"] or r["app_slug"],
                             "tokens": int(r["total_tokens"] or 0),
                             "requests": int(r["total_requests"] or 0) if r["total_requests"] else None,
                             "share_pct": round(share, 1) if share is not None else None})
        if top_apps and top_apps[0]["share_pct"] is not None \
                and top_apps[0]["share_pct"] >= RULES["gpu_top1_share"]:
            signals.append(_sig("gpu", "GPU_TOKEN_TOP1", "low",
                                f"token 应用榜榜首「{top_apps[0]['app']}」份额 {top_apps[0]['share_pct']}%",
                                f"obs_date={tok_max}",
                                observed=top_apps[0]["share_pct"],
                                threshold=RULES["gpu_top1_share"], as_of=str(tok_max)))

    lag = _lag_days(px_max, end_d)
    if lag is not None and lag > RULES["gpu_stale_days"]:
        signals.append(_sig("gpu", "GPU_STALE", "medium",
                            f"GPU 价格观测滞后 {lag} 天",
                            f"最近 obs_date={px_max.isoformat()}", observed=lag,
                            threshold=RULES["gpu_stale_days"], as_of=px_max.isoformat()))

    return {
        "available": True,
        "as_of": px_max.isoformat(),
        "price_basis": "on_demand 中位",
        "prices": prices,
        "supply": supply,
        "alerts_in_window": alerts,
        "token_top_apps": top_apps,
        "token_apps_as_of": str(tok_max) if tok_max else None,
        "signals": signals,
    }


def probe_dc_credit(conn, window: Dict[str, Any]) -> Dict[str, Any]:
    end_d = date.fromisoformat(window["end"])
    cur = conn.cursor()
    cur.execute("SELECT max(asof_date) FROM dc_observations")
    dc_max = cur.fetchone()[0]
    if dc_max is None:
        return _unavailable("dc_observations 为空")
    cur.execute("SELECT count(*), count(DISTINCT issuer_parent_key) FROM dc_instruments")
    inst_n, issuer_n = cur.fetchone()

    readings: List[Dict[str, Any]] = []
    signals: List[Dict[str, Any]] = []
    for metric, label in DC_WATCH_METRICS.items():
        cur.execute(
            "SELECT asof_date, percentile_cont(0.5) WITHIN GROUP (ORDER BY value) AS med "
            "FROM dc_observations WHERE metric=%s AND asof_date >= %s "
            "GROUP BY asof_date ORDER BY asof_date",
            (metric, dc_max - timedelta(days=12)),
        )
        series = [(r[0], float(r[1])) for r in cur.fetchall() if r[1] is not None]
        if not series:
            continue
        latest_d, latest_v = series[-1]
        ref_target = latest_d - timedelta(days=5)
        ref = None
        for d, v in series:
            if d <= ref_target:
                ref = (d, v)
        delta = (latest_v - ref[1]) if ref else None
        readings.append({"metric": metric, "label": label, "as_of": latest_d.isoformat(),
                         "value": round(latest_v, 1), "ref_date": ref[0].isoformat() if ref else None,
                         "delta_5d": round(delta, 1) if delta is not None else None})
        if delta is not None and abs(delta) >= RULES["dc_move_medium_bp"]:
            sev = "high" if abs(delta) >= RULES["dc_move_high_bp"] else "medium"
            caveat = "；幅度偏大，先核数据采集是否回滚/跳变再当信号用" if sev == "high" else ""
            signals.append(_sig("dc_credit", "DC_SPREAD_MOVE", sev,
                                f"{label} 5 日 {'+' if delta > 0 else ''}{delta:.0f}bp{caveat}",
                                f"{ref[0]}={ref[1]:.0f} → {latest_d}={latest_v:.0f}（bp，个券中位）",
                                observed=round(delta, 1),
                                threshold=f"{RULES['dc_move_medium_bp']}/{RULES['dc_move_high_bp']}bp",
                                as_of=latest_d.isoformat()))

    cur.execute(
        "SELECT asof_date, subject, rule_id, criterion, observed, threshold, unit, detail "
        "FROM dc_events WHERE asof_date >= %s AND asof_date <= %s ORDER BY asof_date DESC",
        (window["start"], window["end"]),
    )
    events = _rows(cur)
    for e in events:
        signals.append(_sig("dc_credit", f"DC_EVENT_{str(e['rule_id']).upper()}", "medium",
                            f"{e['subject']} 触发 {e['criterion']}",
                            f"{e['asof_date']} 实测 {e['observed']}{e.get('unit') or ''} vs 阈值 {e['threshold']}；{e.get('detail') or ''}",
                            observed=float(e["observed"]) if e["observed"] is not None else None,
                            threshold=float(e["threshold"]) if e["threshold"] is not None else None,
                            as_of=str(e["asof_date"])))

    lag = _lag_days(dc_max, end_d)
    if lag is not None and lag > RULES["dc_stale_days"]:
        signals.append(_sig("dc_credit", "DC_STALE", "medium",
                            f"数据中心信用观测滞后 {lag} 天",
                            f"最近 asof_date={dc_max.isoformat()}", observed=lag,
                            threshold=RULES["dc_stale_days"], as_of=dc_max.isoformat()))

    return {
        "available": True,
        "as_of": dc_max.isoformat(),
        "instruments": int(inst_n),
        "issuers": int(issuer_n),
        "watch_metrics": readings,
        "events_in_window": events,
        "note": "利差单位 bp；IG 单日大跳变历史上有数据回滚假信号先例，高幅信号先核数据",
        "signals": signals,
    }


def probe_usmarket(vault: Path, window: Dict[str, Any], trade_days: Optional[set]) -> Dict[str, Any]:
    end_d = date.fromisoformat(window["end"])
    folder = vault / "RAW" / "crawlers" / "usmarket-report"
    signals: List[Dict[str, Any]] = []
    if not folder.is_dir():
        return _unavailable(f"目录不存在：{folder}")
    rx = re.compile(r"^us-(\d{4}-\d{2}-\d{2})\.json$")
    latest: Optional[date] = None
    latest_file: Optional[Path] = None
    for name in os.listdir(folder):
        m = rx.match(name)
        if not m:
            continue
        d = date.fromisoformat(m.group(1))
        if latest is None or d > latest:
            latest, latest_file = d, folder / name
    if latest is None or latest_file is None:
        return _unavailable("无 us-YYYY-MM-DD.json 文件")

    readings: Dict[str, Any] = {"file": str(latest_file.relative_to(vault))}
    try:
        payload = json.loads(latest_file.read_text(encoding="utf-8"))
        readings["type"] = payload.get("type")
        readings["data_date"] = payload.get("date")
        indices = payload.get("indices") or []
        idx_brief = []
        for item in indices:
            if not isinstance(item, dict):
                continue
            snap = item.get("snapshot") or {}
            name = item.get("ticker")
            chg = snap.get("change_pct")
            idx_brief.append({"ticker": name, "trade_date": snap.get("trade_date"),
                              "change_pct": chg, "trend_20d_pct": snap.get("trend_20d_pct")})
            if name and "QQQ" in str(name).upper() and chg is not None:
                try:
                    chg_f = float(chg)
                    if abs(chg_f) >= RULES["us_qqq_move_pct"]:
                        signals.append(_sig("usmarket", "US_QQQ_MOVE", "medium",
                                            f"QQQ 单日 {'+' if chg_f > 0 else ''}{chg_f:.2f}%",
                                            f"文件 {latest_file.name}，trade_date={snap.get('trade_date')}",
                                            observed=chg_f, threshold=RULES["us_qqq_move_pct"],
                                            as_of=latest.isoformat()))
                except (TypeError, ValueError):
                    pass
        readings["indices"] = idx_brief
        movers = payload.get("abnormal_moves") or {}
        if isinstance(movers, dict):
            drops = movers.get("drops") or []
            rises = movers.get("rises") or []
            readings["abnormal_moves"] = {"drops": len(drops), "rises": len(rises)}
            tickers = [f"{m.get('ticker')} {m.get('change_pct'):+.1f}%" for m in rises[:8]
                       if isinstance(m, dict) and m.get("change_pct") is not None]
            if tickers:
                readings["abnormal_rises_top"] = tickers
        else:
            readings["abnormal_moves"] = None
        groups = payload.get("groups") or {}
        readings["groups_n"] = len(groups) if isinstance(groups, (dict, list)) else None
    except Exception as exc:
        readings["parse_error"] = str(exc)

    if not expected_fresh("us_trade", latest, end_d, trade_days):
        lag = _lag_days(latest, end_d)
        signals.append(_sig("usmarket", "US_STALE", "medium",
                            f"美股观察池证据滞后 {lag} 天",
                            f"最新文件 {latest_file.name}", observed=lag, as_of=latest.isoformat()))
    return {"available": True, "as_of": latest.isoformat(), "readings": readings, "signals": signals}


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def _shrink(value: Any, max_list: int = 6, max_str: int = 220, depth: int = 0) -> Any:
    """compact 模式的裁剪：长列表只留前几项、长字符串截断，并留下"被截了多少"的痕迹。"""
    if isinstance(value, dict):
        if depth > 4:
            return {"_omitted_keys": len(value)}
        return {k: _shrink(v, max_list, max_str, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        head = [_shrink(v, max_list, max_str, depth + 1) for v in value[:max_list]]
        if len(value) > max_list:
            head.append({"_truncated": True, "total": len(value)})
        return head
    if isinstance(value, str) and len(value) > max_str:
        return value[:max_str] + "…"
    return value


def compact_output(out: Dict[str, Any]) -> Dict[str, Any]:
    """compact 模式：信号按 rule_id 归并、读数列表截断、去掉与各域重复的 all_signals。

    只影响体量，不改任何读数与阈值；同一条规则命中十几个型号时，归并成
    "n 条 + 两条样例"。要看全量就不带 --compact。
    """
    compact = dict(out)
    compact["parts"] = {}
    for name, part in out.get("parts", {}).items():
        signals = part.get("signals") or []
        if signals:
            part = dict(part)
            groups: Dict[str, Dict[str, Any]] = {}
            for s in signals:
                g = groups.setdefault(s["rule_id"], {
                    "rule_id": s["rule_id"], "severity": s.get("severity"),
                    "domain": s.get("domain"), "n": 0, "sample": []})
                g["n"] += 1
                # 同一规则内严重度不一致时取最高的
                if (_SEV_ORDER.get(s.get("severity"), 9)
                        < _SEV_ORDER.get(g.get("severity"), 9)):
                    g["severity"] = s.get("severity")
                if len(g["sample"]) < 2:
                    g["sample"].append(s.get("title"))
            part["signals"] = list(groups.values())
        compact["parts"][name] = _shrink(part)
    compact.pop("all_signals", None)  # 各域 signals 里已有，汇总份只是重复
    compact["compacted"] = True
    return compact


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="站点数据域探测器：新鲜度 + 窗口增量 + 机械异动信号")
    parser.add_argument("--start", "--since", dest="start", type=iso_date, default=None)
    parser.add_argument("--end", "--until", dest="end", type=iso_date, default=None)
    parser.add_argument("--days", type=int, default=2, help="未给 start 时，以 end 往前数 N 个自然日（默认 2）")
    parser.add_argument("--part", type=str, default=None,
                        help=f"逗号分隔，可选：{','.join(ALL_PARTS)}；默认全部")
    parser.add_argument("--vault", type=str, default=None, help="金库根目录（默认取 ALPHAVAULT_ROOT）")
    parser.add_argument("--indent", type=int, default=None)
    parser.add_argument("--compact", action="store_true",
                        help="证据包模式：信号按 rule_id 归并、读数列表截断（不改读数与阈值）")
    args = parser.parse_args(argv)

    if args.days < 1:
        print("--days 必须 >= 1", file=sys.stderr)
        return 2
    start, end = resolve_window(args)
    window = {"start": start, "end": end}

    # 金库根目录不写死在代码里（本机私有路径不入库）：--vault 或 ALPHAVAULT_ROOT
    vault_raw = args.vault or os.getenv("ALPHAVAULT_ROOT")
    vault = Path(vault_raw).expanduser() if vault_raw else None
    vault_ok = vault is not None and vault.is_dir()

    parts_req = tuple(p.strip() for p in args.part.split(",")) if args.part else ALL_PARTS
    unknown = [p for p in parts_req if p not in ALL_PARTS]
    if unknown:
        print(f"未知 part：{unknown}；可选 {ALL_PARTS}", file=sys.stderr)
        return 2

    out: Dict[str, Any] = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "window": window,
        "vault_root": str(vault) if vault is not None else None,
        "vault_found": vault_ok,
        "db": {"available": False},
        "parts": {},
    }

    # PG 连接（失败不硬退：文件类探测照常）
    conn = None
    if get_connection is not None:
        try:
            conn_ctx = get_connection()
            conn = conn_ctx.__enter__()
            out["db"]["available"] = True
            out["db"]["_ctx"] = conn_ctx  # 暂存，收尾退出
        except Exception as exc:
            out["db"] = {"available": False, "reason": str(exc)}
            conn = None
    else:
        out["db"] = {"available": False, "reason": "db_core 不可用"}

    trade_days = None
    if conn is not None:
        trade_days = load_trade_days(conn, date.fromisoformat(start), date.fromisoformat(end))

    file_parts = {
        "journals": lambda: probe_journals(vault, window, trade_days),
        "site_deck": lambda: probe_site_deck(vault, window),
        "usmarket": lambda: probe_usmarket(vault, window, trade_days),
    }
    pg_parts = {
        "earnings_report": lambda c: probe_earnings_report(c, window),
        "earnings_forecast": lambda c: probe_earnings_forecast(c, window, trade_days),
        "macro": lambda c: probe_macro(c, window),
        "trend_review": lambda c: probe_trend_review(c, window, trade_days),
        "gpu": lambda c: probe_gpu(c, window),
        "dc_credit": lambda c: probe_dc_credit(c, window),
    }

    for name in parts_req:
        try:
            if name in file_parts:
                if not vault_ok:
                    out["parts"][name] = _unavailable(
                        f"金库根目录未配置或不可读：{vault or '（未设置）'}（设 ALPHAVAULT_ROOT 或 --vault）")
                else:
                    out["parts"][name] = file_parts[name]()
            else:
                if conn is None:
                    out["parts"][name] = _unavailable("PG 不可达")
                else:
                    out["parts"][name] = pg_parts[name](conn)
        except Exception as exc:  # 单域失败不拖垮整体
            out["parts"][name] = _unavailable(f"{type(exc).__name__}: {exc}")

    # 汇总所有信号，按严重度排序
    all_signals: List[Dict[str, Any]] = []
    for name, part in out["parts"].items():
        for s in part.get("signals", []):
            all_signals.append(s)
    all_signals.sort(key=lambda s: (_SEV_ORDER.get(s["severity"], 9), s["domain"], s["rule_id"]))
    out["all_signals"] = all_signals
    out["signal_counts"] = {
        sev: sum(1 for s in all_signals if s["severity"] == sev) for sev in ("high", "medium", "low")
    }

    if conn is not None:
        try:
            out["db"].pop("_ctx").__exit__(None, None, None)
        except Exception:
            pass

    if args.compact:
        out = compact_output(out)

    print(json.dumps(out, ensure_ascii=False, cls=JsonEncoder, indent=args.indent))
    return 0


if __name__ == "__main__":
    sys.exit(main())
