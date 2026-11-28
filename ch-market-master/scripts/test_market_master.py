#!/usr/bin/env python3
"""Offline regression tests for the ch-market-master hands that carry logic.

Run: python3 scripts/test_market_master.py      (no pytest needed)
     python3 -m pytest ch-market-master/scripts/test_market_master.py -q

Covers: cron parsing and arrival states (chain_arrival), report digesting
(upstream_digest), previous-verdict lookup (prev_verdict), the frontmatter
contract (validate_verdict), compact panel output (site_panels), and the
evidence-pack wiring. Everything runs against temp dirs and in-memory data;
nothing touches PostgreSQL, the vault, or Orca.
"""

from __future__ import annotations

import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import chain_arrival as arrival  # noqa: E402
import evidence_pack as pack  # noqa: E402
import prev_verdict as prev  # noqa: E402
import site_panels  # noqa: E402
import upstream_digest as digest  # noqa: E402
import validate_verdict as verdict  # noqa: E402


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _automation(auto_id="A1", name="测试任务", rrule="0 7 * * *", enabled=True):
    return {"id": auto_id, "name": name, "rrule": rrule, "enabled": enabled,
            "timezone": "Asia/Shanghai", "last_run_at": None, "next_run_at": None,
            "search_text": name + "\n"}


def _orca(autos, runs=None):
    return {"available": True, "automations": autos, "runs_by_automation": runs or {}}


def _run(sched, status="completed", outcome="已更新"):
    return {"run_number": 1, "title": "t", "scheduled_for": sched, "started_at": sched,
            "finished_at": sched, "duration_sec": 480, "status": status, "raw_status": status,
            "outcome": outcome, "error": None, "output_head": ""}


FILE_DOMAIN = dict(key="t", label="测试产物", critical=True, match=["测试任务"], cron="0 7 * * *",
                   grace_min=10, probes=[{"kind": "file", "dir": "j",
                                          "pattern": r"^(\d{4}-\d{2}-\d{2})x\.md$"}])


# ---------------------------------------------------------------------------
# chain_arrival: cron
# ---------------------------------------------------------------------------
def test_cron_weekday_range_and_lists() -> None:
    sat_morning = arrival.parse_cron("0 6 * * 2-6")
    assert arrival.runs_on(sat_morning, date(2026, 11, 28))      # 周六
    assert not arrival.runs_on(sat_morning, date(2026, 11, 30))  # 周一
    ai_daily = arrival.parse_cron("30 18 * * 0,2,5")             # 周日 / 二 / 五
    assert arrival.runs_on(ai_daily, date(2026, 11, 27))         # 周五
    assert arrival.runs_on(ai_daily, date(2026, 11, 29))         # 周日
    assert not arrival.runs_on(ai_daily, date(2026, 11, 28))     # 周六
    assert arrival.runs_on(arrival.parse_cron("0 7 * * 7"), date(2026, 11, 29))  # 7 也是周日
    every_ten = arrival.parse_cron("*/10 * * * *")
    assert len(arrival.run_times(every_ten, date(2026, 11, 28))) == 144  # 每 10 分钟，全天 144 次
    assert arrival.run_times(arrival.parse_cron("10 0 * * *"), date(2026, 11, 28)) == [datetime(2026, 11, 28, 0, 10)]


def test_cron_scheduled_between_skips_weekend() -> None:
    weekdays_evening = arrival.parse_cron("0 19 * * 1-5")
    slots = arrival.scheduled_between(weekdays_evening, datetime(2026, 11, 27, 10, 0),
                                      datetime(2026, 11, 30, 19, 5))
    assert slots == [datetime(2026, 11, 27, 19, 0), datetime(2026, 11, 30, 19, 0)]
    try:
        arrival.parse_cron("0 25 * * *")
    except ValueError:
        pass
    else:
        raise AssertionError("out-of-range hour must raise")


