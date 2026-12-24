"""Display-only ChiNext / Fed history for DMS. Inputs are point-in-time, in YYYYMMDD."""
from __future__ import annotations

import csv
import html
import io
import json
import math
from pathlib import Path
import re
import sys
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "references"
CACHE = ROOT / ".cache" / "fed_tide"
INDEX = "399006.SZ"
FED = "https://www.federalreserve.gov"
TARGETS = FED + "/monetarypolicy/openmarket.htm"
CNI = "https://www.cnindex.com.cn/sample-detail/"
NY, SH = ZoneInfo("America/New_York"), ZoneInfo("Asia/Shanghai")
WINDOW = 20


class DataGap(ValueError):
    """Sanitized, reader-facing reason for suppressing this chart."""


def _get(url, **params):
    r = requests.get(url, params=params, timeout=(4, 8))
    r.raise_for_status()
    return r


def _save(path, data):
    try:
        path.parent.mkdir(exist_ok=True, parents=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
            json.dump(data, out, allow_nan=False)
        Path(out.name).replace(path)
    except OSError as exc:
        print(f"[warn] fed_tide cache write: {type(exc).__name__}", file=sys.stderr)


def _cache(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def parse_targets(page, through):
    """Official effective dates are not announcement timestamps. Validate both separately."""
    rows = {}
    for year, body in re.findall(r"<h4>\s*(\d{4})\s*</h4>.*?<tbody>(.*?)</tbody>", page, re.S | re.I):
        if year < "2020" or year > through[:4]:
            continue
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S | re.I):
            cells = [html.unescape(re.sub("<[^>]+>", "", v)).strip().rstrip("*")
                     for v in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
            if len(cells) != 4:
                raise DataGap("联储利率变动表结构异常")
            when = datetime.strptime(year + " " + cells[0], "%Y %B %d").strftime("%Y%m%d")
            if when > through:
                continue
            level = float(re.split("[-–]", cells[3])[-1])
            delta = int(cells[1]) - int(cells[2])
            if delta and when in rows:
                raise DataGap("联储调息日期重复")
            if delta:
                rows[when] = (delta, level)
    return rows


def _new_release(effective, calendar):
    # Locate the actual statement, including unscheduled / non-Wednesday meetings.
    day = datetime.strptime(effective, "%Y%m%d")
    for back in range(1, 5):
        date = (day - timedelta(days=back)).strftime("%Y%m%d")
        link = f"/newsevents/pressreleases/monetary{date}a.htm"
        if link not in calendar:
            continue
        text = _get(FED + link).text
        m = re.search(r"For release at (\d{1,2}):(\d{2}) ([ap])\.m\. E[SD]T", text, re.I)
        if m and "Federal Reserve issues FOMC statement" in text:
            hour = int(m[1]) % 12 + 12 * (m[3].lower() == "p")
            return date + f"{hour:02d}" + m[2]
    raise DataGap(f"{effective} 联储声明发布时间待核实")


def load_policy(through, cache_dir=CACHE, refresh=False):
    with (REF / "fed_target_history.csv").open(encoding="utf-8") as stream:
        history = [r for r in csv.DictReader(stream) if r["effective"] <= through]
    base = {r["effective"]: [r["announced_et"], int(r["delta_bp"]), float(r["upper"])] for r in history}
    if not refresh and history and through <= history[-1]["checked_through"]:
        return base
    cached = _cache(cache_dir / "policy.json") if cache_dir else {}
    verified = str(cached.get("through", ""))
    saved = cached.get("events") or {}
    saved = {k: v for k, v in saved.items() if k <= through}
    if not refresh and verified >= through and base and all(saved.get(k) == row for k, row in base.items()):
        policy_states(saved)
        return saved
    changes = parse_targets(_get(TARGETS).text, through)
    if not base or not (base.keys() | saved.keys()) <= changes.keys():
        raise DataGap("联储调息历史不完整")
    calendar = None
    for date, (delta, upper) in sorted(changes.items()):
        if date < min(base):
            continue
        prior = base.get(date) or saved.get(date)
        if prior:
            if prior[1:] != [delta, upper]:
                raise DataGap(f"{date} 联储调息记录有冲突")
            base[date] = prior
        else:
            if calendar is None:
                calendar = _get(FED + "/monetarypolicy/fomccalendars.htm").text
            base[date] = [_new_release(date, calendar), delta, upper]
    policy_states(base)  # Don't cache a broken chain.
    if cache_dir and through >= verified and through <= datetime.now(SH).strftime("%Y%m%d"):
        _save(cache_dir / "policy.json", {"through": through, "events": base})
    return base


def policy_states(events):
    """Track direction between changes. Boundary is the first A-share open after release."""
    states, last, phase, hikes = [], None, "低息", 0
    for effective, (et, delta, upper) in sorted(events.items()):
        time = datetime.strptime(et, "%Y%m%d%H%M").replace(tzinfo=NY).astimezone(SH)
        if not math.isfinite(upper) or not delta or (states and time <= states[-1]["clock"]):
            raise DataGap("联储调息记录无效")
        if last is not None:
            if not math.isclose((upper - last) * 100, delta, abs_tol=1e-6):
                raise DataGap(f"{effective} 联储利率序列不连续")
            if delta < 0:
                phase = "降息"
            elif states[-1]["delta_bp"] < 0:
                hikes += 1
                phase = "首轮加息" if hikes == 1 else "再加息"
        states.append(dict(effective=effective, clock=time, delta_bp=delta, upper=upper, phase=phase))
        last = upper
    return states


def _latest_roster():
    """CNIndex detail ignores date filters. Keep its actual date and consult dated adjustments."""
    payload = _get(CNI + "detail", indexcode="399006", rows=200, page=1).json()["data"]["rows"]
    dates = {row["dateStr"].replace("-", "") for row in payload}
    if len(dates) != 1:
        raise DataGap("国证样本日期不一致")
    asof = dates.pop()
    codes = {row["seccode"] + ".SZ" for row in payload}
    if len(codes) != 100:
        raise DataGap("国证样本数量异常")
    return asof, codes


def _adjustments():
    content = _get(CNI + "download-adjustment", indexcode="399006").content
    df = pd.read_excel(io.BytesIO(content), engine="openpyxl", dtype=str)
    df = df[df["调整类型"].isin(["OLD", "+"])]
    return sorted([(a.replace("-", ""), b.replace("-", ""), set(group["样本代码"] + ".SZ"))
                   for (a, b), group in df.groupby(["开始日期", "结束日期"])], reverse=True)


def _universe(pro, date, snapshot, periods, prior=None):
    asof, roster = snapshot
    if date >= asof:
        return roster  # A lagging list must still pass the D turnover reconciliation.
    for start, end, codes in periods:
        if start <= date <= end:
            return codes
    if prior:
        # Backfill an open rebalance period using only the last verified roster.
        # day_flow still checks turnover against D before including any observation.
        return prior
    # Month-end samples may predate a rebalance. Never silently accept a mismatched list.
    start = (datetime.strptime(date, "%Y%m%d") - timedelta(days=50)).strftime("%Y%m%d")
    weights = pro.index_weight(index_code=INDEX, start_date=start, end_date=date)
    if not weights.empty:
        weights = weights.loc[weights.trade_date.astype(str) <= date]
        if not weights.empty:
            return set(weights.loc[weights.trade_date == weights.trade_date.max(), "con_code"])
    raise DataGap(f"{date} 历史成分缺失")


def _values(frame, date, column, codes):
    mask = frame.ts_code.isin(codes) & frame.trade_date.astype(str).eq(date)
    series = frame.loc[mask].set_index("ts_code")[column]
    if not series.index.is_unique:
        raise DataGap(f"{date} 成分股数据重复")
    return pd.to_numeric(series, errors="coerce").reindex(sorted(codes))


def day_flow(pro, date, codes, index_amount):
    if len(codes) != 100 or not all(re.fullmatch(r"3\d{5}\.SZ", c) for c in codes):
        raise DataGap(f"{date} 创业板指成分不完整")
    daily = pro.daily(trade_date=date, fields="ts_code,trade_date,amount")
    amount = _values(daily, date, "amount", codes)
    if not np.isfinite(amount.dropna()).all() or not math.isclose(amount.sum(), index_amount, rel_tol=1e-6):
        raise DataGap(f"{date} 成分股成交额与指数不符，请核对调样")
    suspended = set(amount.index[amount.isna()])
    if suspended:
        stops = pro.suspend_d(trade_date=date, suspend_type="S", fields="ts_code,trade_date,suspend_type")
        confirmed = stops.loc[(stops.suspend_type == "S") & stops.trade_date.astype(str).eq(date)]
        if not suspended <= set(confirmed.ts_code):
            raise DataGap(f"{date} 成分股停牌记录待核实")
    mf = pro.moneyflow(trade_date=date, fields="ts_code,trade_date,net_mf_amount")
    flow = _values(mf, date, "net_mf_amount", codes)
    if not np.isfinite(flow[amount.notna()]).all() or flow[amount.isna()].fillna(0).ne(0).any():
        raise DataGap(f"{date} 成分股净流入缺失或与停牌冲突")
    return {"amount": float(amount.sum()), "net_mf_amount": round(float(flow.sum()), 6),
            "traded": int(amount.count())}


def load_flows(pro, prices, cache_dir=CACHE, refresh=False):
    with (REF / "chinext_flow_history.csv").open(encoding="utf-8") as stream:
        seed = {r["trade_date"]: r for r in csv.DictReader(stream)}
    earlier = [r["members_at_change"] for d, r in seed.items()
               if d < prices.index[0] and r.get("members_at_change")]
    prior = set(earlier[-1].split()) if earlier else None
    snapshot = periods = None
    flows = []
    for day, amount in prices.amount.items():
        row = seed.get(day)
        if cache_dir and not refresh:
            cached = cache_dir / f"flow_{day}.json"
            if not row or cached.exists():
                row = _cache(cached) or row
        if not row or (refresh and day == prices.index[-1]):
            if snapshot is None:
                snapshot = _latest_roster()
            if day < snapshot[0] and periods is None:
                periods = _adjustments()
            codes = _universe(pro, day, snapshot, periods, prior)
            row = day_flow(pro, day, codes, float(amount))
            row["members_at_change"] = " ".join(sorted(codes))
            if cache_dir:
                _save(cache_dir / f"flow_{day}.json", row)
        flow = float(row["net_mf_amount"])
        if not (0 < int(row["traded"]) <= 100 and math.isfinite(flow)
                and math.isclose(float(row["amount"]), float(amount), rel_tol=1e-6)):
            raise DataGap(f"{day} 成分股汇总校验失败")
        if row.get("members_at_change"):
            prior = set(row["members_at_change"].split())
        flows.append(flow)
    return pd.Series(flows, index=prices.index)


def price_window(index, calendar, through):
    """Five calendar years (D-5y, D], plus exactly 19 earlier trading sessions."""
    end = pd.Timestamp(through)
    cutoff = (end - pd.DateOffset(years=5)).strftime("%Y%m%d")
    dates = calendar.loc[calendar.is_open.astype(int) == 1, "cal_date"].astype(str)
    dates = sorted(d for d in dates if d <= through)
    warm = [d for d in dates if d <= cutoff][-(WINDOW - 1):]
    display = [d for d in dates if d > cutoff]
    if len(warm) != WINDOW - 1 or not display or display[-1] != through or len(set(dates)) != len(dates):
        raise DataGap("交易日历或资金中心预热期不完整")
    index = index.loc[index.ts_code == INDEX].copy()
    index.index = index.trade_date.astype(str)
    cols = ["open", "high", "low", "close", "amount"]
    frame = index.reindex(warm + display)[cols].apply(pd.to_numeric, errors="coerce")
    if not np.isfinite(frame.values).all() or (frame <= 0).any().any():
        raise DataGap("创业板指日线缺失或无效")
    if (frame.low > frame[["open", "close"]].min(axis=1)).any() or (
            frame.high < frame[["open", "close"]].max(axis=1)).any():
        raise DataGap("创业板指日内价格范围异常")
    if frame.index.tolist() != sorted(d for d in index.index if warm[0] <= d <= through):
        raise DataGap("交易日历与创业板指日线不一致")
    return frame


def compute(prices, flows, policy):
    if not prices.index.equals(flows.index) or not np.isfinite(flows).all():
        raise DataGap("日净流入与交易日未对齐")
    pivot = prices[["open", "high", "low", "close"]].mean(axis=1)
    mass = flows.abs()  # abs(sum(signed flows)), never sum(abs(stock flow)).
    center = (pivot * mass).rolling(WINDOW).sum() / mass.rolling(WINDOW).sum()
    days = prices.index[WINDOW - 1:]
    if len(days) < 2 or not np.isfinite(center.loc[days]).all():
        raise DataGap("20 日资金中心权重不足")
    states = policy_states({d: event for d, event in policy.items() if d <= days[-1]})
    events, periods, series = [], [], []
    previous_open = datetime.strptime(prices.index[WINDOW - 2] + "0930", "%Y%m%d%H%M").replace(tzinfo=SH)
    j = -1
    for day in days:
        changes_today = 0
        opening = datetime.strptime(day + "0930", "%Y%m%d%H%M").replace(tzinfo=SH)
        while j + 1 < len(states) and states[j + 1]["clock"] <= opening:
            j += 1
            state = states[j]
            # Changes preceding the window are inherited, not re-counted on its first day.
            if state["clock"] > previous_open:
                changes_today += 1
                events.append(dict(trade_date=day, effective=state["effective"],
                                   announced_cn=state["clock"].isoformat(timespec="minutes"),
                                   upper=state["upper"], delta_bp=state["delta_bp"]))
        if j < 0:
            raise DataGap("缺少窗口起点前的利率记录")
        phase, upper = states[j]["phase"], states[j]["upper"]
        if not periods or periods[-1]["phase"] != phase:
            periods.append(dict(start=day, phase=phase, count=0))
        periods[-1]["end"] = day
        periods[-1]["count"] += changes_today
        price, mid = float(prices.at[day, "close"]), float(center.at[day])
        series.append(dict(trade_date=day, close=price, center=round(mid, 6),
                           deviation_pct=round(100 * (price / mid - 1), 6), upper=upper, phase=phase))
        previous_open = opening
    return dict(available=True, as_of=days[-1], daily_series=series, latest=series[-1],
                rate_events=events, tide_periods=periods,
                data_quality=dict(start=days[0], sessions=len(days), warmup=WINDOW - 1,
                                  events=len(events), source="Tushare / 国证指数 / Federal Reserve"))


def build(pro, through, fetch_index, fetch_calendar, cache_enabled=True, refresh_cache=False):
    """Isolate optional network/data failures from all existing DMS cards and rules."""
    stage = "指数与交易日历"
    try:
        start = (pd.Timestamp(through) - pd.DateOffset(years=5, days=65)).strftime("%Y%m%d")
        opts = dict(cache_enabled=cache_enabled, refresh_cache=refresh_cache)
        prices = price_window(fetch_index(pro, INDEX, start, through, **opts),
                              fetch_calendar(pro, start, through, **opts), through)
        stage = "成分与日净流入"
        cache_dir = CACHE if cache_enabled else None
        flows = load_flows(pro, prices, cache_dir, refresh_cache)
        stage = "联储利率"
        policy = load_policy(through, cache_dir, refresh_cache)
        stage = "资金中心与周期"
        return compute(prices, flows, policy)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, DataGap) else f"{stage}数据不可用（{type(exc).__name__}）"
        print(f"[warn] fed_tide {through}: {reason}", file=sys.stderr)
        return dict(available=False, as_of=through, reason=reason)
