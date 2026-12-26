"""下载已确认成分的日线。只读网络，落盘只保留目标成分和指数。"""
import argparse, hashlib, json, os, re, time, tempfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
import requests


def api(name, **params):
    for attempt in range(3):
        try:
            response = requests.post("https://api.waditu.com/dataapi/"+name,
                json={"api_name": name, "token": os.environ["TUSHARE_TOKEN"],
                      "params": params, "fields": ""}, timeout=25)
            response.raise_for_status()
            data = response.json()
            if data["code"] != 0:
                raise RuntimeError(f"{name} 返回 {data['code']}，请检查权限或频率")
            frame = pd.DataFrame(data["data"]["items"], columns=data["data"]["fields"])
            if frame.empty:
                raise RuntimeError(f"{name} 无记录 {params}")
            return frame
        except (requests.RequestException, RuntimeError, ValueError):
            if attempt == 2:
                raise
            time.sleep(3 * (attempt+1))


def collect(folder, cache, length):
    import akshare as ak
    p = json.loads((folder/"profile.json").read_text())
    m = pd.read_csv(folder/"members.csv", dtype=str)
    end = str(p["date"])
    if not (re.fullmatch(r"\d{6}",str(p["board_id"])) and re.fullmatch(r"\d{8}",p["anchor_date"])
            and re.fullmatch(r"\d{8}", end) and re.fullmatch(r"\d{6}\.(SH|SZ|CSI)",p["benchmark"])
            and len(m)==m.ts_code.nunique()==p["universe_size"] and m.snapshot.eq(end).all()
            and m.ts_code.str.fullmatch(r"\d{6}\.(SH|SZ|BJ)").all()
            and 85<=length<=500 and p["anchor_date"]<=end):
        raise ValueError("检查成分、代码、日历和所需交易日数量")
    start = (pd.Timestamp(end) - pd.Timedelta(days=length*2+10)).strftime("%Y%m%d")
    cal = api("trade_cal", exchange="SSE", start_date=min(start,p['anchor_date']), end_date=end)
    sessions = sorted(cal.loc[cal.is_open.astype(int).eq(1),"cal_date"])
    dates = sessions[-length:]
    if dates[-1] != end or len(dates) < length:
        raise ValueError("日期不是开市日或交易日历不足")
    idx = ak.stock_board_concept_index_ths(symbol=p["name"], start_date=dates[0], end_date=end)
    idx = idx.rename(columns=dict(zip(["日期","开盘价","最高价","最低价","收盘价","成交额"],
                                      ["trade_date","open","high","low","close","amount"])))
    idx["trade_date"] = pd.to_datetime(idx.trade_date).dt.strftime("%Y%m%d")
    idx = idx.sort_values("trade_date")
    bench = api("index_daily", ts_code=p["benchmark"], start_date=dates[0], end_date=end)
    if idx.trade_date.to_list() != dates or sorted(bench.trade_date) != dates or not bench.ts_code.eq(p["benchmark"]).all():
        raise ValueError("指数或基准与开市日历不一致，停止，不估算")
    idx = idx[["trade_date","open","high","low","close","amount"]].merge(
        bench[["trade_date","close"]].rename(columns={"close":"benchmark"}), on="trade_date",validate="1:1")
    if p.get("industry"):
        if p["industry"]==p["benchmark"] or not re.fullmatch(r"\d{6}\.(SH|SZ|CSI)",p["industry"]):
            raise ValueError("行业基准和市场基准必须可区分")
        peer=api("index_daily",ts_code=p["industry"],start_date=dates[0],end_date=end)
        if sorted(peer.trade_date)!=dates or not peer.ts_code.eq(p["industry"]).all():
            raise ValueError("行业指数代码或日历错位")
        idx=idx.merge(peer[["trade_date","close"]].rename(columns={"close":"industry"}),on="trade_date",validate="1:1")
        idx["industry_code"]=p["industry"]
        idx["market_code"]=p["benchmark"]
    origin = next(i for i,d in enumerate(sessions) if d >= p["anchor_date"])
    ix_order = {d:i-origin for i,d in enumerate(sessions)}
    idx["session"] = idx.trade_date.map(ix_order)
    print("指数",idx.tail(2).to_string(index=False),flush=True)
    cache = cache / (str(p["board_id"])+"-"+end+"-"+hashlib.sha256((folder/"members.csv").read_bytes()).hexdigest()[:12])
    cache.mkdir(parents=True, exist_ok=True)
    def download(job):
        name, date = job
        path = cache/f"{name}-{date}.csv"
        if path.exists():
            return pd.read_csv(path, dtype={"trade_date":str})
        f = api(name, trade_date=date)
        if len(f) < 1000 or not f.trade_date.eq(date).all() or f.ts_code.duplicated().any():
            raise ValueError(f"截面不完整 {date}")
        f = f[f.ts_code.isin(m.ts_code)]
        with tempfile.NamedTemporaryFile(dir=cache, delete=False, mode="w") as tmp:
            f.to_csv(tmp,index=False)
        os.replace(tmp.name, path)
        time.sleep(0.8)
        return f
    basics=[("daily_basic",dates[-1-i]) for i in [0]+p.get("review_lags",[])]
    jobs = basics + [("stk_limit", d) for d in dates[-2:]] + [("daily", d) for d in dates[::-1]]
    with ThreadPoolExecutor(max_workers=2) as pool:
        parts = list(pool.map(download, jobs))
    days = pd.concat(parts[len(basics)+2:], ignore_index=True)
    days = days[["trade_date","ts_code","open","high","low","close","pre_close","pct_chg","amount","vol"]]
    limits = pd.concat(parts[len(basics):len(basics)+2])[["trade_date","ts_code","up_limit","down_limit"]]
    base = pd.concat(parts[:len(basics)],ignore_index=True)[["trade_date","ts_code","turnover_rate","circ_mv","total_mv","pe_ttm","pb"]]
    days = days.merge(limits, how="left", validate="1:1").merge(base, how="left",validate="1:1")
    if not set(days.ts_code) <= set(m.ts_code) or set(days.trade_date) != set(dates):
        raise ValueError("缓存需要按标的和批次隔离")
    for name, data in [("index",idx), ("bars",days)]:
        data.to_csv(folder/(name+".csv.gz"), index=False,compression="gzip")
    print(len(dates), "sessions", len(days), "rows", days.groupby("trade_date").size().tail())


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("folder",type=Path)
    a.add_argument("--days",type=int, default=150)
    a.add_argument("--cache",type=Path)
    args = a.parse_args()
    if args.cache:
        collect(args.folder,args.cache,args.days)
    else:
        with tempfile.TemporaryDirectory() as tmpdir:
            collect(args.folder,Path(tmpdir),args.days)
