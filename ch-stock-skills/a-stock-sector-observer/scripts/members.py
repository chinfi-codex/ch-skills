"""把同花顺导出的 CSV 或问财 rows JSON 转换为单日快照，仅保留必要列。"""
import argparse, json, re, datetime, hashlib
from pathlib import Path
import pandas as pd


def normalize(code):
    s=str(code).strip().upper()
    if re.fullmatch(r"\d{6}\.(SH|SZ|BJ)",s):
        return s
    if not re.fullmatch(r"\d{6}",s):
        raise ValueError("代码必须为六位数或带交易所后缀")
    if s.startswith("6"):
        return s+".SH"
    if s.startswith(("0","3")):
        return s+".SZ"
    if s.startswith(("4","8","92")):
        return s+".BJ"
    raise ValueError(f"请确认交易所 {s}")


def prepare(folder, raw, labels=None):
    p=json.loads((folder/"profile.json").read_text())
    if raw.suffix.lower()==".json":
        data=json.loads(raw.read_text(encoding="utf-8-sig"))
        base=pd.DataFrame(data["rows"])
        report=str(data.get("report_date","")).replace("-","")
        fetched=str(data.get("fetched_at",""))[:10].replace("-","")
        if (report or fetched) != p["date"] or (fetched and fetched < p["date"]):
            raise ValueError("须有可核对的交易日，抓取日不能早于交易日")
        if data.get("index",p["index"])!=p["index"] or data.get("count",len(base))!=len(base):
            raise ValueError("概念或声明总数不匹配")
        if p.get("source_hash") and data.get("sha256")!=p["source_hash"]:
            raise ValueError("日表来源已变化")
        if p.get("fetched_at") and data.get("fetched_at")!=p["fetched_at"]:
            raise ValueError("日表抓取时点已变化")
    else:
        base=pd.read_csv(raw,dtype=str,keep_default_na=False,encoding="utf-8-sig")
    cols={}
    for k,aliases in {"ts_code":["ts_code","股票代码","代码"],"name":["name","股票简称","名称"]}.items():
        col=next((n for n in aliases if n in base),None)
        if not col:
            raise ValueError(f"缺列 {k}")
        cols[k]=base[col]
    if "所属概念" in base and not base["所属概念"].str.contains(p["name"],regex=False,na=False).all():
        raise ValueError("混入其他板块")
    if "snapshot" in base and not base.snapshot.eq(p["date"]).all():
        raise ValueError("快照日期不符")
    if not str(p["snapshot_time"]).startswith(datetime.datetime.strptime(p["date"],"%Y%m%d").strftime("%Y-%m-%d")):
        raise ValueError("快照时间不符")
    df=pd.DataFrame(cols)
    df["ts_code"]=df.ts_code.map(normalize)
    if df.name.isna().any() or not df.name.str.strip().ne("").all() or len(df)!=df.ts_code.nunique() or len(df)!=p["universe_size"]:
        raise ValueError("成分数量、重复或名称检查未通过，请对照原站分页")
    if labels:
        meta=pd.read_csv(labels,dtype=str,keep_default_na=False,encoding="utf-8-sig")
        meta["ts_code"]=meta.ts_code.map(normalize)
        if not set(meta.ts_code)<=set(df.ts_code):
            raise ValueError("标签包含板块外股票")
        if "snapshot" in meta and not meta.snapshot.eq(p["date"]).all():
            raise ValueError("请复核当期标签，不能直接套用其他日期的名单")
        if "name" in meta and (meta.set_index("ts_code").name!=df.set_index("ts_code").name.reindex(meta.ts_code)).any():
            raise ValueError("标签名称与日表不符")
        keys=["ts_code","branch","tier","role","core"]+[c for c in ["alternate","reference","basis"] if c in meta]
        df=df.merge(meta[keys],how="left",on="ts_code",validate="1:1")
    for k,default in dict(branch="未分类",tier="U",role="",core="0").items():
        if k not in df:
            df[k]=default
        else:
            df[k]=df[k].fillna(default).replace("",default)
    if not df.tier.isin(["A","B","C","U"]).all() or not df.role.isin(["中军","主将","哨兵",""]).all() or not df.core.isin(["0","1"]).all():
        raise ValueError("标签值不符合约定")
    if "alternate" in df:
        df["alternate"]=df.alternate.fillna("")
        alt=df[df.alternate.ne("")]
        if not set(alt.alternate)<=set(df.branch) or alt.branch.eq(alt.alternate).any() or (len(alt) and ("reference" not in alt or alt.reference.eq("").any())):
            raise ValueError("替代分支需异于主分支、有证据、且在分支表内")
    df["snapshot"]=p["date"]
    df.sort_values("ts_code").to_csv(folder/"members.csv",index=False,encoding="utf-8-sig")
    print("成分",len(df),"原文件摘要",hashlib.sha256(raw.read_bytes()).hexdigest())


if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("folder",type=Path)
    a.add_argument("raw",type=Path)
    a.add_argument("--labels",type=Path)
    args=a.parse_args()
    prepare(args.folder,args.raw,args.labels)
