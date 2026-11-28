#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
上游报告摘要器（ch-market-master 的"别人已经写好的判断，拣关键块"那只手）。

职责：把金库 journal 里各上游报告的 hook 与指定章节抽出来，每块限长，缺块只登记
不报错。**不做任何改写、归纳或评价**——抽出来的原文怎么用，交给模型。

为什么要有这只手：一份趋势复盘 2 万字节、一份地缘日报 2.7 万字节，全链路读全文
一期要 13 万字节；而主控真正要的是每份报告的"结论块"（hook、一句话判断、档位
裁决、主线结论）。这只手把每份压到 1–3 千字节，全链路摘要控制在 1 万字节上下。

覆盖的报告与抽哪些块见下方 REPORTS 登记表；标题匹配用正则，认不到就记进 missing。

用法：
  python3 scripts/upstream_digest.py
  python3 scripts/upstream_digest.py --only dms,geo --indent 2
  python3 scripts/upstream_digest.py --vault /path/to/1-AlphaVault

环境变量：ALPHAVAULT_ROOT（金库根目录，必需；也可用 --vault 传。本机私有路径不入库，放 config/local.env）。不连数据库。

退出码：0 正常（允许个别报告缺失或过期）；2 参数错误。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


STALE_DAYS = 10  # 超过这个天数没出新期，标 stale（多半是停更，不等于故障）

# 报告登记表：dir 相对金库根；pattern 的第一个捕获组是报告日期；
# blocks 里 heading 是标题正则，max_chars 是该块保留的上限（字符）。
REPORTS: List[Dict[str, Any]] = [
    dict(key="dms", label="A 股趋势复盘", dir="journal/趋势复盘",
         pattern=r"^(\d{4}-\d{2}-\d{2})趋势复盘\.md$",
         blocks=[
             dict(name="盘面判断", heading=r"一句话盘面判断", max_chars=800),
             dict(name="宏观记分卡", heading=r"宏观风险记分卡", max_chars=900),
             dict(name="大盘温度四卡", heading=r"大盘温度四卡", max_chars=1500, highlights=True),
             dict(name="主线总览", heading=r"产业趋势主线总览", max_chars=1100, highlights=True),
             dict(name="亏钱效应", heading=r"亏钱效应", max_chars=500),
         ]),
    dict(key="usmarket", label="美股观察池日报", dir="journal/趋势复盘",
         pattern=r"^(\d{4}-\d{2}-\d{2})美股观察池日报\.md$",
         blocks=[
             dict(name="今晚一句话", heading=r"今晚一句话", max_chars=600),
             dict(name="大盘", heading=r"大盘（QQQ）", max_chars=400),
             dict(name="板块赚钱效应", heading=r"板块赚钱效应", max_chars=600),
             dict(name="池外新方向", heading=r"池外新方向", max_chars=400),
         ]),
    dict(key="geo", label="地缘日报", dir="journal/地缘宏观",
         pattern=r"^geopolitical_daily_(\d{4}-\d{2}-\d{2})\.md$",
         blocks=[
             dict(name="一句话结论", heading=r"一句话结论", max_chars=900),
             dict(name="战况速览", heading=r"战况速览", max_chars=1000),
         ]),
    dict(key="ai_daily", label="AI 日报", dir="journal/产业跟踪",
         pattern=r"^ai_daily_(\d{4}-\d{2}-\d{2})\.md$",
         blocks=[
             dict(name="一句话结论", heading=r"一句话结论", max_chars=700),
             dict(name="资本与政策", heading=r"资本与政策", max_chars=600),
         ]),
    dict(key="pool", label="涨停强势池日报", dir="journal/趋势复盘/涨停强势池",
         pattern=r"^(\d{4}-\d{2}-\d{2})\.md$",
         blocks=[
             dict(name="介入提醒", heading=r"介入提醒", max_chars=400),
             dict(name="今日新入池", heading=r"今日新入池", max_chars=400),
             dict(name="移除与预警", heading=r"移除与预警", max_chars=500),
         ]),
    dict(key="legacy_brief", label="产业链日报", dir="journal/产业跟踪",
         pattern=r"^(\d{4}-\d{2}-\d{2})产业链日报\.md$",
         blocks=[dict(name="摘要", heading=r"摘\s*要", max_chars=900)]),
    dict(key="weekly_review", label="周复盘", dir="journal/日周报",
         pattern=r"^(\d{4}-\d{2}-\d{2})周复盘\.md$",
         blocks=[dict(name="结论", heading=r"(^|\d+\.\s*)结论", max_chars=900)]),
]

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_HIGHLIGHT = re.compile(r"==(.+?)==", re.S)


