#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一次取齐（ch-market-master 的取证入口）。

职责：按模式把各只手按固定顺序跑一遍，把产物合并成一份 JSON 落到 reports/<日期>/ 下，
并在 stdout 打一份"哪部分多大、跑没跑成、有没有缺口"的摘要。**不做任何判断**：
读哪些部分、要不要补取或派发，由模型依据 references/arrival-and-dispatch.md 决定。

晨报模式默认取七个部分（顺序即建议的阅读顺序）：
  arrival   chain_arrival.py     现在几点、各数据域到了没、Orca 任务跑成没
  digest    upstream_digest.py   各上游报告的 hook 与关键块
  market    market_state.py      dms 机判读数（趋势卡、极值、集中度、主线台账、涨停池）
  panels    site_panels.py       九个数据域的读数与规则信号（compact）
  macro     macro_snapshot.py    宏观核心指标区间变动与数据健康
  vault     vault_delta.py       金库摄取增量、结论、催化事件、地缘台账
  prev      prev_verdict.py      上一期的裁决块与触发器

周报模式把窗口拉到本周、digest 取全、vault 取 --week；问答模式只取 arrival / digest / market。

子命令 view 用来按部分查看证据包，免得一次把整包读进上下文。

用法：
  python3 scripts/evidence_pack.py                          # 晨报
  python3 scripts/evidence_pack.py --mode weekly
  python3 scripts/evidence_pack.py --mode adhoc --only arrival,digest
  python3 scripts/evidence_pack.py view --file reports/20261128/evidence.json --part arrival
  python3 scripts/evidence_pack.py view --file reports/20261128/evidence.json --summary

环境变量：ALPHAVAULT_ROOT / ORCA_PROFILE_DB / ALPHA_PG_URL；后端固定 postgresql。
金库根目录与 Orca 库位置属于本机私有路径，不写死在代码里：用环境变量，或写进
config/local.env（KEY=VALUE，每行一条；该文件不入库）。取证入口解析后显式传给各只手。
退出码：0 正常（允许部分降级，缺口见摘要）；2 用法错误；3 数据库不可达或后端不对。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

_SCRIPT_DIR = Path(__file__).resolve().parent
_SKILL_DIR = _SCRIPT_DIR.parent

CONTRACT = "master-evidence/1"
PART_ORDER = ("arrival", "digest", "market", "panels", "macro", "vault", "prev")
MODE_PARTS: Dict[str, Iterable[str]] = {
    "morning": PART_ORDER,
    "weekly": PART_ORDER,
    "adhoc": ("arrival", "digest", "market"),
}
DIGEST_KEYS: Dict[str, Optional[str]] = {
    "morning": "dms,usmarket,geo,ai_daily,pool",
    "weekly": None,     # 周报取全，含产业链日报与周复盘
    "adhoc": "dms,usmarket,geo",
}
VAULT_PARTS = ("arrival", "digest", "panels", "vault", "prev")
TIMEOUT_SEC = 300
# 本机私有路径（金库根目录、Orca 库位置）不写死在代码里：仓库要入库，这些跟着人走。
# 三处来源，优先级从高到低：命令行参数 > 环境变量 > config/local.env（不入库的 KEY=VALUE 文件）。
LOCAL_CONFIG = _SKILL_DIR / "config" / "local.env"


