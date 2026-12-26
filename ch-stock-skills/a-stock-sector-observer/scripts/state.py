"""板块观察的可检验规则。状态仅用于研究，不产生委托。"""
from dataclasses import dataclass
from typing import Optional


def trend(r20, close, ma20, slope, threshold):
    if any(x is None or x != x for x in (r20,close,ma20,slope)):
        return None
    if r20 >= threshold and close > ma20 and slope > 0:
        return "上涨"
    if r20 <= -threshold and close < ma20 and slope < 0:
        return "下跌"
    return "震荡"


def break3(deviations, health):
    # 确认日只触发一次，持续处于均线下方不重复记事件
    return (len(deviations) == 4 and deviations[0] >= 0
            and all(d < 0 for d in deviations[1:])
            and deviations[-1] < -1 and health <= 45)


@dataclass
class Memory:
    state: str = "L0"
    clean: int = 0
    enter: int = 0
    reenter: int = 0
    bottom: int = 0
    since_l2: int = 99
    yellow: int = 0


def advance(m, *, valid, red=False, shock=False, up=False, divergence=False,
            b=None, h=None, above=False, bottom=False):
    if not valid or b is None or h is None:
        return m, "冻结"
    yellow = 3 if shock else max(m.yellow-1,0)
    safe = not (red or yellow)
    eligible = safe and up and not divergence
    enter = eligible and b >= 55 and h >= 70
    hold = eligible and b >= 45 and h >= 60
    reenter = enter and b >= 60 and h >= 80 and above
    bottom = safe and not up and bottom
    n = Memory(m.state, (m.clean+1 if safe else 0), (m.enter+1 if enter else 0),
               (m.reenter+1 if reenter else 0), (m.bottom+1 if bottom else 0),
               m.since_l2+1,yellow)
    if red:
        n.state = "L4"
    elif m.state == "L4":
        if n.clean >= 3 and n.reenter >= 2:
            n.state = "L2"
        elif n.clean >= 3 and n.bottom >= 2:
            n.state = "L1"
        elif n.clean >= 5:
            n.state = "L0"
    elif yellow:
        n.state = "L0" if m.state == "L0" else "L3"
    elif m.state == "L2":
        n.state = "L2" if hold else "L3"
    elif n.enter >= 2:
        n.state = "L2"
    elif n.bottom >= 2:
        n.state = "L1"
    elif m.state == "L3" and n.since_l2 <= 5:
        n.state = "L3"
    elif m.state == "L1" and bottom:
        n.state = "L1"
    else:
        n.state = "L0"
    if n.state == "L2":
        n.since_l2 = 0
    return n, "有效"
