"""取指定日期的公开同花顺 F10 表与概念报价。日表日期不代表实际入指时刻。"""
import argparse
import datetime as dt
import hashlib
import json
import re
from pathlib import Path
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
import requests


def extract(profile, raw, price, fetched_at):
    code, board, date = (profile[k] for k in ("index", "board_id", "date"))
    soup = BeautifulSoup(raw.decode("gb18030", "replace"), "html.parser")
    text = " ".join(soup.stripped_strings)
    if not soup.title or (profile["name"]+"("+code+")") not in soup.title.text:
        raise ValueError("F10 身份或权限不符")
    head = int(re.search(r"概念股数量[：:]\s*(\d+)家",text)[1])
    data = json.loads(soup.select_one("#concept_data").get_text())["result"]
    label = data["report"]
    entries = data["listdata"][label]
    if label.replace("-","") != date or head != len(entries) or head != len({x[0] for x in entries}):
        raise ValueError("日表日期、表头家数或唯一性不符")
    rows = [dict(代码=r[0],名称=r[1],snapshot=date,
                 reason_sha256=hashlib.sha256(str(r[-1]).strip().encode()).hexdigest()) for r in entries]
    table = dict(index=code,report_date=date,fetched_at=fetched_at,count=head,rows=rows,
                 source=f"https://basic.10jqka.com.cn/48/{code}/",sha256=hashlib.sha256(raw).hexdigest())
    qtext = " ".join(BeautifulSoup(price.decode("gb18030","replace"),"html.parser").stripped_strings)
    if profile["name"] not in qtext or not re.search(r"\b"+code+r"\b",qtext):
        raise ValueError("概念页代码不一致")
    def get(pattern, n=1):
        match = re.search(pattern,qtext)
        if not match:
            raise ValueError("概念页字段缺失 "+pattern)
        return float(match[n])
    rank=r"涨幅排名\s*(\d+)/(\d+)"
    counts=r"涨跌家数\s*(\d+)\s+(\d+)"
    result=dict(index=code,date=date,checked=fetched_at[:10],
        source=f"https://q.10jqka.com.cn/gn/detail/code/{board}/",
        close=get(r"\b"+code+r"\s+([\d.]+)"),amount=get(r"成交额\(亿\)\s*([\d.]+)"),
        net=get(r"资金净流入\(亿\)\s*([+\-\d.]+)"),rank=int(get(rank)),total=int(get(rank,2)),
        up=int(get(counts)),down=int(get(counts,2)))
    result["return"]=get(r"板块涨幅\s*([+\-\d.]+)%")
    return table,result


def capture(folder,profile,archive=None):
    """archive 是已保存的两张原页所在目录。无法联网时可用已核实的同字段导出。"""
    code=profile["index"]
    if not re.fullmatch(r"\d{6}",code) or not re.fullmatch(r"\d{6}",profile["board_id"]):
        raise ValueError("代码不合法")
    if archive:
        path=archive/(code+"list.html")
        raw,price=path.read_bytes(),(archive/(code+"quote.html")).read_bytes()
        stamp=dt.datetime.fromtimestamp(path.stat().st_mtime,ZoneInfo("Asia/Shanghai"))
    else:
        def fetch(url):
            res=requests.get(url,timeout=25,headers={"User-Agent":"Mozilla/5.0"})
            res.raise_for_status()
            return res.content
        raw=fetch(f"https://basic.10jqka.com.cn/48/{code}/")
        price=fetch(f"https://q.10jqka.com.cn/gn/detail/code/{profile['board_id']}/")
        stamp=dt.datetime.now(ZoneInfo("Asia/Shanghai"))
    table,quote=extract(profile,raw,price,stamp.isoformat(timespec="seconds"))
    profile.update(snapshot_time=stamp.strptime(profile["date"],"%Y%m%d").strftime("%Y-%m-%d")+" 同花顺日表",
                   fetched_at=table["fetched_at"],source=table["source"],source_hash=table["sha256"],
                   universe_size=table["count"])
    for name,value in (("snapshot",table),("quote",quote),("profile",profile)):
        (folder/(name+".json")).write_text(json.dumps(value,ensure_ascii=False,indent=2))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("folder",type=Path)
    parser.add_argument("--archive",type=Path)
    args=parser.parse_args()
    capture(args.folder,json.loads((args.folder/"profile.json").read_text()),args.archive)