def local_config() -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        for line in LOCAL_CONFIG.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                out[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def _existing_dir(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    path = Path(raw).expanduser()
    return str(path) if path.is_dir() else None


def resolve_vault(explicit: Optional[str], config: Optional[Dict[str, str]] = None) -> Optional[str]:
    raw = explicit or os.getenv("ALPHAVAULT_ROOT") or (config or local_config()).get("ALPHAVAULT_ROOT")
    return _existing_dir(raw)


def resolve_orca(config: Optional[Dict[str, str]] = None) -> Optional[str]:
    return _existing_dir(os.getenv("ORCA_PROFILE_DB") or (config or local_config()).get("ORCA_PROFILE_DB"))


def default_out_dir(now: datetime) -> Path:
    return _SKILL_DIR / "reports" / now.strftime("%Y%m%d")


def part_command(part: str, mode: str, days: int, vault: Optional[str], now: Optional[str],
                 orca_db: Optional[str] = None) -> List[str]:
    cmd: List[str]
    if part == "arrival":
        cmd = ["chain_arrival.py"] + (["--now", now] if now else []) + (
            ["--orca-db", orca_db] if orca_db else [])
    elif part == "digest":
        cmd = ["upstream_digest.py"]
        if DIGEST_KEYS[mode]:
            cmd += ["--only", DIGEST_KEYS[mode]]
    elif part == "market":
        cmd = ["market_state.py"]
    elif part == "panels":
        cmd = ["site_panels.py", "--days", str(days), "--compact"]
    elif part == "macro":
        # 至少回看 8 天：窗口只有 2 天时快照只有一行，算不出"和上期比变了多少"
        cmd = ["macro_snapshot.py", "--days", str(max(days, 8))]
    elif part == "vault":
        cmd = ["vault_delta.py"] + (["--week"] if mode == "weekly" else ["--days", str(days)])
    elif part == "prev":
        cmd = ["prev_verdict.py"]
    else:
        raise ValueError(f"未知部分：{part}")
    if vault and part in VAULT_PARTS:
        cmd += ["--vault", vault]
    return cmd


def run_part(part: str, cmd: List[str]) -> Dict[str, Any]:
    """跑一只手，返回 {ok, data, exit_code, seconds, bytes, stderr_tail}。失败只降级。"""
    started = time.time()
    try:
        proc = subprocess.run([sys.executable, str(_SCRIPT_DIR / cmd[0]), *cmd[1:]],
                              capture_output=True, text=True, timeout=TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        return {"ok": False, "exit_code": -1, "seconds": round(time.time() - started, 1), "bytes": 0,
                "data": {"available": False, "reason": f"TIMEOUT after {TIMEOUT_SEC}s"},
                "stderr_tail": ""}
    seconds = round(time.time() - started, 1)
    if proc.returncode != 0:
        return {"ok": False, "exit_code": proc.returncode, "seconds": seconds, "bytes": 0,
                "data": {"available": False, "reason": f"EXIT {proc.returncode}"},
                "stderr_tail": proc.stderr[-400:]}
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return {"ok": False, "exit_code": 0, "seconds": seconds, "bytes": len(proc.stdout.encode()),
                "data": {"available": False, "reason": "OUTPUT_NOT_JSON"},
                "stderr_tail": proc.stderr[-400:]}
    raw = json.dumps(data, ensure_ascii=False, default=str)
    return {"ok": True, "exit_code": 0, "seconds": seconds, "bytes": len(raw.encode()),
            "data": data, "stderr_tail": ""}


def summarize(name: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """每个部分只留"模型决定读不读它"所需的最少信息。"""
    if not isinstance(data, dict):
        return {}
    if name == "arrival":
        s = data.get("summary") or {}
        return {"critical_ready": s.get("critical_ready"), "counts": s.get("counts"),
                "gaps": [f"{g['key']}:{g['state']}" for g in s.get("gaps", [])],
                "no_change": s.get("no_change"),
                "pending_today": [f"{p['key']}@{p['at']}" for p in s.get("pending_today", [])],
                "orca": (data.get("orca") or {}).get("available")}
    if name == "digest":
        return {"found": (data.get("totals") or {}).get("found"),
                "reports": [f"{r['key']}:{r.get('date', '-')}" for r in data.get("reports", [])]}
    if name == "market":
        card = data.get("trend_state") or {}
        pg = data.get("pg") or {}
        return {"asof": data.get("asof"),
                "trend": f"{card.get('state')}·{card.get('phase')}第{card.get('state_days')}日"
                if card.get("available") else None,
                "themes": (pg.get("themes_today") or {}).get("count"),
                "unavailable": [k for k, v in pg.items() if isinstance(v, dict) and not v.get("available")]}
    if name == "panels":
        return {"signal_counts": data.get("signal_counts"),
                "unavailable": [k for k, v in (data.get("parts") or {}).items()
                                if isinstance(v, dict) and not v.get("available")],
                "db": data.get("db")}
    if name == "macro":
        m = data.get("macro") or {}
        return {"available": m.get("available"), "latest": m.get("latest_date"),
                "sources": m.get("latest_sources")}
    if name == "vault":
        return {k: {"available": v.get("available"), "count": v.get("count")}
                for k, v in data.items() if isinstance(v, dict)}
    if name == "prev":
        prev = data.get("prev") or {}
        verdict = prev.get("verdict") or {}
        return {"available": data.get("available"), "reason": data.get("reason"),
                "date": prev.get("date"), "tier": verdict.get("tier"),
                "triggers": len(prev.get("triggers") or [])}
    return {}


def collect(mode: str, days: int, only: Optional[Iterable[str]], skip: Optional[Iterable[str]],
            vault: Optional[str], now_arg: Optional[str], out_dir: Path, full: bool,
            orca_db: Optional[str] = None) -> Dict[str, Any]:
    wanted = [p for p in MODE_PARTS[mode] if p in (only or MODE_PARTS[mode]) and p not in (skip or [])]
    now = datetime.now()
    parts: Dict[str, Any] = {}
    status: Dict[str, Any] = {}
    worst = 0
    for part in wanted:
        cmd = part_command(part, mode, days, vault, now_arg, orca_db)
        if part == "panels" and full:
            cmd = [c for c in cmd if c != "--compact"]
        result = run_part(part, cmd)
        parts[part] = result["data"]
        status[part] = {"ok": result["ok"], "bytes": result["bytes"], "seconds": result["seconds"]}
        if not result["ok"]:
            status[part].update({"exit_code": result["exit_code"],
                                 "reason": (result["data"] or {}).get("reason"),
                                 "stderr_tail": result["stderr_tail"]})
            worst = max(worst, result["exit_code"] if result["exit_code"] != -1 else 0)
        status[part]["summary"] = summarize(part, result["data"])

    pack = {
        "contract": CONTRACT,
        "mode": mode,
        "generated_at": now.astimezone().isoformat(timespec="seconds"),
        "window": {"days": days, "scope": "week" if mode == "weekly" else "days"},
        "vault_root": vault,
        "parts": parts,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "evidence.json"
    out_file.write_text(json.dumps(pack, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    total = sum(s["bytes"] for s in status.values())
    arrival = (parts.get("arrival") or {}).get("summary") or {}
    print(json.dumps({
        "file": str(out_file),
        "mode": mode,
        "total_bytes": total,
        "total_seconds": round(sum(s["seconds"] for s in status.values()), 1),
        "critical_ready": arrival.get("critical_ready"),
        "gaps": status.get("arrival", {}).get("summary", {}).get("gaps", []),
        "pending_today": status.get("arrival", {}).get("summary", {}).get("pending_today", []),
        "parts": status,
        "next": "先读摘要；再用 view --part 逐部分取读。缺口处置见 references/arrival-and-dispatch.md",
    }, ensure_ascii=False, indent=1))
    return {"worst": worst}


def view(file: Path, parts: Optional[Iterable[str]], summary_only: bool, indent: Optional[int]) -> int:
    try:
        pack = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"证据包读不了：{exc}", file=sys.stderr)
        return 2
    if summary_only:
        print(json.dumps({k: summarize(k, v) for k, v in (pack.get("parts") or {}).items()},
                         ensure_ascii=False, indent=indent))
        return 0
    wanted = [p.strip() for p in parts] if parts else list(pack.get("parts", {}))
    missing = [p for p in wanted if p not in pack.get("parts", {})]
    if missing:
        print(f"证据包里没有这些部分：{missing}；现有 {list(pack.get('parts', {}))}", file=sys.stderr)
        return 2
    picked = {p: pack["parts"][p] for p in wanted}
    print(json.dumps(picked if len(picked) != 1 else picked[wanted[0]],
                     ensure_ascii=False, indent=indent, default=str))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="一次取齐：按模式跑齐各只手，产出一份证据包")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="取证（默认子命令）")
    run.add_argument("--mode", choices=sorted(MODE_PARTS), default="morning")
    run.add_argument("--days", type=int, default=2, help="回看自然日数（默认 2，覆盖 26 小时）")
    run.add_argument("--only", type=str, default=None, help="只取这些部分，逗号分隔")
    run.add_argument("--skip", type=str, default=None, help="跳过这些部分，逗号分隔")
    run.add_argument("--out-dir", type=str, default=None, help="证据包落盘目录（默认 <skill>/reports/<日期>）")
    run.add_argument("--full", action="store_true", help="panels 不做 compact，取全量信号")
    run.add_argument("--vault", type=str, default=None, help="金库根目录（默认取 ALPHAVAULT_ROOT）")
    run.add_argument("--now", type=str, default=None, help="模拟调用时刻（只影响 arrival，排障用）")

    see = sub.add_parser("view", help="按部分查看证据包")
    see.add_argument("--file", type=str, required=True)
    see.add_argument("--part", type=str, default=None, help="逗号分隔；不给则整包输出")
    see.add_argument("--summary", action="store_true", help="只看各部分摘要")
    see.add_argument("--indent", type=int, default=None)

    # 不带子命令时默认就是取证：evidence_pack.py --days 2 等价于 evidence_pack.py run --days 2
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw or raw[0] not in ("run", "view"):
        raw = ["run", *raw]
    args = parser.parse_args(raw)
    if args.command == "run":
        only = args.only.split(",") if args.only else None
        skip = args.skip.split(",") if args.skip else None
        vault = resolve_vault(args.vault)
        if vault is None:
            print("金库根目录未配置或不可读：用 --vault、或 export ALPHAVAULT_ROOT、"
                  "或写进 config/local.env（本机私有路径不入库）", file=sys.stderr)
            return 2
        out_dir = Path(args.out_dir).expanduser() if args.out_dir else default_out_dir(datetime.now())
        if args.days < 1:
            print("--days 必须 >= 1", file=sys.stderr)
            return 2
        result = collect(args.mode, args.days, only, skip, vault, args.now, out_dir, args.full,
                         resolve_orca())
        return 3 if result["worst"] >= 3 else 0
    if args.command == "view":
        return view(Path(args.file).expanduser(), args.part.split(",") if args.part else None,
                    args.summary, args.indent)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
