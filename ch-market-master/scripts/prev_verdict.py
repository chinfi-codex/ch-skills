#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
上期裁决读取器（ch-market-master 的"上一期我是怎么判的、留了哪些触发器"那只手）。

职责：找到最近一期《市场主控研判》，把它 frontmatter 里的裁决块原样取出来——
档位、宏观风险、主线清单、触发器、上期结算。**不做结算**：哪条触发器兑现了、
哪条证伪了，由模型拿本期读数逐条判，判完写进新一期的 settled。

没有上期（首期运行、或上期没按契约写）不是错误：返回 available=false 与原因，
报告里写一句"本期为首期，无上期结算"即可。

用法：
  python3 scripts/prev_verdict.py
  python3 scripts/prev_verdict.py --date 2026-11-30        # 站在这一天往前找
  python3 scripts/prev_verdict.py --reports-dir /path/to/journal/产业跟踪

环境变量：ALPHAVAULT_ROOT（金库根目录，必需；也可用 --vault 传）。不连数据库。

退出码：0 正常（含"没有上期"）；2 参数错误。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPORTS_DIR = Path("journal") / "产业跟踪"
FILE_PATTERN = re.compile(r"^(\d{4}-\d{2}-\d{2})市场主控研判\.md$")
CONTRACT = "master-verdict/1"
VERDICT_KEYS = ("tier", "tier_prev", "tier_driver", "macro_risk", "trend_state",
                "confidence", "extra_risks")
TRIGGER_KEYS = ("id", "line", "if", "then", "due")


def split_frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    """只认文件头的 YAML frontmatter；解析不了就当没有。"""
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


def list_reports(reports_dir: Path) -> List[Tuple[date, Path]]:
    if not reports_dir.is_dir():
        return []
    found: List[Tuple[date, Path]] = []
    for path in reports_dir.iterdir():
        match = FILE_PATTERN.match(path.name)
        if match:
            found.append((date.fromisoformat(match.group(1)), path))
    return sorted(found, reverse=True)


def triggers_from_body(body: str) -> List[Dict[str, Any]]:
    """frontmatter 没写触发器时的退路：从正文「触发器」小节的表格里读。"""
    section = re.search(r"\n#+\s*[^\n]*触发器[^\n]*\n(.*?)(?=\n#+\s|\Z)", body, re.S)
    if not section:
        return []
    rows: List[Dict[str, Any]] = []
    for line in section.group(1).splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or not re.match(r"^T\d+$", cells[0]) or set(line) <= set("|-: "):
            continue
        rows.append({"id": cells[0], "line": cells[1], "if": cells[2], "then": cells[3],
                     "due": cells[4] if len(cells) > 4 else None, "source": "body_table"})
    return rows


def pick_vault_block(data: Dict[str, Any]) -> Dict[str, Any]:
    verdict = data.get("verdict") if isinstance(data.get("verdict"), dict) else {}
    triggers = data.get("triggers") if isinstance(data.get("triggers"), list) else []
    settled = data.get("settled") if isinstance(data.get("settled"), list) else []
    main_lines = data.get("main_lines") if isinstance(data.get("main_lines"), list) else []
    return {
        "contract": data.get("contract"),
        "mode": data.get("mode"),
        "base_view": data.get("base_view"),
        "hook": data.get("hook"),
        "window": data.get("window"),
        "verdict": {k: verdict.get(k) for k in VERDICT_KEYS},
        "main_lines": main_lines,
        "triggers": triggers,
        "settled": settled,
        "arrival_decisions": data.get("arrival_decisions") if isinstance(data.get("arrival_decisions"), list) else [],
    }


def load_prev(reports_dir: Path, today: date) -> Dict[str, Any]:
    reports = list_reports(reports_dir)
    if not reports:
        return {"available": False, "reason": "NO_PREV_REPORT",
                "reports_dir": str(reports_dir),
                "note": "首期运行：报告里写「本期为首期，无上期结算」，触发器从本期开始积累"}
    earlier = [item for item in reports if item[0] < today]
    if not earlier:
        return {"available": False, "reason": "NO_EARLIER_REPORT",
                "note": f"只有本期（{reports[0][0]}），没有更早的研判可供结算"}
    report_date, path = earlier[0]
    try:
        data, body = split_frontmatter(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        return {"available": False, "reason": f"READ_ERROR {exc}", "path": str(path)}
    if data.get("_error"):
        return {"available": False, "reason": f"FRONTMATTER_PARSE_ERROR {data['_error']}",
                "path": str(path)}
    block = pick_vault_block(data)
    block.update({
        "date": report_date.isoformat(),
        "age_days": (today - report_date).days,
        "path": str(path),
        "contract_ok": data.get("contract") == CONTRACT,
    })
    if not block["triggers"]:
        block["triggers"] = triggers_from_body(body)
        block["triggers_source"] = "body_table" if block["triggers"] else None
    else:
        block["triggers_source"] = "frontmatter"
    if block["triggers"]:
        missing = [t.get("id") for t in block["triggers"]
                   if not isinstance(t, dict) or not all(t.get(k) for k in ("id", "if", "then"))]
        block["triggers_incomplete"] = missing
    newer = [d.isoformat() for d, _ in reports if d >= today]
    if newer:
        block["same_day_reports"] = newer
    return {"available": True, "prev": block}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="上期裁决读取器：取最近一期主控研判的裁决块与触发器")
    parser.add_argument("--date", type=str, default=None, help="站在哪一天往前找（YYYY-MM-DD），默认今天")
    parser.add_argument("--vault", type=str, default=None, help="金库根目录（默认取 ALPHAVAULT_ROOT）")
    parser.add_argument("--reports-dir", type=str, default=None,
                        help="研判所在目录（默认 <金库>/journal/产业跟踪）")
    parser.add_argument("--indent", type=int, default=None)
    args = parser.parse_args(argv)

    today = date.fromisoformat(args.date) if args.date else date.today()
    if args.reports_dir:
        reports_dir = Path(args.reports_dir).expanduser()
    else:
        vault_raw = args.vault or os.getenv("ALPHAVAULT_ROOT")
        if not vault_raw:
            print("金库根目录未配置：用 --vault、--reports-dir 或 export ALPHAVAULT_ROOT", file=sys.stderr)
            return 2
        reports_dir = Path(vault_raw).expanduser() / REPORTS_DIR

    out = {"generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
           "today": today.isoformat(), "contract": CONTRACT}
    out.update(load_prev(reports_dir, today))
    print(json.dumps(out, ensure_ascii=False, indent=args.indent, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
