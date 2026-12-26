"""离线回归。只读给定的可选底稿，测试样例写在临时目录。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import csv, json, sys
import pandas as pd
import numpy as np
from state import Memory, advance, break3, trend
from members import prepare
from leaders import propose
from measure import measure
from render import render


def state_checks():
    assert trend(5,110,100,1,5)=="上涨"
    assert trend(-5,90,100,-1,5)=="下跌"
    assert trend(10,90,100,-1,5)=="震荡"
    assert trend(None,90,100,-1,5) is None
    assert not break3([2,-2,.01,-2],40)
    assert not break3([-1,-2,-1,-2],40)
    assert break3([0,-2,-1,-2],45)
    good=dict(valid=True,b=63,h=85,up=True,above=True)
    mem=Memory()
    for expected in ["L0","L2"]:
        mem=advance(mem,**good)[0]
        assert mem.state==expected
    mem=advance(mem,shock=True,**good)[0]
    assert mem.state=="L3"
    mem=advance(mem,red=True,shock=True,**good)[0]
    assert mem.state=="L4"
    assert advance(mem,valid=False)==(mem,"冻结")
    for expected in ["L4","L4","L4","L4","L2"]:
        mem=advance(mem,**good)[0]
        assert mem.state==expected
    mem=Memory(state="L4")
    for _ in range(5):
        mem=advance(mem,valid=True,b=13,h=50)[0]
    assert mem.state=="L0"
    for _ in range(2):
        mem=advance(mem,valid=True,b=35,h=60,bottom=True)[0]
    assert mem.state=="L1"


def fake_case(tmp):
    # 两个模拟标的相同的当日涨幅，预热充分。没有分支或领导池。
    profile=dict(name="示例行业",index="999999",board_id="390001",benchmark="000300.SH",
            benchmark_name="样例基准",date="20250131",snapshot_time="2025-01-31 16:00",
            anchor_date="20240401",universe_size=2,threshold=3,capacity=1,min_amount=.1,
            max_float=80,min_up_capture=1,max_bias=20,group_min=3,shock_min=2)
    (tmp/"profile.json").write_text(json.dumps(profile))
    (tmp/"sample.csv").write_text("股票代码,股票简称\n000001,样本甲\n600002,样本乙\n")
    prepare(tmp,tmp/"sample.csv")
    n=130
    days=pd.bdate_range(end="20250131",periods=n).strftime("%Y%m%d")
    price=100*(1.002**np.arange(n))
    ix=pd.DataFrame(dict(trade_date=days,open=price,close=price,high=price*1.01,low=price*.99,
                 amount=2e8,benchmark=100.,session=range(n)))
    ix.to_csv(tmp/"index.csv.gz",index=False)
    bars=pd.concat([pd.DataFrame(dict(ts_code=code,trade_date=days,open=price,close=price,
          pre_close=price/1.002,high=price*1.01,low=price*.99,amount=100000,vol=10000,pct_chg=.2,
          up_limit=price*1.1,down_limit=price*.9,circ_mv=100000,total_mv=120000,
          pe_ttm=12.,pb=1.5,turnover_rate=2.)) for code in ["000001.SZ","600002.SH"]])
    bars.to_csv(tmp/"bars.csv.gz",index=False)
    facts=measure(tmp)
    x=facts["history"][-1]
    assert not facts["coreEnabled"] and x["trend"]=="上涨" and x["b20"]==100
    assert abs(facts["stocks"][0]["rs20"])<1e-5 and x["rs20"]==x["r20"]
    assert x["amount"]==x["share"]==2 and x["volRatio"]==1
    assert facts["blocks"][-1]["days"]==9
    (tmp/"facts.json").write_text(json.dumps(facts))
    view=dict(name=profile["name"],date=profile["date"],headline="样例",summary="合成",price="量价",
              relative="比较",breadth="广度",rotation="走势",branch="",roles="",watch=[["观察","读数","复核"]]*3)
    (tmp/"view.json").write_text(json.dumps(view))
    render(tmp,tmp/"check.html")
    result=(tmp/"check.html").read_text()
    assert "人形机器人" not in result and "__BOARD_DATA__" not in result
    bars.loc[bars.ts_code=="000001.SZ","ts_code"]="000003.SZ"
    bars.to_csv(tmp/"bars.csv.gz",index=False)
    try:
        measure(tmp)
    except ValueError as e:
        assert "板块外" in str(e)
    else:
        raise AssertionError("混入范围外股票未被拒绝")
    bars.loc[bars.ts_code=="000003.SZ","ts_code"]="000001.SZ"
    bars.to_csv(tmp/"bars.csv.gz",index=False)


def cross_check(folder):
    facts=json.loads((folder/"facts.json").read_text())
    assert facts==measure(folder)
    last=facts["history"][-1]
    stocks=facts["stocks"]
    assert last["up"]+last["down"]+last["flat"]==last["coverage"]
    assert sum(s["r1"] is not None and s["r1"]>0 for s in stocks)==last["up"]
    # 在结算日没有复权异常的样例上复算昨日和当日涨跌家数、相对收益与成交额。
    raw=pd.read_csv(folder/"bars.csv.gz",dtype={"trade_date":str})
    ix=pd.read_csv(folder/"index.csv.gz",dtype={"trade_date":str})
    for day in facts["history"][-2:]:
        rows=raw[raw.trade_date==day["date"]]
        assert sum(rows.pct_chg>0)==day["up"] and sum(rows.pct_chg<0)==day["down"]
        assert abs(rows.amount.sum()/1e5-day["share"])<.001
    for n in [1,5,20,60]:
        a,b=ix.iloc[-1],ix.iloc[-1-n]
        assert abs(100*(a.close/b.close-a.benchmark/b.benchmark)-last["rs"+str(n)])<.00001
    if facts["coreEnabled"]:
        assert sum(ok["bias"] is not None and ok["bias"]>=0 for ok in stocks)==last["above"]
    calendar=pd.bdate_range(start=last["date"],periods=9).strftime("%Y%m%d").tolist()
    check=propose(facts,None,calendar,calendar[1])
    assert check["effective"]==calendar[2]
    try:
        propose(facts,None,calendar,calendar[2])
    except ValueError:
        pass
    else:
        raise AssertionError("拒绝不对齐日期")
    print("本期复算通过",last["date"],len(stocks))


if __name__=="__main__":
    state_checks()
    with TemporaryDirectory() as dirname:
        fake_case(Path(dirname))
    if len(sys.argv)>1:
        cross_check(Path(sys.argv[1]))
    print("状态、降级、时间和样本边界均已检查")
