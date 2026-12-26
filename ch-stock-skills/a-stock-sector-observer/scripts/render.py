"""组装离线结果页。文字结论独立输入，对外不嵌入研究协议和状态机。"""
import argparse, json, hashlib, re, os, tempfile
from pathlib import Path


def render(folder, output):
    data = json.loads((folder/"facts.json").read_text())
    view = json.loads((folder/"view.json").read_text())
    p = data["profile"]
    if p.get("version")==2:
        if view.get("facts_hash")!=hashlib.sha256((folder/"facts.json").read_bytes()).hexdigest():
            raise ValueError("文字未绑定本轮数据，复核后更新 facts_hash")
    if any(view[k]!=p[k] for k in ("name","date")):
        raise ValueError("板块或日期不一致")
    for f, digest in data["files"].items():
        if (f not in ["profile.json","members.csv","index.csv.gz","bars.csv.gz","quote.json","snapshot.json","prior_list.csv","labels.csv","raw.csv"] and not re.fullmatch(r"frozen_\d{8}\.json",f)) or hashlib.sha256((folder/f).read_bytes()).hexdigest()!=digest:
            raise ValueError("底稿变化，需重算")
    if data.get("quote") is not None and json.loads((folder/"quote.json").read_text())!=data["quote"]:
        raise ValueError("行情摘要需要重新核验")
    keys = ["headline","summary","price","relative","breadth","rotation","branch","roles","watch"]
    data["view"] = {k:view[k] for k in keys}
    if re.search(r"方法论|研究协议|S-L\d|状态机|[Hh]arness|回测|[Ss]kill|公式|算法|阈值",str(data["view"])):
        raise ValueError("结果页混入方法或执行内容")
    if len(view["watch"])!=3 or any(len(w)!=3 for w in view["watch"]):
        raise ValueError("需要三条观察")
    data["profile"] = {k:p[k] for k in ("name","date","benchmark_name","index","board_id","snapshot_time","industry_name","source","fetched_at") if k in p}
    data.pop("files")
    if data.get("audit"):
        a=data["audit"]
        data["audit"]={k:a[k] for k in ("relative","reconciliation","capacity","reviews")}
        data["audit"]["changes"]=[{k:v for k,v in c.items() if k!="source"} for c in a["groups"]["changes"]]
        for review in a["reviews"]:
            if review["frozen"]["status"]=="已封存":
                for key in ("elastic","capacity","core"):
                    review["frozen"][key].pop("codes",None)
    cols = "date open high low close amount r1 r5 r10 r20 r60 m1 m5 m10 m20 m60 rs1 rs5 rs10 rs20 rs60 i1 i5 i10 i20 i60 irs1 irs5 irs10 irs20 irs60 b5 b10 b20 b60 ma5 ma20 ma60 maN above up down flat coverage median cr10 dayPos volRatio gap trend core other health coreGap shocks core5 other5 benchmark".split()
    data["history"] = [{k:row.get(k) for k in cols} for row in data["history"][-121:]]
    data["stocks"] = [{k:v for k,v in s.items() if k not in ["snapshot","shock","reference","basis","alternate"]} for s in data["stocks"]]
    payload = json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":")).replace("<",r"\u003c")
    tpl = (Path(__file__).resolve().parents[1]/"assets"/"board.html").read_text()
    html = tpl.replace("__BOARD_DATA__",payload)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w",dir=output.parent,delete=False,encoding="utf8") as f:
        f.write(html)
    os.replace(f.name,output)
    print(output,hashlib.sha256(output.read_bytes()).hexdigest())


if __name__=="__main__":
    a = argparse.ArgumentParser()
    a.add_argument("folder",type=Path)
    a.add_argument("output",type=Path)
    args = a.parse_args()
    render(args.folder,args.output)