def test_outcome_and_run_status_normalisation() -> None:
    assert arrival.parse_outcome("updated：来源 9，结论 2") == "已更新"
    assert arrival.parse_outcome("skipped（非交易日）") == "已跳过"
    assert arrival.parse_outcome("blocked：PG 连不上") == "受阻"
    assert arrival.parse_outcome("unchanged：判断未变") == "无变化"
    assert arrival.parse_outcome("NO_REPLY") == "未知"
    assert arrival.parse_outcome("页面 updated_at 字段已刷新") == "未知"  # 字段名不算四态
    failed = arrival.normalize_run({"status": "completed", "error": {"msg": "boom"},
                                    "startedAt": 0, "outputSnapshot": {"capturedAt": 60000}})
    assert failed["status"] == "failed" and failed["duration_sec"] == 60
    assert arrival.normalize_run({"status": "running"})["status"] == "running"


# ---------------------------------------------------------------------------
# chain_arrival: domain states
# ---------------------------------------------------------------------------
def _eval(vault: Path, now: datetime, orca: dict, domain: dict = FILE_DOMAIN):
    return arrival.evaluate_domain(domain, now, orca, vault, None, None)


def test_arrival_on_time_and_offset() -> None:
    with tempfile.TemporaryDirectory() as raw:
        vault = Path(raw)
        (vault / "j").mkdir()
        (vault / "j" / "2026-11-28x.md").write_text("x", encoding="utf-8")
        sched = datetime(2026, 11, 28, 7, 0)
        orca = _orca([_automation()], {"A1": [_run(sched)]})
        item = _eval(vault, datetime(2026, 11, 28, 8, 0), orca)
        assert item["state"] == "on_time" and item["artifact"]["as_of"] == "2026-11-28"
        assert item["schedule"]["source"] == "orca" and "output_head" not in item["run"]

        # 产物日期比运行日早一天（美股日报那种）：应到日期跟着偏移
        offset = dict(FILE_DOMAIN, date_offset=-1)
        (vault / "j" / "2026-11-27x.md").write_text("x", encoding="utf-8")
        shifted = _eval(vault, datetime(2026, 11, 28, 8, 0), orca, offset)
        assert shifted["state"] == "on_time" and shifted["expected_date"] == "2026-11-27"


def test_arrival_in_progress_overdue_no_change_failed_not_fired() -> None:
    with tempfile.TemporaryDirectory() as raw:
        vault = Path(raw)
        (vault / "j").mkdir()
        sched = datetime(2026, 11, 28, 7, 0)
        done = _orca([_automation()], {"A1": [_run(sched)]})

        assert _eval(vault, datetime(2026, 11, 28, 7, 5), done)["state"] == "in_progress"
        assert _eval(vault, datetime(2026, 11, 28, 8, 0), done)["state"] == "overdue"

        skipped = _orca([_automation()], {"A1": [_run(sched, outcome="已跳过")]})
        assert _eval(vault, datetime(2026, 11, 28, 8, 0), skipped)["state"] == "no_change"

        failed = _orca([_automation()], {"A1": [_run(sched, status="failed")]})
        item = _eval(vault, datetime(2026, 11, 28, 8, 0), failed)
        assert item["state"] == "task_failed" and "output_head" in item["run"]

        blocked = _orca([_automation()], {"A1": [_run(sched, outcome="受阻")]})
        assert _eval(vault, datetime(2026, 11, 28, 8, 0), blocked)["state"] == "task_failed"

        assert _eval(vault, datetime(2026, 11, 28, 8, 0), _orca([_automation()]))["state"] == "not_fired"


def test_arrival_unscheduled_disabled_and_on_demand() -> None:
    with tempfile.TemporaryDirectory() as raw:
        vault = Path(raw)
        now = datetime(2026, 11, 28, 8, 0)
        other = _orca([_automation(name="别的任务")])
        assert _eval(vault, now, other)["state"] == "unscheduled"
        off = _orca([_automation(enabled=False)], {"A1": [_run(datetime(2026, 11, 28, 7, 0))]})
        assert _eval(vault, now, off)["state"] == "disabled"
        on_demand = dict(key="od", label="按需", scheduled=False, probes=FILE_DOMAIN["probes"])
        (vault / "j").mkdir()
        (vault / "j" / "2026-11-20x.md").write_text("x", encoding="utf-8")
        item = _eval(vault, now, _orca([]), on_demand)
        assert item["state"] == "on_demand" and item["age_days"] == 8


