"""第二版的截面核对、行业基准、分组稳健性与流动性敏感性。"""
import re
from decimal import Decimal
import numpy as np
import pandas as pd
from cohorts import window


def validate(p,ix,m):
    if (not p.get("group_version") or not 0<p["capacity_quantile"]<1 or p["min_amount"]<=0
        or len(set(p["capacity_bands"]))<2 or any(x<=0 for x in p["capacity_bands"])
        or sorted(set(p["review_lags"]))!=p["review_lags"] or not p["review_lags"]
        or not all(type(n)==int and n>=1 and len(ix)-n>=61 for n in p["review_lags"])):
        raise ValueError("检查画像、容量区间、回看周期与预热")
    if (p.get("effective_date") and (not re.fullmatch(r"\d{8}",p["effective_date"])
            or p["effective_date"]>p["date"])):
        raise ValueError("生效日期异常")
    if (not p.get("industry_name") or p["industry"]==p["benchmark"] or
        not ix.industry_code.eq(p["industry"]).all() or not ix.market_code.eq(p["benchmark"]).all()
        or not np.isfinite(ix.industry).all() or not ix.industry.gt(0).all()):
        raise ValueError("行业基准缺失、错位或重复")
    if not m.tier.isin(list("ABCU")).all() or m.branch.eq("").any():
        raise ValueError("分支或证据层级异常")


def relative(ix,z):
    for n in (1,5,10,20,60):
        z[f"i{n}"]=ix.industry.pct_change(periods=n,fill_method=None)*100
        z[f"irs{n}"]=z[f"r{n}"]-z[f"i{n}"]
    x=z.iloc[-1]
    flat=(ix.close.iloc[-2]/ix.close.iloc[-21]-1)*100
    return dict(rollDate=ix.index[-21],roll=z.r1.iloc[-21],unchanged=flat,
        baseEffect=flat-z.r20.iloc[-2],todayEffect=x.r20-flat,
        opposite=[n for n in [1,5,10,20,60] if x[f"rs{n}"]*x[f"irs{n}"]<0])


def cash_gap(index_yuan,amount_k):
    # 先以元核算，避免展示值相减丢掉小额差异。
    value=Decimal(str(index_yuan))-sum(Decimal(str(v))*1000 for v in amount_k.dropna())
    return float(value.quantize(Decimal("0.01")))


def reconcile(folder,p,z,detail,files,quote,index_yuan,amount_k):
    x=z.iloc[-1]
    diff=x.amount-x.share
    result=dict(amount=x.amount,sum=x.share,gap=diff,gapYuan=cash_gap(index_yuan,amount_k),gapPct=100*diff/x.amount,
                matched=abs(diff)<.01,covered=x.coverage,total=len(detail),
                countsMatch=None if not quote else x.up==quote["up"] and x.down==quote["down"],
                effective=p.get("effective_date"),recent=[])
    for dt,row in z.tail(5).iterrows():
        result["recent"].append(dict(date=dt,gap=row.amount-row.share,coverage=row.coverage))
    result["prior"]=None
    if (folder/"prior_list.csv").exists():
        files.append("prior_list.csv")
        previous=pd.read_csv(folder/"prior_list.csv",dtype=str)
        if not p.get("prior_list_time") or previous.ts_code.duplicated().any():
            raise ValueError("比较名单缺时点或重复")
        before=set(previous.ts_code)
        after=set(detail.index)
        check=dict(stamp=p["prior_list_time"],n=len(before),added=sorted(after-before),removed=sorted(before-after))
        if before<=after:
            subset=detail.loc[sorted(before)]
            check.update(amount=subset.amount.sum(),gap=x.amount-subset.amount.sum(),gapYuan=cash_gap(index_yuan,amount_k.reindex(subset.index)),up=(subset.r1>0).sum(),
                        down=(subset.r1<0).sum(),valid=subset.r1.count(),above=subset.bias.ge(0).sum())
        result["prior"]=check
    result["verifiedUniverse"]=bool(result["effective"] and result["matched"] and result["countsMatch"]
                                    and x.coverage==len(detail))
    return result


def summary(d):
    return dict(n=len(d),valid=d.r1.count(),up=d.r1.gt(0).sum(),above=d.bias.ge(0).sum(),maN=d.bias.count(),
                r1=d.r1.mean(),r5=d.r5.mean(),r20=d.r20.mean(),median=d.r20.median(),
                amount=d.amount.sum(min_count=1))


def branches(detail):
    ab=detail[detail.tier.isin(["A","B"])]
    scopes={"ab":ab,"clean":ab[~ab.st],"rest":ab[~ab.core],"all":detail}
    tables={}
    for k,d in scopes.items():
        tables[k]=[dict(branch=b,**summary(a),trim20=a.r20.sort_values().iloc[:-3].mean() if len(a)>=6 else None)
                   for b,a in d.groupby("branch")]
    def leader(d):
        avg=d.groupby("branch").r5.mean().dropna()
        return None if not len(avg) else avg.idxmax()
    changes=[]
    if "alternate" in ab:
        for code,row in ab[ab.alternate.ne("")].iterrows():
            moved=ab.copy()
            moved.loc[code,"branch"]=row.alternate
            changes.append(dict(code=code,name=row["name"],primary=row.branch,alternate=row.alternate,
                before=leader(ab),after=leader(moved),source=row.reference,
                oldMean=moved[moved.branch==row.branch].r5.mean(),newMean=moved[moved.branch==row.alternate].r5.mean()))
    return dict(scopes=tables,changes=changes,core=summary(detail[detail.core]),
                noLimits=summary(detail[detail.core & ~detail.limit]),other=summary(detail[~detail.core]))


def liquidity(p,screen,detail,r):
    values=[]
    for k in [None]+sorted(set(p["capacity_bands"])):
        mask=screen["capacity"] if k is None else screen["tradable"] & screen["avg"].ge(k)
        values.append(dict(band=k,**summary(detail[mask]),low=screen["avg"][mask].min(),
                           portfolio5=window(r,mask,5),codes=detail.index[mask].tolist()))
    return dict(bands=values,quantile=p["capacity_quantile"],floor=p["min_amount"],
                missingAvg=screen["avg"].isna().sum(),missingMV=screen["missing"],
                avgValid=screen["avg"].count())
