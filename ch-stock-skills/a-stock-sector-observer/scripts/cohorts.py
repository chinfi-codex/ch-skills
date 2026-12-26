"""封存可复核的收盘名单。实际生效时间取下一开市日，过时补算不能充当预先记录。"""
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
import json, hashlib, os, tempfile


CN=ZoneInfo("Asia/Shanghai")


def checksum(item):
    data=json.dumps(item,sort_keys=True,separators=(",",":"),ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()


def validate(record, index, day):
    x=record["snapshot"]
    if (checksum(x)!=record["digest"] or x["index"]!=index or x["asof"]!=day
            or x["effective"]!="next_open" or not x["version"]):
        raise ValueError("冻结批次损坏、错日或跨板块")
    for k in ("elastic","capacity","core"):
        if not isinstance(x[k],list) or len(set(x[k]))!=len(x[k]) or not set(x[k])<=set(x["universe"]):
            raise ValueError("冻结批次名单无效")
    t=datetime.fromisoformat(x["sealed_at"])
    if t.tzinfo is None or t.astimezone(CN)<datetime.strptime(day+"1500","%Y%m%d%H%M").replace(tzinfo=CN):
        raise ValueError("冻结时刻必须在收盘后")
    return x


def publish(facts, root):
    p=facts["profile"]
    target=root/p["index"]/(p["date"]+".json")
    target.parent.mkdir(parents=True,exist_ok=True)
    now=datetime.now(CN)
    if p.get("fetched_at"):
        stamp=datetime.fromisoformat(p["fetched_at"])
        if stamp.tzinfo is None: stamp=stamp.replace(tzinfo=CN)
        if stamp>now: raise ValueError("成分尚不可知")
    rows=facts["stocks"]
    x=dict(index=p["index"],asof=p["date"],version=p["group_version"],effective="next_open",
           universe=sorted(s["code"] for s in rows),sealed_at=now.isoformat(timespec="seconds"),
           inputs={k:v for k,v in facts["files"].items() if not k.startswith("frozen_")})
    for k in ("elastic","capacity","core"):
        x[k]=sorted(s["code"] for s in rows if s[k])
    if p.get("effective_date") and p["effective_date"]>p["date"]:
        raise ValueError("未来生效的名单不可用")
    obj=dict(snapshot=x,digest=checksum(x))
    validate(obj,p["index"],p["date"])
    if target.exists():
        old=validate(json.loads(target.read_text()),p["index"],p["date"])
        if any(old.get(k)!=v for k,v in x.items() if k!="sealed_at"):
            raise ValueError("同日快照已封存且输入变更，原批次保留。修订请用独立版本目录。")
        return target
    with tempfile.NamedTemporaryFile(dir=target.parent,mode="w",encoding="utf8") as tmp:
        json.dump(obj,tmp,ensure_ascii=False,indent=2)
        tmp.flush()
        os.link(tmp.name,target)  # 同名文件只允许一个写入者成功
    return target


def stage(folder,root,p,dates):
    for n in p["review_lags"]:
        day=dates[-1-n]
        src=root/p["index"]/(day+".json")
        if not src.exists(): continue
        data=src.read_bytes()
        validate(json.loads(data),p["index"],day)
        dest=folder/("frozen_"+day+".json")
        if dest.exists() and dest.read_bytes()!=data:
            raise ValueError("历史快照冲突")
        if not dest.exists(): dest.write_bytes(data)


def realized(folder, p, r, lag, files, intraday):
    """只消费当时实际留存的候选名单。停牌、退池缺价不能静默变更分母。"""
    day, first=r.index[-lag-1], r.index[-lag]
    name="frozen_"+day+".json"
    if not (folder/name).exists():
        return dict(status="无预存名单")
    files.append(name)
    snapshot=validate(json.loads((folder/name).read_text()),p["index"],day)
    opened=datetime.strptime(first+"0930","%Y%m%d%H%M").replace(tzinfo=CN)
    if datetime.fromisoformat(snapshot["sealed_at"])>=opened:
        return dict(status="封存晚于生效时点")
    result=dict(status="已封存",date=day,effective=first,version=snapshot["version"])
    for key in ("elastic","capacity","core"):
        codes=snapshot[key]
        daily=r.tail(lag).reindex(columns=codes)
        # 首日生效在开盘。隔夜跳空仅保留在收盘对收盘的观察序列。
        daily=daily.copy()
        close_only=None if daily.isna().any().any() or not codes else ((1+daily.mean(axis=1)/100).prod()-1)*100
        if codes:
            daily.loc[first]=intraday.loc[first].reindex(codes)
        missing=daily.columns[daily.isna().any()].tolist()
        value=None if missing or not codes else ((1+daily.mean(axis=1)/100).prod()-1)*100
        result[key]=dict(n=len(codes),codes=codes,missing=missing,value=value,closeOnly=close_only)
    return result


def screen(p,r,board,base,mv,prices,ma20,m,offset=0):
    """只读取不晚于截面的行情。回看时保留当期成员、名称、标签，不能当作历史入池记录。"""
    end=len(r)-offset
    day=r.index[end-1]
    prior=board.iloc[:end].tail(60)
    prior=prior[prior>.5]
    turns=r.loc[prior.index]
    den=turns.notna().mul(prior,axis=0).sum().replace(0,float("nan"))
    capture=(turns.sum()/den).where(turns.count()>=5)
    avg=base.loc[day]
    bias=(prices.loc[day]/ma20.loc[day]-1)*100
    tradable=m.tier.isin(["A","B"]) & ~m.name.str.contains("ST",case=False) & r.loc[day].notna()
    liquid=tradable & (avg>=p["min_amount"])
    floating=mv.loc[day]/10000
    elastic=(liquid & floating.gt(0) & floating.lt(p["max_float"]) &
        capture.ge(p["min_up_capture"]) & bias.ge(0) & bias.lt(p["max_bias"]))
    rank=avg.rank(method="average",pct=True)
    relative=liquid & rank.gt(p.get("capacity_quantile",.8))
    return dict(date=day,elastic=elastic,capacity=relative,tradable=tradable,
                missing=int((tradable & (~floating.gt(0))).sum()),avg=avg,rank=rank)


def window(r,mask,n):
    selected=r.tail(n).loc[:,mask]
    if selected.empty or selected.isna().any().any():
        return None
    return ((1+selected.mean(axis=1)/100).prod()-1)*100


def compare(folder,p,r,board,base,mv,prices,ma20,m,today,files,intraday):
    reviews=[]
    for n in p["review_lags"]:
        old=screen(p,r,board,base,mv,prices,ma20,m,n)
        review=dict(days=n,asof=old["date"],missingMV=old["missing"],
                    frozen=realized(folder,p,r,n,files,intraday))
        for key in ("elastic","capacity"):
            before,after=old[key],today[key]
            if not m.tier.isin(["A","B"]).any() or (key=="elastic" and old["missing"]):
                review[key]=None
                continue
            review[key]=dict(oldCodes=r.columns[before].tolist(),oldN=before.sum(),newN=after.sum(),
                         overlap=(before & after).sum(),prior=window(r,before,n),current=window(r,after,n))
        reviews.append(review)
    return reviews