def test_arrival_trust_run_without_probe_and_snapshot_fallback() -> None:
    with tempfile.TemporaryDirectory() as raw:
        vault = Path(raw)
        now = datetime(2026, 11, 28, 8, 0)
        sched = datetime(2026, 11, 28, 7, 0)
        trust = dict(key="tr", label="无稳定产物", match=["测试任务"], cron="0 7 * * *",
                     grace_min=10, trust_run=True)
        assert _eval(vault, now, _orca([_automation()], {"A1": [_run(sched)]}), trust)["state"] == "on_time"
        assert _eval(vault, now, _orca([_automation()]), trust)["state"] == "not_fired"

        # Orca 读不到：退回内置排期快照，只凭产物判断
        unavailable = {"available": False, "reason": "ORCA_DB_NOT_FOUND", "automations": [],
                       "runs_by_automation": {}}
        item = _eval(vault, now, unavailable)
        assert item["schedule"]["source"] == "builtin_snapshot" and item["state"] == "overdue"


# ---------------------------------------------------------------------------
# upstream_digest
# ---------------------------------------------------------------------------
DMS_FIXTURE = """---
title: 2026-11-27趋势复盘
type: 日周报
sources: 10
hook: 退潮·修复中第 5 日：放量普涨；档位 C→B；美债 4.91% 仍命中
---

# A 股盘后市场复盘报告

## 一句话盘面判断

**2.02 万亿放量普涨** 把市场推到全面回补。

---

# 1. 环境与仓位总闸门

## 1.1 宏观风险记分卡

| 规则 | 读数 | 阈值 | 命中 |
|---|---|---|---|
| 美债 10Y | 4.91% | ≥4.5% | 命中 |

计分 2（权重和）→ 机器风险分级：**中**。

## 1.2 大盘温度四卡

- **趋势状态**：退潮·修复中（第 5 日）

==档位裁决：宏观「中」不加分也不压档，按矩阵规则三落在 B 中性档。==

# 3. 产业趋势主线总览

无二星/三星主线。

==主线 vs 资金轮动结论：资金回补的首日扩散，不是主线进攻。==

# 5. 亏钱效应（爆量下跌）

爆量下跌池 3 只。
"""


def test_sections_clip_and_highlights() -> None:
    sections = digest.split_sections(DMS_FIXTURE.split("---", 2)[2])
    cards = digest.find_section(sections, r"大盘温度四卡")
    assert "档位裁决" in cards and "爆量下跌池" not in cards      # 不越界到下一章
    assert "计分 2" not in cards                                  # 也不带上一个小节
    text, truncated, full = digest.clip("一二三四五\n六七八九十", 6)
    assert truncated and full == 11 and text.startswith("一二三四五")
    assert [h.strip() for h in digest._HIGHLIGHT.findall(cards)] == [
        "档位裁决：宏观「中」不加分也不压档，按矩阵规则三落在 B 中性档。"]


def test_digest_dms_parses_verdict_and_flags_missing() -> None:
    with tempfile.TemporaryDirectory() as raw:
        vault = Path(raw)
        folder = vault / "journal" / "趋势复盘"
        folder.mkdir(parents=True)
        (folder / "2026-11-27趋势复盘.md").write_text(DMS_FIXTURE, encoding="utf-8")
        spec = next(s for s in digest.REPORTS if s["key"] == "dms")
        report = digest.digest_report(vault, spec, date(2026, 11, 28))
        assert report["found"] and report["age_days"] == 1 and not report["stale"]
        parsed = report["parsed"]
        assert parsed["tier"] == "B" and parsed["tier_prev"] == "C" and parsed["tier_delta"] == "C→B"
        assert parsed["macro_risk"] == "中" and parsed["macro_score"] == 2
        assert parsed["trend_state"] == "退潮·修复中" and parsed["trend_state_days"] == 5
        assert report["blocks"]["大盘温度四卡"]["highlights"]
        assert report["missing"] == []
        assert "爆量下跌" in report["blocks"]["亏钱效应"]["text"]

        (folder / "2026-11-27趋势复盘.md").write_text("# 只有标题\n\n正文\n", encoding="utf-8")
        broken = digest.digest_report(vault, spec, date(2026, 11, 28))
        assert broken["found"] and len(broken["missing"]) == len(spec["blocks"]) and "parsed" in broken
        assert digest.digest_report(vault, spec, date(2026, 12, 31))["stale"] is True