# ---------------------------------------------------------------------------
# 通用文本工具
# ---------------------------------------------------------------------------
def split_frontmatter(text: str) -> Tuple[Dict[str, str], str]:
    """拆出 YAML frontmatter。解析失败不抛异常，退回首行冒号切分。"""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end < 0:
        return {}, text
    raw = text[3:end].strip()
    body = text[end + 4:]
    try:
        import yaml  # PyYAML 缺失时退回简易解析

        data = yaml.safe_load(raw)
        if isinstance(data, dict):
            return {str(k): ("" if v is None else str(v)) for k, v in data.items()}, body
    except Exception:
        pass
    meta: Dict[str, str] = {}
    for line in raw.splitlines():
        if ":" in line and not line.startswith((" ", "\t", "-")):
            key, value = line.split(":", 1)
            meta[key.strip()] = value.strip().strip('"').strip("'")
    return meta, body


def split_sections(text: str) -> List[Dict[str, Any]]:
    """按 Markdown 标题切块：[{level, title, body}]，标题之前的内容归 level 0 的首块。"""
    sections: List[Dict[str, Any]] = []
    current: Dict[str, Any] = {"level": 0, "title": "", "body": []}
    in_code = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
        match = None if in_code else _HEADING.match(line)
        if match:
            sections.append(current)
            current = {"level": len(match.group(1)), "title": match.group(2).strip(), "body": []}
        else:
            current["body"].append(line)
    sections.append(current)
    return sections


def clean_body(lines: List[str]) -> str:
    out = [ln for ln in lines if ln.strip() != "---"]
    text = "\n".join(out).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


def clip(text: str, limit: int) -> Tuple[str, bool, int]:
    """按字符上限裁剪，尽量断在行尾；返回（文本, 是否截断, 原长）。"""
    if len(text) <= limit:
        return text, False, len(text)
    cut = text[:limit]
    newline = cut.rfind("\n")
    if newline > limit // 2:
        cut = cut[:newline]
    return cut.rstrip() + f"\n\n…〔已截断，原长 {len(text)} 字〕", True, len(text)


def section_text(sections: List[Dict[str, Any]], index: int) -> str:
    """一个章节的正文 = 自己的块 + 后面所有层级更深的块，直到同级或更高级标题为止。"""
    level = sections[index]["level"]
    lines: List[str] = []
    for sec in sections[index:]:
        if sec is not sections[index] and sec["level"] <= level:
            break
        lines.extend(sec["body"])
    return clean_body(lines)


def find_section(sections: List[Dict[str, Any]], heading: str) -> Optional[str]:
    pattern = re.compile(heading)
    for index, sec in enumerate(sections):
        if sec["level"] >= 1 and pattern.search(sec["title"]):
            return section_text(sections, index)
    return None


def latest_report(vault: Path, spec: Dict[str, Any]) -> Optional[Tuple[date, Path]]:
    folder = vault / spec["dir"]
    if not folder.is_dir():
        return None
    pattern = re.compile(spec["pattern"])
    best: Optional[Tuple[date, Path]] = None
    for path in folder.iterdir():
        found = pattern.match(path.name)
        if found:
            try:
                day = date.fromisoformat(found.group(1))
            except ValueError:
                continue
            if best is None or day > best[0]:
                best = (day, path)
    return best


