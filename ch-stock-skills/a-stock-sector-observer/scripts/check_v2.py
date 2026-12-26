"""离线合成和独立公式复核。运行 python3 -B scripts/check_v2.py [底稿目录 ...]。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import json, sys
import numpy as np
import pandas as pd
import cohorts, diagnostics
from check import cross_check, fake_case
from members import prepare
from measure import measure


def reject(fn):
    try:
        fn()
    except ValueError:
        return
    raise AssertionError("应拒绝无效输入")


def sample(root):
    fake_case(root)
    path=root/"profile.json"
    p=json.loads(path.read_text())
    p.update(version=2,industry="000988.CSI",industry_name="行业",review_lags=[1,5],
             capacity_quantile=.5,capacity_bands=[1,2],group_version="v2-test")
    path.write_text(json.dumps(p))
    raw=root/"snapshot.json"
    obj=dict(report_date="2025-01-31",fetched_at="2025-02-01T10:00:00+08:00",
             rows=[dict(代码="000001",名称="样本甲"),dict(代码="000002",名称="样本乙")])
    def import_sample(o):
        raw.write_text(json.dumps(o))
        prepare(root,raw)
    reject(lambda:import_sample(dict(obj,report_date="20250130")))
    reject(lambda:import_sample(dict(obj,report_date="")))
    reject(lambda:import_sample(dict(obj,fetched_at="2025-01-30")))
    import_sample(obj)
    index=root/"index.csv.gz"
    ix=pd.read_csv(index)
    ix["industry"]=ix.close**2
    ix["market_code"]=p["benchmark"]
    ix["industry_code"]=p["industry"]
    ix.to_csv(index,index=False)
    path=root/"bars.csv.gz"
    bars=pd.read_csv(path).replace({"600002.SH":"000002.SZ"})
    bars.loc[bars.ts_code=="000002.SZ","amount"]=300000
    bars.to_csv(path,index=False)
    data=measure(root)
    assert not data["coreEnabled"] and not data["audit"]["groups"]["scopes"]["ab"]
    assert data["audit"]["relative"]["opposite"]==[1,5,10,20,60]
    assert data["audit"]["reviews"][0]["elastic"] is None
    assert data["audit"]["reconciliation"]["gapYuan"]==-200000000
    assert diagnostics.cash_gap(229011630000,pd.Series([229011657.01904]))==-27019.04
    assert data["stocks"][0]["circ_mv"]==10 and data["stocks"][0]["amount"]==1
    ix.loc[ix.index[-1],"industry_code"]="000000.SH"
    ix.to_csv(index,index=False)
    reject(lambda:measure(root))
    ix["industry_code"]=p["industry"]
    ix.loc[ix.index[-1],"industry"]=np.nan
    ix.to_csv(index,index=False)
    reject(lambda:measure(root))
    ix["industry"]=ix.close**2
    ix.to_csv(index,index=False)
    df=pd.read_csv(root/"members.csv",keep_default_na=False)
    df["tier"]="A"
    df["branch"]=["部件","软件"]
    df.to_csv(root/"members.csv",index=False)
    before=measure(root)
    assert before["audit"]["capacity"]["bands"][0]["codes"]==["000002.SZ"]
    assert [z["n"] for z in before["audit"]["capacity"]["bands"]]==[1,2,1]
    # 只改最新日行情，前一期成员和不含当日的均额都不应跟着变
    bars.loc[bars.trade_date==bars.trade_date.max(),"amount"]=100
    bars.loc[bars.trade_date==bars.trade_date.max(),"circ_mv"]=90000000
    bars.to_csv(path,index=False)
    changed=measure(root)
    assert all(a["avg20"]==b["avg20"] for a,b in zip(before["stocks"],changed["stocks"]))
    for a,b in zip(before["audit"]["reviews"],changed["audit"]["reviews"]):
        assert a["elastic"]["oldCodes"]==b["elastic"]["oldCodes"]
    stamp=cohorts.publish(before,root/"store")
    assert cohorts.publish(before,root/"store")==stamp
    reject(lambda:cohorts.publish(changed,root/"store"))
    fake=json.loads(stamp.read_text())
    fake["snapshot"]["capacity"]=[]
    reject(lambda:cohorts.validate(fake,p["index"],p["date"]))


def frozen_case(root):
    # 期初收 100，隔夜开 110，首日收 110，次日收 104.5。次日开盘生效的收益不含隔夜跳空。
    r=pd.DataFrame({"000001.SZ":[0.,10.,-5.]},index=["20260109","20260112","20260113"])
    intraday=r.copy()
    intraday.iloc[1,0]=0.
    s=dict(index="999998",version="example",asof="20260109",effective="next_open",
           sealed_at="2026-01-10T12:00:00+08:00",universe=["000001.SZ","000002.SZ"],
           elastic=["000001.SZ"],capacity=["000002.SZ"],core=[])
    def result():
        (root/"frozen_20260109.json").write_text(json.dumps(dict(snapshot=s,digest=cohorts.checksum(s))))
        return cohorts.realized(root,dict(index="999998"),r,2,[],intraday)
    obs=result()
    assert np.isclose(obs["elastic"]["value"],-5) and np.isclose(obs["elastic"]["closeOnly"],4.5)
    assert obs["capacity"]["value"] is None and obs["capacity"]["missing"]==["000002.SZ"]
    s["sealed_at"]="2026-01-12T09:30:00+08:00"
    assert result()["status"]=="封存晚于生效时点"
    s["index"]="999997"
    reject(result)


def inspect(folder):
    cross_check(folder)
    f=json.loads((folder/"facts.json").read_text())
    p=f["profile"]
    a=f["audit"]
    s=pd.DataFrame(f["stocks"]).set_index("code")
    ix=pd.read_csv(folder/"index.csv.gz",dtype={"trade_date":str})
    raw=pd.read_csv(folder/"bars.csv.gz",dtype={"trade_date":str})
    last=f["history"][-1]
    cash=raw[raw.trade_date==p["date"]].amount.sum()*1000
    assert abs(ix.amount.iloc[-1]-cash-a["reconciliation"]["gapYuan"])<.05
    assert np.isclose(last["r20"]-f["history"][-2]["r20"],a["relative"]["baseEffect"]+a["relative"]["todayEffect"],atol=.00003)
    for n in [1,5,10,20,60]:
        for k,bm in [("rs","benchmark"),("irs","industry")]:
            diff=100*(ix.close.iloc[-1]/ix.close.iloc[-n-1]-ix[bm].iloc[-1]/ix[bm].iloc[-n-1])
            assert abs(last[k+str(n)]-diff)<.00001
    ab=s.tier.isin(["A","B"])
    for k,mask in dict(all=s.name.notna(),ab=ab,clean=ab&~s.st,rest=ab&~s.core).items():
        rows=a["groups"]["scopes"][k]
        assert sum(v["n"] for v in rows)==mask.sum()
        for v in rows:
            d=s[mask&s.branch.eq(v["branch"])]
            assert (d.r1>0).sum()==v["up"]
            if v["median"] is not None: assert abs(v["median"]-d.r20.median())<.00002
    avg=raw.pivot(index="trade_date",columns="ts_code",values="amount").iloc[-21:-1].mean(skipna=False)/1e5
    quant=avg.rank(pct=True)
    for v in a["capacity"]["bands"]:
        cond=avg.ge(v["band"]) if v["band"] else avg.ge(p["min_amount"]) & quant.gt(p["capacity_quantile"])
        assert set(v["codes"])==set(s.index[ab&~s.st&cond&s.price.notna()])
    rates=raw.assign(change=raw.close/raw.pre_close-1).pivot(index="trade_date",columns="ts_code",values="change")
    for row in a["reviews"]:
        for k in ("capacity","elastic"):
            item=row[k]
            if not item or item["prior"] is None: continue
            ret=rates[item["oldCodes"]].tail(row["days"]).mean(axis=1)
            assert abs(((1+ret).prod()-1)*100-item["prior"])<.00002
    print(p["name"],"金额、日期、双基准、分支、容量和期初组独立复算通过")


if __name__=="__main__":
    with TemporaryDirectory() as tmp:
        sample(Path(tmp))
        frozen_case(Path(tmp))
    print("周末回补、拒错、无标签降级、冻结时间、开盘跳空与缺价测试通过")
    for folder in sys.argv[1:]: inspect(Path(folder))