# ---------------------------------------------------------------------------
# prev_verdict
# ---------------------------------------------------------------------------
PREV_FM = """---
title: 2026-11-27市场主控研判
contract: master-verdict/1
mode: morning
base_view: 退潮修复中
verdict: {tier: B, tier_prev: C, tier_driver: 市场, macro_risk: 中, trend_state: 退潮·修复中, confidence: 中}
triggers:
  - {id: T1, line: 撤退线, if: 成交额跌回 20 日均之下且上涨占比低于 50%, then: 修复证伪，档位回到 C}
settled: []
---

# 研判

## 触发器

| 编号 | 线型 | 如果 | 就 | 期限 |
|---|---|---|---|---|
| T9 | 观察线 | 光通信连续 2 日连放中位不低于 2 | 晋级观察 | |
"""


def test_prev_verdict_picks_earlier_report_and_falls_back_to_body() -> None:
    with tempfile.TemporaryDirectory() as raw:
        folder = Path(raw)
        assert prev.load_prev(folder, date(2026, 11, 28))["reason"] == "NO_PREV_REPORT"

        (folder / "2026-11-27市场主控研判.md").write_text(PREV_FM, encoding="utf-8")
        (folder / "2026-11-28市场主控研判.md").write_text(PREV_FM.replace("11-27", "11-28"), encoding="utf-8")
        (folder / "2026-11-28产业链日报.md").write_text("x", encoding="utf-8")   # 不是研判，不该被认领
        result = prev.load_prev(folder, date(2026, 11, 28))
        assert result["available"] and result["prev"]["date"] == "2026-11-27"
        assert result["prev"]["verdict"]["tier"] == "B" and result["prev"]["contract_ok"]
        assert result["prev"]["triggers_source"] == "frontmatter"
        assert [t["id"] for t in result["prev"]["triggers"]] == ["T1"]
        assert result["prev"]["same_day_reports"] == ["2026-11-28"]

        body_only = PREV_FM.replace("triggers:\n  - {id: T1, line: 撤退线, if: 成交额跌回 20 日均之下且上涨占比低于 50%, then: 修复证伪，档位回到 C}",
                                    "triggers: []")
        (folder / "2026-11-27市场主控研判.md").write_text(body_only, encoding="utf-8")
        fallback = prev.load_prev(folder, date(2026, 11, 28))
        assert fallback["prev"]["triggers_source"] == "body_table"
        assert fallback["prev"]["triggers"][0]["id"] == "T9"


# ---------------------------------------------------------------------------
# validate_verdict
# ---------------------------------------------------------------------------
GOOD_REPORT = """---
title: 2026-11-28市场主控研判
type: 产业跟踪
created: 2026-11-28
updated: 2026-11-28
sources: 12
hook: 基准视图
mode: morning
contract: master-verdict/1
window: {from: 2026-11-27T07:10, to: 2026-11-28T07:20}
base_view: 退潮修复中
verdict:
  tier: B
  tier_prev: C
  tier_driver: 趋势叠放出清信号
  macro_risk: 中
  trend_state: 退潮·修复中
  confidence: 中
main_lines:
  - {name: 光通信, state: 低位启动, stars: 1, stance: 观察}
triggers:
  - {id: T1, line: 撤退线, if: 下一交易日成交额跌回 20 日均之下且上涨占比低于 50%, then: 修复证伪，档位回到 C}
settled: []
---

# 市场主控研判｜2026-11-28

## 摘要

环境适配 B 档。

## 上期结算

本期为首期。

## 宏观信号

布伦特 95.44。

## 市场信号

趋势退潮·修复中第 5 日。

## 综合研判

当前环境适配 B 中性档。

## 触发器

| 编号 | 线型 | 如果 | 就 | 期限 |
|---|---|---|---|---|
| T1 | 撤退线 | 成交额跌回 20 日均之下且上涨占比低于 50% | 修复证伪，档位回到 C | 下一交易日 |
"""


