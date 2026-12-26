"""输入冻结名单、指数与逐股日线，输出可回溯的截面和序列。"""
import argparse, hashlib, json, math, re
from pathlib import Path
import numpy as np
import pandas as pd
import diagnostics, cohorts
from state import Memory, advance, trend, break3


def require(ok, why):
    if not ok:
        raise ValueError(why)


def ret(x, n):
    return (x/x.shift(n)-1)*100


def clean(x):
    if isinstance(x, dict):
        return {str(k): clean(v) for k,v in x.items()}
    if isinstance(x, (list, tuple, np.ndarray)):
        return [clean(t) for t in x]
    if isinstance(x, (bool,np.bool_)):
        return bool(x)
    if isinstance(x, (int,np.integer)):
        return int(x)
    if isinstance(x, (float,np.floating)):
        return round(float(x),5) if math.isfinite(x) else None
    return x


def capture(r, br, mask):
    r = r.tail(60).where(mask.tail(60),axis=0)
    denominator = r.notna().mul(br.tail(60),axis=0).sum()
    return (r.sum()/denominator.replace(0,np.nan)).where(r.count()>=5)


def aggregate(r):
    return (1+r.mean(axis=1)/100).cumprod()*100


def breadth(c, ma):
    valid = (ma.notna() & c.notna()).sum(axis=1)
    return (c>=ma).sum(axis=1)/valid.replace(0,np.nan)*100


