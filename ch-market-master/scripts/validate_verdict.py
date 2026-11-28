#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
成稿契约校验（ch-market-master 的"写完自己过一遍"那只手）。

职责：检查一份《市场主控研判》的 frontmatter 是否符合 master-verdict/1 契约、
正文有没有踩禁用语、该有的章节在不在。**只做机械核对**：判断写得对不对、
触发器定得合理不合理，不在本脚本范围。

为什么要有这只手：下一期的"上期结算"全靠本期 frontmatter 里的触发器与裁决块；
契约不严，跨期结算就断。禁用语沿用 dms 仓位矩阵的三条硬拦正则，外加结论编号、
规则代号、绝对仓位词——这些词在读者眼里要么是行话，要么越过了研究语言的边界。

用法：
  python3 scripts/validate_verdict.py --report journal/产业跟踪/2026-11-28市场主控研判.md
  python3 scripts/validate_verdict.py --report xxx.md --mode morning

退出码：0 通过（可以有警告）；1 有硬错误；2 用法错误（文件不存在等）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

CONTRACT = "master-verdict/1"
TIERS = {"S": "进攻", "A": "标准", "B": "中性", "C": "防守", "D": "冰点布局"}
RISKS = ("低", "中", "高")
CONFIDENCE = ("高", "中", "低")
LINES = ("撤退线", "确认线", "升级线", "兑现线", "观察线")
RESULTS = ("已兑现", "已证伪", "待定")
# 状态 → 单线口径：前四个来自 dms position_matrix.md；dms 没定义的四个状态，
# 主控默认按"观察 / 不跟踪"处理，不另造敞口档。
STATE_STANCE = {"主线确认": "满配候选", "再聚焦": "满配候选", "高位分歧": "减半观察",
                "退潮": "退出该线敞口", "沉寂": "不跟踪"}
# dms 没定义口径的四个状态，主控的默认处理（见 references/market-signals.md 第五节）
DEFAULT_STANCE = {"低位启动": "观察", "在场候选": "观察", "修复": "观察"}
EXPECTED_STANCE = {**STATE_STANCE, **DEFAULT_STANCE}
STATES = ("低位启动", "在场候选", "主线确认", "高位分歧", "退潮", "修复", "再聚焦", "沉寂")
STANCES = ("满配候选", "减半观察", "退出该线敞口", "观察", "不跟踪")
EXTRA_RISKS = ("地缘", "海外特异", "政策事件", "数据缺口")
SECTIONS = {
    "morning": ("摘要", "上期结算", "宏观信号", "市场信号", "综合研判", "触发器"),
    "weekly": ("摘要", "上期结算", "宏观信号", "市场信号", "产业链证据", "综合研判", "触发器"),
    "adhoc": (),
}
LENGTH = {"morning": (1500, 6000), "weekly": (3000, 12000), "adhoc": (0, 10 ** 9)}

# 禁用语（硬错误）。第 2–4 条原样取自 dms outputs.yaml 的 forbidden_patterns；
# 第 1 条是在 dms 那条"建议…买入"基础上的加严版：句中的"建议买入某某"也要拦，
# 并把 dms 仓位矩阵点名的减仓 / 建仓 / 清仓一并纳入。
FORBIDDEN = [
    ("交易指令", r"(?:建议|可考虑|可以考虑|不妨|应当|应该|宜|请|务必)"
                 r"[^。；\n]{0,16}(?:买入|卖出|加仓|减仓|止损|建仓|清仓)"),
    ("交易指令", r"(?:建议读者|建议投资者|我们建议|操作建议|交易建议|可考虑|应当|应该|宜|请|务必)"
                 r"[^。；\n]{0,24}(?:买入|卖出|加仓|止损)"),
    ("交易指令", r"(?m)^(?:[-*]\s*)?(?:买入|卖出|加仓|止损)(?:[：:\s]|$)"),
    ("目标价", r"(?m)^(?:[-*]\s*)?(?:目标价|止损价)\s*(?:为|设为|看到|上看|下看|[:：])?"
               r"\s*(?:人民币|[¥￥$])?\s*\d"),
    ("目标价", r"目标价"),
    ("绝对仓位词", r"满仓|清仓|空仓"),
    ("结论编号", r"C-[^\s|（）()【】\[\]]{1,24}-\d{1,3}"),
    ("规则/字段代号", r"\b[A-Z]{2,}_[A-Z0-9_]{2,}\b"),
]
OBSERVABLE = re.compile(r"\d|成交额|占比|日线|收复|跌破|站上|反超|结算|会议|公布|财报|停火")


