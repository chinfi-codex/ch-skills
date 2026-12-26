"""统一入口。按日期运行，先算事实，再绑定同一份事实的研判与页面。"""
import argparse
from pathlib import Path
import hashlib, json, tempfile
import pandas as pd
from members import prepare
from measure import measure
from cohorts import stage, publish
from check import cross_check
from render import render


def run(d, history, output=None, online=False, fetch=False, seal=False):
    p=json.loads((d/"profile.json").read_text())
    if p.get("version")!=2: raise ValueError("统一入口需使用第二版画像")
    if fetch:
        from capture import capture
        capture(d,p)
    raw=d/"snapshot.json"
    if not raw.is_file(): raw=d/"raw.csv"
    labels=d/"labels.csv"
    prepare(d,raw,labels if labels.exists() else None)
    if online:
        from collect import collect
        with tempfile.TemporaryDirectory() as tmp:
            collect(d,Path(tmp))
    ix=pd.read_csv(d/"index.csv.gz",dtype={"trade_date":str})
    dates=ix.trade_date.tolist()
    if dates!=sorted(set(dates)) or dates[-1]!=p["date"] or len(dates)<=max(p["review_lags"]):
        raise ValueError("交易日顺序或窗口不符")
    stage(d,history,p,dates)
    facts=measure(d)
    payload=json.dumps(facts,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode()
    (d/"facts.json").write_bytes(payload)
    cross_check(d)
    digest=hashlib.sha256(payload).hexdigest()
    print("facts_hash",digest)
    if output is None:
        if seal: print("已封存",publish(facts,history))
        return
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        dest=Path(tmp)/"board.html"
        render(d,dest)
        frozen=publish(facts,history)
        dest.replace(output)
    print("已封存",frozen,"研究页",output)


if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("folder",type=Path)
    a.add_argument("--capture",action="store_true",help="从同花顺读取当期表与概念摘要")
    a.add_argument("--collect",action="store_true",help="按画像重取行情")
    a.add_argument("--history",required=True,type=Path,help="各日期共用的本地冻结档案目录")
    a.add_argument("--seal",action="store_true",help="只需核实并封存今日组合时使用")
    a.add_argument("--output",type=Path,help="有研判后输出 HTML 并封存，同版本不改写")
    args=a.parse_args()
    if args.output:
        if args.output.suffix.lower()!=".html": a.error("输出应为 HTML")
        args.output.parent.mkdir(parents=True,exist_ok=True)
    run(args.folder,args.history,args.output,args.collect,args.capture,args.seal)