def measure(folder):
    files = ["profile.json","members.csv","index.csv.gz","bars.csv.gz"]
    p = json.loads((folder/files[0]).read_text())
    m = pd.read_csv(folder/files[1],dtype=str,keep_default_na=False).set_index("ts_code")
    ix = pd.read_csv(folder/files[2],dtype={"trade_date":str}).set_index("trade_date").sort_index()
    raw = pd.read_csv(folder/files[3],dtype={"trade_date":str})
    v2=p.get("version")==2
    if v2:
        diagnostics.validate(p,ix,m)
        files.extend(name for name in ("snapshot.json","labels.csv","raw.csv") if (folder/name).exists())
    require(p["threshold"]>0 and p["group_min"]>=2 and p["shock_min"]>=2,"参数不合法")
    require(m.index.is_unique and len(m)==p["universe_size"]>0 and m.snapshot.eq(p["date"]).all(),"范围或日期错误")
    require(m.index.str.fullmatch(r"\d{6}\.(SH|SZ|BJ)").all() and m.core.isin(["0","1"]).all(),"代码或核心标签错误")
    require(all(re.fullmatch(r"\d{6}",str(p[k])) for k in ["index","board_id"]),"概念代码错误")
    require(len(ix)>=85 and ix.index.is_unique and ix.index[-1]==p["date"],"指数日期或预热不足")
    require(ix[["open","high","low","close","benchmark","amount"]].gt(0).all().all(),"缺指数数据")
    require((ix.high>=ix[["open","close"]].max(axis=1)).all() and (ix.low<=ix[["open","close"]].min(axis=1)).all(),"指数 OHLC 异常")
    require(not raw.duplicated(["trade_date","ts_code"]).any(),"重复行情")
    require(set(raw.ts_code)<=set(m.index) and set(raw.trade_date)==set(ix.index),"混入板块外成分或日期不齐")
    require(raw[["close","pre_close","low","high"]].gt(0).all().all() and raw.amount.ge(0).all(),"行情价格或成交额无效")
    require(raw.high.ge(raw[["open","close"]].max(axis=1)).all() and raw.low.le(raw[["open","close"]].min(axis=1)).all(), "个股 OHLC 异常")
    require((((raw.close/raw.pre_close-1)*100-raw.pct_chg).abs()<.05).all(),"个股收益与昨收不一致")
    def matrix(key):
        return raw.pivot(index="trade_date", columns="ts_code",values=key).reindex(index=ix.index,columns=m.index)
    close, pc, high, low, amt = [matrix(k) for k in ["close","pre_close","high","low","amount"]]
    amt = amt/100000
    now, prev = ix.index[-1], ix.index[-2]
    count = close.count(axis=1)
    require(count.iloc[-1] >= len(m)*.95, "成分覆盖不足 95%")
    # 收益按除权参考昨收连乘。短暂停牌缺行时沿用价格，缺行当日不参加广度与回报。
    r = (close/pc-1)*100
    c = (1+r.fillna(0)/100).cumprod().where(close.notna().cummax())
    c = c.mul((close.iloc[-1]/c.iloc[-1]).fillna(1),axis=1)
    valid_c = c.where(close.notna())
    sma = {n:c.rolling(n).mean() for n in (5,10,20,60)}
    v = ix.close
    br = ret(v,1)
    price_ma = {n:v.rolling(n).mean() for n in (5,10,20,60)}
    b20 = breadth(valid_c,sma[20])
    z = ix.copy()
    z["amount"] /= 1e8
    for n in (1,5,10,20,60):
        z[f"r{n}"] = ret(v,n)
        z[f"m{n}"] = ret(ix.benchmark,n)
        z[f"rs{n}"] = z[f"r{n}"]-z[f"m{n}"]
    for n in sma:
        z[f"ma{n}"] = price_ma[n]
        z[f"b{n}"] = breadth(valid_c,sma[n])
    z["slope"] = ret(z.ma20,5)
    z["volRatio"] = z.amount/z.amount.shift().rolling(20).mean()
    z["position"] = (v-v.rolling(20).min())/(v.rolling(20).max()-v.rolling(20).min()).replace(0,np.nan)*100
    z["trend"] = [trend(a,b,d,s,p["threshold"]) for a,b,d,s in zip(z.r20,v,z.ma20,z.slope)]
    z["divergence"] = z.trend.eq("上涨") & (((z.r5<0)&(z.position>=60)) |
        ((z.amount.rolling(5).mean()/z.amount.rolling(20).mean()<.85)&(z.position>85)) |
        ((br.rolling(3).min()<=-3)&(z.r5<2)))
    z["coverage"] = count
    z["up"],z["down"],z["flat"] = (r>0).sum(axis=1), (r<0).sum(axis=1),(r==0).sum(axis=1)
    z["median"] = r.median(axis=1)
    z["cr10"] = amt.apply(lambda x:x.nlargest(10).sum()/x.sum()*100,axis=1)
    z["share"] = amt.sum(axis=1)
    z["net"] = aggregate(r)
    z["marketRS"] = v/ix.benchmark
    z["lag20"] = v.shift(20)
    z["prevLow"] = ix.low.shift(1).rolling(5).min()
    z["prevHigh"] = ix.high.shift(1).rolling(20).max()
    z["dayPos"] = (v-ix.low)/(ix.high-ix.low).replace(0,np.nan)*100
    z["gap"] = (v/z.ma20-1)*100
    z["above"] = (valid_c>=sma[20]).sum(axis=1)
    z["maN"] = (valid_c.notna() & sma[20].notna()).sum(axis=1)
    base = amt.shift(1).rolling(20).mean()
    vr = amt/base.replace(0,np.nan)
    shock = (r<=-5+1e-8)&(vr>=1.8)
    core = m.index[m.core=="1"]
    rest = m.index.difference(core)
    anchors = m.index[m.role=="中军"]
    enabled = len(core)>=p["group_min"] and len(rest)>0
    record = Memory()
    if enabled:
        h, other = aggregate(r[core]), aggregate(r[rest])
        z["core"],z["other"] = h,other
        z["health"] = breadth(valid_c[core],sma[20][core])
        z["coreGap"] = (h/h.rolling(20).mean()-1)*100
        z["core5"],z["other5"] = ret(h,5),ret(other,5)
        z["coreRS"] = h/other
        z["drain"] = (z.core5<=-5)&(z.other5>=-2)&(other>=other.rolling(20).mean())
        z["shocks"] = shock[core].sum(axis=1)
        z["break3"] = [break3(z.coreGap.iloc[max(0,i-3):i+1].tolist(),z.health.iloc[i]) for i in range(len(z))]
        z["anchorB"] = breadth(valid_c[anchors],sma[20][anchors])
        bottom = (v<=v.rolling(20).min()*1.02) & (h.rolling(5).min()>h.shift(5).rolling(15).min()) & (z.anchorB>=60)
        q = (count>=len(m)*.95)&(z.maN>=len(m)*.90)&(close[core].notna().all(axis=1)) & (
            sma[20][core].notna().all(axis=1)) & (vr[core].notna().all(axis=1)) & z.trend.notna()
        states,checks = [],[]
        for dt,x in z.iterrows():
            record,check = advance(record, valid=q[dt],red=x.break3 and x.trend=="上涨",
                   shock=x.shocks>=p["shock_min"],up=x.trend=="上涨",divergence=x.divergence,
                   b=x.b20,h=x.health,above=x.coreGap>=0,bottom=bottom[dt])
            states.append(record.state)
            checks.append(check)
        z["replay"],z["quality"] = states,checks
    up, dn = matrix("up_limit"),matrix("down_limit")
    limits = (close-up).abs().lt(.0001) & up.gt(0)
    floors = (close-dn).abs().lt(.0001) & dn.gt(0)
    require((close.tail(2).isna() | (up.tail(2).notna() & dn.tail(2).notna())).all().all(),"缺涨跌停价格，不得按涨幅猜测")
    st = m.name.str.contains("ST",case=False)
    detail = m.copy()
    detail["core"] = m.core.eq("1")
    detail["st"] = st
    detail["price"] = close.loc[now]
    detail["amount"] = amt.loc[now]
    detail["avg20"] = base.loc[now]
    detail["vr"] = vr.loc[now]
    detail["shock"] = shock.loc[now]
    detail["position"] = ((close-low)/(high-low).replace(0,np.nan)*100).loc[now]
    detail["yesterday"] = r.loc[prev]
    detail["limit"] = limits.loc[now]
    detail["floor"] = floors.loc[now]
    detail["priorLimit"] = limits.loc[prev] & ~st
    for n in (1,5,10,20,60):
        detail[f"r{n}"] = (r if n==1 else ret(c,n).where(close.notna())).loc[now]
        detail[f"rs{n}"] = detail[f"r{n}"]-z.loc[now,f"r{n}"]
    detail["pctiles"] = (detail.rs20.rank(method="average")-.5)/detail.rs20.count()*100
    for n in sma:
        detail[f"ma{n}"] = sma[n].loc[now].where(detail.price.notna())
    detail["bias"] = (detail.price/detail.ma20-1)*100
    detail["dd60"] = ((valid_c/c.rolling(60).max()-1)*100).loc[now]
    tr = (np.maximum(high,pc)-np.minimum(low,pc))/pc*c
    detail["atr"] = (tr.rolling(14).mean()/c*100).loc[now]
    detail["capUp"] = capture(r,br,br>.5)
    detail["capDown"] = capture(r,br,br<-.5)
    latest = raw[raw.trade_date==now].set_index("ts_code")
    for k in ["circ_mv","total_mv","turnover_rate","pe_ttm","pb"]:
        detail[k] = latest[k]/(10000 if k.endswith("_mv") else 1)
    related = detail.tier.isin(["A","B"]) & ~st
    detail["capacity"] = detail.price.notna() & related & (detail.avg20>=p["capacity"])
    detail["elastic"] = related & (detail.avg20>=p["min_amount"]) & (detail.circ_mv<p["max_float"]) & (
        detail.capUp>=p["min_up_capture"]) & detail.bias.ge(0) & detail.bias.lt(p["max_bias"])
    if v2:
        mv=matrix("circ_mv")
        screen=cohorts.screen(p,r,br,base,mv,valid_c,sma[20],m)
        require(not screen["missing"],"产业相关交易股票流通市值缺失或非正")
        detail["capacity"]=screen["capacity"]
        detail["elastic"]=screen["elastic"]
    detail["spark"] = [x for x in valid_c.tail(20).T.values]
    detail.index.name = "code"
    def daily_limit(dt):
        ok = close.loc[dt].notna()
        matched = ok & up.loc[dt].notna() & dn.loc[dt].notna()
        return dict(valid=matched.sum(),all=ok.sum(),up=limits.loc[dt].sum(),down=floors.loc[dt].sum(),
                    clean=(limits.loc[dt]&~st).sum(),cleanDown=(floors.loc[dt]&~st).sum())
    quote = None
    if (folder/"quote.json").exists():
        files.append("quote.json")
        quote=json.loads((folder/"quote.json").read_text())
        require(quote["date"]==now and quote["index"]==p["index"]
                and quote["source"]=="https://q.10jqka.com.cn/gn/detail/code/"+p["board_id"]+"/"
                and abs(quote["close"]-v.iloc[-1])<.01 and abs(quote["return"]-br.iloc[-1])<.01
                and abs(quote["amount"]-z.amount.iloc[-1])<.02, "概念页与日线不一致")
        require(1<=quote["rank"]<=quote["total"] and math.isfinite(quote["net"])
                and quote["down"]>=0 and quote["up"]>=0, "行情摘要字段不合规")
    audit=None
    if v2:
        audit=dict(relative=diagnostics.relative(ix,z),
                   reconciliation=diagnostics.reconcile(folder,p,z,detail,files,quote,ix.amount.iloc[-1],latest.amount),
                   groups=diagnostics.branches(detail),
                   capacity=diagnostics.liquidity(p,screen,detail,r),
                   reviews=cohorts.compare(folder,p,r,br,base,mv,valid_c,sma[20],m,screen,files,(close/matrix("open")-1)*100))
    artifacts = {f:hashlib.sha256((folder/f).read_bytes()).hexdigest() for f in files}
    today = detail[detail.priorLimit].r1.dropna()
    z.index.name = "date"
    blocks = []
    require(ix.session.diff().iloc[1:].eq(1).all(), "交易日序号不连续")
    for j in np.flatnonzero((ix.session>=0)&(ix.session%20==0)):
        end = min(j+20,len(ix)-1)
        if j==end:
            continue
        blocks.append(dict(start=ix.index[j+1],end=ix.index[end],days=end-j,
             change=(v.iloc[end]/v.iloc[j]-1)*100,
             series=v.iloc[j:end+1].tolist()))
    summary = dict(audit=audit,quote=quote,blocks=blocks[-6:],profile=p,files=artifacts,coreEnabled=enabled,limits=[daily_limit(d) for d in [prev,now]],
        follow=dict(n=len(today),mean=today.mean(),median=today.median(),up=(today>0).sum()),
        history=z.reset_index().to_dict("records"), stocks=detail.reset_index().to_dict("records"))
    return clean(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder",type=Path)
    args = parser.parse_args()
    data = measure(args.folder)
    (args.folder/"facts.json").write_text(json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":")))
    print(data["history"][-1],data["limits"],data["follow"])
