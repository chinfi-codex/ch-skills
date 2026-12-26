"""按已封存的 t-1 截面产生下一观察批次草案。交易日序由外部日历提供。"""
import json, argparse
from pathlib import Path
import pandas as pd


def propose(facts, previous, sessions, evaluation):
    p=facts["profile"]
    i=sessions.index(evaluation)
    if not (0<i<len(sessions)-1 and sessions==sorted(set(sessions)) and p["date"]==sessions[i-1]):
        raise ValueError("交易日历或排名输入时点错误")
    if previous:
        if previous["index"]!=p["index"] or previous["effective"]>evaluation or sessions.index(previous["evaluation"])+5!=i:
            raise ValueError("旧批次归属、生效时点或五日周期错误")
    if facts["history"][-1]["date"]!=p["date"]:
        raise ValueError("截面未对齐")
    frame=pd.DataFrame(facts["stocks"]).set_index("code")
    percentile=frame.avg20.rank(method="average",pct=True)
    eligible=frame[~frame.st & frame.tier.isin(["A","B"]) & frame.r60.notna()
                    & frame.rs20.notna() & frame.amount.notna() & frame.branch.ne("未分类")
                    & (percentile>=.60) & (frame.avg20>=p["min_amount"])]
    ranked=eligible.reset_index().sort_values(["rs20","amount","code"],ascending=[False,False,True])
    rank={code:n+1 for n,code in enumerate(ranked.code)}
    old=previous["members"] if previous else {}
    kept,removed,counts={},{},{}
    def add(code,start):
        branch=frame.loc[code,"branch"]
        if counts.get(branch,0)>=p.get("branch_cap",2):
            return False
        kept[code]=start
        counts[branch]=counts.get(branch,0)+1
        return True
    routine=0
    for code,start in sorted(old.items(),key=lambda it:(it[1],rank.get(it[0],999999))):
        if start>evaluation:
            raise ValueError("未来批次")
        if code not in rank:
            removed[code]="资格失效或本期无数据，需人工复核"
        elif i-sessions.index(start)+1>=10 and rank[code]>p.get("retain_rank",12) and routine<2:
            removed[code]="缓冲区外"
            routine+=1
        elif not add(code,start):
            removed[code]="分支上限"
    target=p.get("target",8)
    for code in ranked.code[:target]:
        if len(kept)>=target:
            break
        if code not in old:
            add(code,sessions[i+1])
    return {"index":p["index"],"asof":p["date"],"evaluation":evaluation,
            "effective":sessions[i+1],"members":kept,"removed":removed,
            "top":list(ranked.code[:target]),"missing":max(target-len(kept),0),
            "source":facts["files"]["members.csv"],"purpose":"discovery_only"}


if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("facts",type=Path)
    a.add_argument("calendar",type=Path,help="JSON 交易日字符串数组")
    a.add_argument("evaluation")
    a.add_argument("--previous",type=Path)
    args=a.parse_args()
    print(json.dumps(propose(json.loads(args.facts.read_text()),
          json.loads(args.previous.read_text()) if args.previous else None,
          json.loads(args.calendar.read_text()),args.evaluation),ensure_ascii=False,indent=2))