def split_frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    raw = text[3:end].strip()
    body = text[end + 4:]
    try:
        import yaml

        data = yaml.safe_load(raw)
        return (data if isinstance(data, dict) else {}), body
    except Exception as exc:
        return {"_error": f"{type(exc).__name__}: {exc}"}, body


def validate(text: str, mode_hint: Optional[str] = None, filename: str = "") -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []
    data, body = split_frontmatter(text)

    def err(note: str) -> None:
        errors.append(note)

    def warn(note: str) -> None:
        warnings.append(note)

    if not data:
        err("frontmatter 缺失或为空：文件必须以 --- 开头并带 master-verdict/1 裁决块")
        return {"ok": False, "errors": errors, "warnings": warnings, "stats": {}}
    if data.get("_error"):
        err(f"frontmatter 不是合法 YAML：{data['_error']}")
        return {"ok": False, "errors": errors, "warnings": warnings, "stats": {}}

    mode = str(data.get("mode") or mode_hint or "morning")
    if mode not in SECTIONS:
        err(f"mode 只能是 morning / weekly / adhoc，收到 {mode!r}")

    # ---- 顶层必填 ----
    for key in ("title", "type", "created", "updated", "hook", "base_view"):
        if not data.get(key):
            err(f"缺必填字段 {key}")
    if data.get("contract") != CONTRACT:
        err(f"contract 必须写 {CONTRACT}，收到 {data.get('contract')!r}")
    sources = data.get("sources")
    if not isinstance(sources, int) or sources < 0:
        err("sources 必须是非负整数（本期实际引用的证据条目数）")
    file_date = re.search(r"(\d{4}-\d{2}-\d{2})", filename)
    if file_date and str(data.get("created")) != file_date.group(1):
        err(f"created（{data.get('created')}）与文件名日期（{file_date.group(1)}）不一致")
    hook = str(data.get("hook") or "")
    if len(hook) > 130:
        warn(f"hook {len(hook)} 字，超过 130 字（站点索引摘要的长度上限）")

    window = data.get("window") if isinstance(data.get("window"), dict) else {}
    for key in ("from", "to"):
        if not window.get(key):
            err(f"window.{key} 缺失（本期取证窗口的起止时刻）")

    # ---- 裁决块 ----
    verdict = data.get("verdict") if isinstance(data.get("verdict"), dict) else {}
    if not verdict:
        err("缺 verdict 裁决块")
    tier, tier_prev = verdict.get("tier"), verdict.get("tier_prev")
    if tier not in TIERS:
        err(f"verdict.tier 必须是 S/A/B/C/D，收到 {tier!r}")
    if tier_prev is not None and tier_prev not in TIERS:
        err(f"verdict.tier_prev 必须是 S/A/B/C/D 或留空，收到 {tier_prev!r}")
    if tier and tier_prev and tier != tier_prev and not verdict.get("tier_driver"):
        err("档位较上期变了，verdict.tier_driver 必须写明是哪根轴定的")
    if verdict.get("macro_risk") not in RISKS:
        err(f"verdict.macro_risk 必须是 低/中/高，收到 {verdict.get('macro_risk')!r}")
    if verdict.get("confidence") not in CONFIDENCE:
        err(f"verdict.confidence 必须是 高/中/低，收到 {verdict.get('confidence')!r}")
    if not verdict.get("trend_state"):
        err("缺 verdict.trend_state（趋势轴状态与相位，照抄 dms）")
    for risk in verdict.get("extra_risks") or []:
        if risk not in EXTRA_RISKS:
            warn(f"附加风险项 {risk!r} 不在约定词表 {EXTRA_RISKS} 里，读者可能对不上")

    # ---- 主线清单 ----
    main_lines = data.get("main_lines") if isinstance(data.get("main_lines"), list) else None
    if main_lines is None:
        err("缺 main_lines（可为空列表，表示本期无主线）")
        main_lines = []
    for index, line in enumerate(main_lines):
        if not isinstance(line, dict) or not line.get("name"):
            err(f"main_lines[{index}] 缺 name")
            continue
        if line.get("state") not in STATES:
            warn(f"主线「{line['name']}」的 state={line.get('state')!r} 不在生命周期八态里")
        if line.get("stance") not in STANCES:
            err(f"主线「{line['name']}」的 stance={line.get('stance')!r} 不在词表 {STANCES} 里")
        state_name = str(line.get("state"))
        expected = EXPECTED_STANCE.get(state_name)
        if expected and line.get("stance") != expected:
            source = "dms 口径应为" if state_name in STATE_STANCE else "dms 未定义该状态，主控默认按"
            warn(f"主线「{line['name']}」状态是 {state_name}，{source}「{expected}」，"
                 f"本期写的是「{line.get('stance')}」——除非有理由，否则按口径写")

    # ---- 触发器 ----
    triggers = data.get("triggers") if isinstance(data.get("triggers"), list) else None
    if triggers is None:
        err("缺 triggers（可为空列表，但晨报至少要有 1 条）")
        triggers = []
    if mode == "morning" and not triggers:
        err("晨报至少要有 1 条触发器")
    seen: List[str] = []
    for index, trig in enumerate(triggers):
        if not isinstance(trig, dict):
            err(f"triggers[{index}] 不是对象")
            continue
        tid = str(trig.get("id") or "")
        if not re.match(r"^T\d+$", tid):
            err(f"triggers[{index}].id 应形如 T1、T2，收到 {tid!r}")
        elif tid in seen:
            err(f"触发器编号重复：{tid}")
        seen.append(tid)
        if trig.get("line") not in LINES:
            err(f"触发器 {tid or index} 的 line 必须是 {'/'.join(LINES)}，收到 {trig.get('line')!r}")
        condition = str(trig.get("if") or "")
        if not condition or not trig.get("then"):
            err(f"触发器 {tid or index} 的 if / then 都不能为空")
        elif not OBSERVABLE.search(condition):
            warn(f"触发器 {tid} 的条件里没有可观测的量（数字、日期或行情位），"
                 f"下期没法机械核对：{condition[:40]}")
    for index, item in enumerate(data.get("settled") or []):
        if not isinstance(item, dict) or item.get("result") not in RESULTS:
            err(f"settled[{index}] 的 result 必须是 已兑现/已证伪/待定")
    for index, item in enumerate(data.get("arrival_decisions") or []):
        if not isinstance(item, dict) or not item.get("domain") or not item.get("action"):
            warn(f"arrival_decisions[{index}] 缺 domain 或 action")

    # ---- 正文 ----
    body_chars = len(re.sub(r"\s", "", body))
    low, high = LENGTH.get(mode, (0, 10 ** 9))
    if body_chars < low or body_chars > high:
        warn(f"正文 {body_chars} 字，超出 {mode} 的建议区间 {low}–{high} 字")
    if re.search(r"(?m)^---\s*$", body):
        err("正文里有独立的 --- 分隔行：渲染后会变成字面 <p>---</p>，删掉")
    for name in SECTIONS.get(mode, ()):
        if not re.search(rf"(?m)^#+\s.*{re.escape(name)}", body):
            err(f"正文缺「{name}」章节")
    for label, pattern in FORBIDDEN:
        found = re.search(pattern, body)
        if found:
            start = max(0, found.start() - 12)
            err(f"正文出现禁用语（{label}）：…{body[start:found.end() + 12].strip()}…")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "mode": mode,
            "tier": f"{tier_prev or '—'}→{tier or '—'}",
            "macro_risk": verdict.get("macro_risk"),
            "main_lines": len(main_lines),
            "triggers": len(triggers),
            "settled": len(data.get("settled") or []),
            "body_chars": body_chars,
        },
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="成稿契约校验：frontmatter 裁决块、禁用语、章节完整性")
    parser.add_argument("--report", type=str, required=True, help="研判 Markdown 路径")
    parser.add_argument("--mode", type=str, default=None, choices=sorted(SECTIONS),
                        help="不看 frontmatter 里的 mode 时用它覆盖")
    parser.add_argument("--indent", type=int, default=None)
    args = parser.parse_args(argv)

    path = Path(args.report).expanduser()
    if not path.is_file():
        print(json.dumps({"ok": False, "errors": [f"文件不存在：{path}"]}, ensure_ascii=False), file=sys.stderr)
        return 2
    try:
        result = validate(path.read_text(encoding="utf-8-sig"), args.mode, path.name)
    except OSError as exc:
        print(json.dumps({"ok": False, "errors": [f"读取失败：{exc}"]}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=args.indent))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