# ---------------------------------------------------------------------------
# 趋势复盘的结构化读数（报告是叙事真相源，这里只把几个关键判断抠成字段）
# ---------------------------------------------------------------------------
def parse_dms(meta: Dict[str, str], blocks: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    hook = meta.get("hook", "")
    four = (blocks.get("大盘温度四卡") or {}).get("text", "")
    highlights = " ".join((blocks.get("大盘温度四卡") or {}).get("highlights", []))
    scorecard = (blocks.get("宏观记分卡") or {}).get("text", "")
    out: Dict[str, Any] = {}

    tier_pair = re.search(r"档位\s*([SABCD])\s*[→>-]{1,3}\s*([SABCD])", hook)
    tier_hit = re.search(r"落在\s*([SABCD])\s*(进攻|标准|中性|防守|冰点布局)?\s*档", highlights)
    if tier_hit:
        out["tier"] = tier_hit.group(1)
        out["tier_label"] = (tier_hit.group(2) or "") + "档"
    elif tier_pair:
        out["tier"] = tier_pair.group(2)
    if tier_pair:
        out["tier_prev"] = tier_pair.group(1)
        out["tier_delta"] = f"{tier_pair.group(1)}→{tier_pair.group(2)}"

    risk = re.search(r"风险分级[：:]\s*\*{0,2}\s*(低|中|高)", scorecard)
    if risk:
        out["macro_risk"] = risk.group(1)
    score = re.search(r"计分\s*(\d+)", scorecard)
    if score:
        out["macro_score"] = int(score.group(1))

    trend = re.search(r"趋势状态\*{0,2}[：:]\s*([^\n（(]+?)\s*[（(]第\s*(\d+)\s*日[）)]", four)
    if trend:
        out["trend_state"] = trend.group(1).strip()
        out["trend_state_days"] = int(trend.group(2))
    return out


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def digest_report(vault: Path, spec: Dict[str, Any], today: date) -> Dict[str, Any]:
    out: Dict[str, Any] = {"key": spec["key"], "label": spec["label"]}
    found = latest_report(vault, spec)
    if found is None:
        out.update({"found": False, "reason": f"NO_REPORT in {spec['dir']}"})
        return out
    report_date, path = found
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        out.update({"found": False, "reason": f"READ_ERROR {exc}"})
        return out

    meta, body = split_frontmatter(text)
    sections = split_sections(body)
    blocks: Dict[str, Dict[str, Any]] = {}
    missing: List[str] = []
    for block in spec["blocks"]:
        raw = find_section(sections, block["heading"])
        if raw is None:
            missing.append(block["name"])
            continue
        text_block, truncated, full_len = clip(raw, block["max_chars"])
        entry: Dict[str, Any] = {"text": text_block, "truncated": truncated, "full_chars": full_len}
        if block.get("highlights"):
            entry["highlights"] = [h.strip() for h in _HIGHLIGHT.findall(raw)][:3]
        blocks[block["name"]] = entry

    out.update({
        "found": True,
        "date": report_date.isoformat(),
        "age_days": (today - report_date).days,
        "stale": (today - report_date).days > STALE_DAYS,
        "file": str(path.relative_to(vault)),
        "title": meta.get("title", path.stem),
        "hook": meta.get("hook", "")[:500],
        "sources": meta.get("sources", ""),
        "blocks": blocks,
        "missing": missing,
    })
    if spec["key"] == "dms":
        out["parsed"] = parse_dms(meta, blocks)
    return out


def build(vault: Path, today: date, only: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    wanted = {k.strip() for k in only} if only else None
    reports = [digest_report(vault, spec, today)
               for spec in REPORTS if wanted is None or spec["key"] in wanted]
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "vault_root": str(vault),
        "today": today.isoformat(),
        "stale_after_days": STALE_DAYS,
        "reports": reports,
        "totals": {
            "found": sum(1 for r in reports if r.get("found")),
            "stale": sum(1 for r in reports if r.get("stale")),
            "chars": sum(len(json.dumps(r, ensure_ascii=False)) for r in reports),
        },
    }


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="上游报告摘要器：抽各报告的 hook 与关键章节，缺块只登记不报错")
    parser.add_argument("--vault", type=str, default=None, help="金库根目录（默认取 ALPHAVAULT_ROOT）")
    parser.add_argument("--only", type=str, default=None, help="逗号分隔的报告 key")
    parser.add_argument("--today", type=str, default=None, help="模拟的今天（YYYY-MM-DD），默认取当前日期")
    parser.add_argument("--indent", type=int, default=None)
    args = parser.parse_args(argv)

    vault_raw = args.vault or os.getenv("ALPHAVAULT_ROOT")
    vault = Path(vault_raw).expanduser() if vault_raw else None
    if vault is None or not vault.is_dir():
        print(f"金库根目录未配置或不可读：{vault or '（未设置）'}（设 ALPHAVAULT_ROOT 或 --vault）", file=sys.stderr)
        return 2
    today = date.fromisoformat(args.today) if args.today else date.today()

    out = build(vault, today, args.only.split(",") if args.only else None)
    print(json.dumps(out, ensure_ascii=False, indent=args.indent))
    return 0


if __name__ == "__main__":
    sys.exit(main())