def test_validate_accepts_a_contract_clean_report() -> None:
    result = verdict.validate(GOOD_REPORT, filename="2026-11-28市场主控研判.md")
    assert result["ok"], result["errors"]
    assert result["errors"] == [] and result["stats"]["tier"] == "C→B"


def test_validate_rejects_forbidden_words_ids_and_hr() -> None:
    for bad, label in [
        ("建议买入北方华创", "交易指令"),
        ("目标价 30 元", "目标价"),
        ("这种情况下只能清仓", "绝对仓位词"),
        ("（C-SNDK-03🟢）", "结论编号"),
        ("触发了 TR_ENV_CHANGE", "规则/字段代号"),
    ]:
        text = GOOD_REPORT.replace("布伦特 95.44。", "布伦特 95.44。" + bad)
        result = verdict.validate(text)
        assert not result["ok"] and any(label in e for e in result["errors"]), (bad, result["errors"])

    hr = GOOD_REPORT.replace("## 市场信号", "---\n\n## 市场信号")
    assert any("分隔行" in e for e in verdict.validate(hr)["errors"])

    missing = GOOD_REPORT.replace("## 触发器", "## 后续安排")
    errors = verdict.validate(missing)["errors"]
    assert any("触发器" in e for e in errors)


def test_validate_flags_contract_gaps_and_soft_warnings() -> None:
    text = GOOD_REPORT.replace("contract: master-verdict/1", "contract: x")
    text = text.replace("tier: B", "tier: X", 1)
    text = text.replace("stance: 观察", "stance: 满配候选")            # 低位启动应是观察
    text = text.replace("if: 下一交易日成交额跌回 20 日均之下且上涨占比低于 50%",
                        "if: 放量滞涨值得警惕")                         # 核不了的条件
    text = text.replace("created: 2026-11-28", "created: 2026-11-27")  # 与文件名不一致
    result = verdict.validate(text, filename="2026-11-28市场主控研判.md")
    assert not result["ok"]
    joined = " ".join(result["errors"])
    assert "contract" in joined and "verdict.tier" in joined and "created" in joined
    warned = " ".join(result["warnings"])
    assert "可观测" in warned and "主控默认按「观察」" in warned   # 低位启动 dms 未定义 → 默认观察

    no_triggers = GOOD_REPORT.split("triggers:")[0] + "triggers: []\n---\n\n## 摘要\n\nx\n"
    assert any("至少" in e for e in verdict.validate(no_triggers)["errors"])
    assert verdict.validate("# 没有 frontmatter\n")["ok"] is False
    bad_yaml = verdict.validate("---\ntitle: [unclosed\n---\n正文\n")
    assert not bad_yaml["ok"] and any("YAML" in e for e in bad_yaml["errors"])


def test_validate_stance_vocabulary_follows_dms_matrix() -> None:
    assert verdict.STATE_STANCE["主线确认"] == "满配候选"
    assert verdict.STATE_STANCE["退潮"] == "退出该线敞口"
    assert "低位启动" not in verdict.STATE_STANCE      # dms 未定义 → 不强校验


# ---------------------------------------------------------------------------
# site_panels compact + evidence_pack wiring
# ---------------------------------------------------------------------------
def _signal(rule_id, severity, title):
    return {"domain": "gpu", "rule_id": rule_id, "severity": severity, "title": title,
            "evidence": "e", "as_of": "2026-11-27"}


def test_compact_output_groups_signals_and_trims_lists() -> None:
    signals = [_signal("GPU_PRICE_7D", "medium", "A100 -27%"), _signal("GPU_PRICE_7D", "medium", "H100 -18%"),
               _signal("GPU_PRICE_7D", "medium", "L40 -9%"), _signal("GPU_ALERT_X", "high", "供给收缩")]
    raw = {"signal_counts": {"high": 1, "medium": 3}, "all_signals": signals,
           "parts": {"gpu": {"available": True, "readings": {"list": list(range(12))}, "signals": signals},
                     "macro": {"available": True, "readings": {}, "signals": []}}}
    compact = site_panels.compact_output(raw)
    assert compact["compacted"] is True and "all_signals" not in compact
    assert raw["parts"]["gpu"]["signals"] == signals                # 原对象不被改写
    grouped = compact["parts"]["gpu"]["signals"]
    price = next(g for g in grouped if g["rule_id"] == "GPU_PRICE_7D")
    assert price["n"] == 3 and len(price["sample"]) == 2
    trimmed = compact["parts"]["gpu"]["readings"]["list"]
    assert trimmed[-1] == {"_truncated": True, "total": 12} and len(trimmed) == 7


def test_evidence_pack_command_matrix_and_summaries() -> None:
    assert pack.part_command("panels", "morning", 2, None, None)[1:] == ["--days", "2", "--compact"]
    assert pack.part_command("vault", "weekly", 2, None, None)[1:] == ["--week"]
    assert pack.part_command("macro", "weekly", 2, None, None)[1:] == ["--days", "8"]   # 至少回看 8 天
    assert pack.part_command("macro", "morning", 2, None, None)[1:] == ["--days", "8"]
    assert pack.part_command("arrival", "morning", 2, None, "2026-11-30T07:10", "/o.db")[1:] == [
        "--now", "2026-11-30T07:10", "--orca-db", "/o.db"]
    assert pack.part_command("digest", "morning", 2, "/v", None)[-2:] == ["--vault", "/v"]
    assert "--only" in pack.part_command("digest", "morning", 2, None, None)
    assert list(pack.MODE_PARTS["adhoc"]) == ["arrival", "digest", "market"]
    assert pack.part_command("market", "adhoc", 2, "/v", None) == ["market_state.py"]   # 不碰金库，不传 --vault

    arrival_summary = pack.summarize("arrival", {"summary": {
        "critical_ready": False, "counts": {"overdue": 1},
        "gaps": [{"key": "geo", "state": "overdue"}],
        "pending_today": [{"key": "dms", "at": "19:00"}]}, "orca": {"available": True}})
    assert arrival_summary["gaps"] == ["geo:overdue"] and arrival_summary["pending_today"] == ["dms@19:00"]
    prev_summary = pack.summarize("prev", {"available": False, "reason": "NO_PREV_REPORT"})
    assert prev_summary["available"] is False and prev_summary["reason"] == "NO_PREV_REPORT"
    assert pack.summarize("nothing", {"x": 1}) == {}


def test_resolve_vault_prefers_argument_then_env_then_local_config() -> None:
    import os

    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        (root / "vault").mkdir()
        config = {"ALPHAVAULT_ROOT": str(root / "vault"), "ORCA_PROFILE_DB": str(root / "missing.db")}
        saved = {k: os.environ.get(k) for k in ("ALPHAVAULT_ROOT", "ORCA_PROFILE_DB")}
        try:
            for k in saved:
                os.environ.pop(k, None)
            assert pack.resolve_vault(None, config) == str(root / "vault")      # 本机配置兜底
            assert pack.resolve_vault(str(root), config) == str(root)           # 命令行最优先
            assert pack.resolve_vault(str(root / "nope"), config) is None       # 指了但不存在的目录不静默回退
            os.environ["ALPHAVAULT_ROOT"] = str(root)
            assert pack.resolve_vault(None, config) == str(root)                # 环境变量压过本机配置
            assert pack.resolve_orca(config) is None                            # Orca 库不存在就交给脚本用默认位置
        finally:
            for k, v in saved.items():
                os.environ[k] = v if v is not None else ""
                if v is None:
                    os.environ.pop(k, None)


def run() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"  ok  {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(run())
