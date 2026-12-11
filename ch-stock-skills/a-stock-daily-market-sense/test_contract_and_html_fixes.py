"""Regression coverage for the DMS evidence contract and browser output."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))
import dms_output_contract as contract
import render_report_html as report
from html_report.attestation import RenderManifest, manifest_script
from html_report.decorations import HeroDecoration, PillDecoration
from html_report.markdown_engine import render_markdown
from html_report.safe_json import safe_json_for_script
from html_report.text_validator import markdown_fragments


def test_json_strict_for_payload_and_manifest():
    item = {"values": [(float("nan"), float("inf"), -float("inf"), 1.2)], "label": "</script>"}
    expected = {"values": [[None, None, None, 1.2]], "label": "</script>"}
    payload = safe_json_for_script(item)
    assert "<" not in payload and json.loads(payload) == expected
    manifest = RenderManifest("test", "123", content_contract=item)
    assert json.loads(manifest_script(manifest).split(">", 1)[1].rsplit("<", 1)[0])["content_contract"] == expected


def test_inline_markup_and_fenced_literals():
    rendered = render_markdown("==样本 n=13，PE=30==\n# 第二章\n==未闭合\n# 第三章")
    assert "<mark>样本 n=13，PE=30</mark>" in rendered
    assert "<h2>第三章</h2>" in rendered
    assert 'href="javascript:' not in render_markdown("[查看](javascript:void)")
    for target in ("https://a.b", "http://a.b", "mailto:a@b", "#tag", "/path"):
        assert f'href="{target}"' in render_markdown(f"[查看]({target})")
    assert list(markdown_fragments("```\n**literal**\n```")) == ["**literal**"]


def test_instruction_guards():
    def flagged(text):
        return any(p.search(text) for p in contract._FORBIDDEN_ADVICE_PATTERNS.values())
    for text in ("请注意融资净买入数据滞后", "请勿买入", "并非建议读者买入", "不宜卖出", "不构成交易建议买入"):
        assert not flagged(text), text
    for text in ("- **买入**：样例", "1. 目标价 20 元", "应该卖出"):
        assert flagged(text), text
    for text in ("未发生风格切换", "风格反转尚未确认"):
        assert not contract._STYLE_REVERSAL_RE.search(text)
    assert contract._STYLE_REVERSAL_RE.search("风格反转")
    assert not any(p.search("个股交叉见顶确认") for p in contract._FORBIDDEN_FORECAST_PATTERNS.values())


def test_forward_horizons_scope_and_direction():
    line = "情绪脉冲已触发，历史 13 次，+2/+3 日；顶部风险：未来 5 日跌破 -5%"
    section = contract.MarkdownSection(2, "", "", line)
    evidence = {"forward_odds": {"available": True, "pulse": {"available": True, "gate": True},
                "signals": [{"key": "pulse_gate", "publishable": True, "horizons": [
                    {"horizon_days": d, "n": 13} for d in (2, 3)],
                    "gate_detail": {"publishable_horizons": [2, 3]}}]}}
    problems = []
    audit = contract._validate_forward_axis({"sentiment_trend": section, "temp_macro": section}, evidence, problems)
    assert not problems and audit["mentioned_horizons"] == [2, 3]
    evidence["forward_odds"]["pulse"]["gate"] = False
    section = contract.MarkdownSection(2, "", "", "未达情绪脉冲触发")
    assert not contract._validate_forward_axis({"pos_gate": section}, evidence, problems)["claimed_trigger"]


def test_provenance_precision_and_tokenization():
    assert contract.discover_aux_payloads(None) == []
    numbers = contract._NumberProvenance({"a": -15.551, "b": 1.25, "date": "2026-08-03T10:31:05.123Z",
                                          "stock": "600000.SH", "url": "https://a.test/21"})
    assert "−15.55%" in numbers and "1.3" in numbers and "1.2" in numbers
    assert "-3" not in numbers and "1.24" not in numbers
    assert contract._reading_tokens("活跃度72.4，上证报3455.78，科创50") == ["72.4", "3455.78"]
    table = "| 股 | 指标\n|---|---\n|甲| [4004,](https://a.b/123)；10,20；5-10%；中证500；2026-08-03 09:31:05；>22 实际−1.2%"
    assert contract._table_tokens(table) == {"4004", "10", "20", "5", "10%", "-1.2%"}
    assert contract._table_tokens("```\n" + table + "\n```") == set()
    problems = []
    complete = dict.fromkeys(contract._NUMERIC_EVIDENCE_KEYS, {})
    contract._validate_table_numbers("|股|距离|\n|---|---|\n|甲|低于 MA20 15.55%|", complete, problems, [], numbers)
    assert not problems


def test_chart_payload_scope_and_invalid_values():
    dated = [{"trade_date": str(x)} for x in (3, 1, 2)]
    scoped = report.market_data_for_report({"series": [3], "records": dated}, "2", Path("data"))
    assert "series" not in scoped and scoped["records"] == [dated[1], dated[2]]
    records = [{"trade_date": "1", "pe_ttm": v, "close": v} for v in (None, True, float("nan"), float("inf"), 15)]
    block = {"available": True, "records": records}
    evidence = {"market_trend": {"indices": {"chinext": {"pe_ttm": block}}}}
    assert report.extract_chinext_pe_payload(evidence)["records"] == records[-1:]
    assert report._clean_style_series_records(records, 10) == [{"trade_date": "1", "close": 15}]
    factor = {"level": [1, 2, 3], "relative_60d": [9, 9, 9]}
    evidence = {"market_trend": {"market_style": {"style_factors": {"available": True}}},
                "style_factor_series": {"dates": ["1", "2", "3"], "views": {"3y": {"size": {"from": "2"}}, "all": {}},
                                        "factors": {"size": factor, "volatility": factor}}}
    result = report.extract_style_factor_payload(evidence, None, "market_style")
    assert result["dates"] == ["2", "3"] and result["factors"] == {"size": {"level": [2, 3]}}
    assert set(result["views"]) == {"3y"} and "robustness" not in result


def test_browser_preserves_hero_attributes_lists_and_state_readings():
    from playwright.sync_api import sync_playwright
    from html_report.render_check import _browser_launch_options
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**_browser_launch_options())
        page = browser.new_page()
        page.set_content('<main id="report-body"><h2>判断</h2><p><a href="/上证+5%">上证+5%</a></p>'
                         '<div class="callout">样本 n=13</div><ol><li>材料</li></ol>'
                         '<ul><li>趋势状态：退潮·企稳(第 3 日)，后续说明</li>'
                         '<li>极值状态：底部出清分 2/6 w2/w6，顶部拥挤分 1/5</li></ul>'
                         '<table><tr><td>&lt;i&gt;</td></tr></table></main>')
        page.add_script_tag(content=HeroDecoration("判断", keyword_pattern="上证").js)
        assert page.locator(".summary-card a").get_attribute("href") == "/上证+5%"
        assert page.locator("ol li").inner_text() == "材料" and page.locator(".callout").inner_text() == "样本 n=13"
        page.add_script_tag(content=PillDecoration([(".*", "pill")]).js)
        assert page.locator("td span").inner_text() == "<i>" and not page.locator("td i").count()
        page.evaluate("window.__sec = {head: () => document.querySelector('main'), blocks: () => [document.querySelector('ul')]}")
        page.add_script_tag(content=report.TREND_STATE_CARD_JS)
        assert "企稳（第 3 日）" in page.locator(".tsc-state").inner_text()
        assert "后续说明" in page.locator(".trend-state-card li").first.inner_text()
        assert "顶部 1/5" in page.locator(".tsc-extreme").inner_text()
        page.add_script_tag(path=str(ROOT.parents[1] / "shared/html_report/chartkit.js"))
        assert page.evaluate("[null, undefined, '', false, true, '0', 0].map(CK.num)") == [None] * 5 + [0, 0]
        browser.close()


def test_stock_payload_selection_sorting_and_bars():
    rows = [{"trade_date": f"{i:03}", "vol": 3, "pct_chg": 2, "amount": 1} for i in reversed(range(130))]
    by_code = {code: {"name": name, "records": rows, "available": True} for code, name in (
        ("600001.SH", "甲"), ("600002.SH", "乙"), ("600003.SH", "丙"))}
    block = {"by_ts_code": by_code, "name_to_ts_code": {"别名": "600001.SH"}}
    payload = report.extract_stock_kline_payload({**block, "monthly": block}, None,
                                                  table_text="|**别名**|乙（600002.SH）|")
    assert set(payload["by_ts_code"]) == {"600001.SH", "600002.SH"}
    daily = payload["by_ts_code"]["600001.SH"]["records"]
    monthly = payload["monthly"]["by_ts_code"]["600002.SH"]["records"]
    assert daily[0]["trade_date"] == "010" and daily[-1]["trade_date"] == "129" and "vol" not in daily[0]
    assert monthly[0] == {"trade_date": "058", "vol": 3}
    index = report.extract_index_kline_payload({"market_trend": {"indices": {"shanghai": {"kline_records": rows}}}}, None)
    assert index["indices"]["shanghai"]["records"] == daily


def test_unavailable_trend_and_sorted_timelines():
    rows = [{"date": f"{i:03}", "state": "谨慎"} for i in reversed(range(110))]
    evidence = {"extreme_state": {"available": True, "recent": rows, "data_through": "109"},
                "trend_state_card": {"available": False, "data_through": "999"},
                "turnover_concentration": {"available": True, "recent": rows}}
    state = report.extract_state_timeline_payload(evidence)
    assert state["states"] == [] and state["data_through"] == "109"
    for recent in (state["scores"], report.extract_concentration_payload(evidence)["recent"]):
        assert [r["date"] for r in recent] == [f"{i:03}" for i in range(10, 110)]


def test_markdown_section_scope_and_degradation():
    text = "\ufeff---\r\nlabel: 环境与仓位总闸门\r\n---\r\n```\n# 产业趋势主线总览\n```\n正文引用环境与仓位总闸门。"
    assert contract.select_contract(text, report.DMS_CONTRACT) is report.DMS_CONTRACT
    assert contract.select_contract(text + "\n# 1. 产业趋势主线总览", report.DMS_CONTRACT) is contract.INDUSTRY_SWING_CONTRACT
    section = next(s for s in report.DMS_CONTRACT.sections if s.key == "m5_monthly_base")
    assert contract._matches_degradation("月线数据不可用", section)
    assert not contract._matches_degradation("月线暂缺。\n另一个指标失败", section)
    assert contract._rated_theme_count("```\n| 一个 | ★★★ |\n```\n  | 主题 | **★★** |") == 1
    market = contract.MarkdownSection(3, "市场风格", "", " | __风格因子__ | 读数 |\n未发生风格切换")
    outer = contract.MarkdownSection(2, "大盘温度", "", "风格反转")
    problems = []
    contract._validate_style_factors({"market_style": market, "temp_macro": outer},
                                     {"market_trend": {"market_style": {"style_factors": {"available": True}}}}, problems)
    assert not problems


def test_browser_chart_domains_and_missing_data():
    from playwright.sync_api import sync_playwright
    from html_report.render_check import _browser_launch_options
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**_browser_launch_options())
        page = browser.new_page()
        page.set_content('<main id="report-body"><h2>情绪趋势</h2></main>')
        page.add_script_tag(path=str(ROOT.parents[1] / "shared/html_report/chartkit.js"))
        page.evaluate("""() => {
          window.__sec = {head: () => null, tail: () => document.querySelector("h2"),
                          blocks: () => Array.from(document.querySelector("main").children)};
          window.results = {};
          window.__render = {attest: (name, row) => results[name] = row.rendered,
                             fail: (name, msg) => {throw new Error(msg)}};
        }""")
        def draw(script, payload):
            page.evaluate("(__payload) => {" + script + "}", payload)

        draw(report.MARKET_TRENDS_JS, {"records": [{"trade_date": "20260101", "融资净买入": 1e8},
                                                    {"trade_date": "20260102", "融资净买入": 2e8}]})
        bars = page.locator(".chart-card").nth(2).locator("svg rect")
        assert bars.count() == 4
        assert bars.nth(1).get_attribute("height") == bars.nth(3).get_attribute("height")
        assert float(bars.nth(0).get_attribute("height")) < float(bars.nth(1).get_attribute("height"))
        assert page.locator(".chart-subtitle").first.inner_text() == "该列暂无可绘制数值"
        draw(report.CHINEXT_PE_CHART_JS, {"records": [{"trade_date": "20260203", "pe_ttm": 23},
                                                     {"trade_date": "20260201", "pe_ttm": 20},
                                                     {"trade_date": "20260204", "pe_ttm": None}]})
        labels = page.locator(".chinext-pe-card svg text").all_text_contents()
        assert labels[-2:] == ["2026-02-01", "2026-02-03"]
        assert "最新 —" in page.locator(".chinext-pe-card").inner_text()
        draw(report.STYLE_COMPARE_JS, {"indices": []})
        assert page.evaluate("results['style-compare']") == 0
        browser.close()


def test_lifecycle_releases_pool_before_render():
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock, patch
    pool = SimpleNamespace(close_pool=Mock())
    lifecycle = SimpleNamespace(get_connection=lambda: nullcontext(None), build_window_payload=Mock(return_value={}))
    with patch.dict(sys.modules, {"db_core": pool, "theme_lifecycle": lifecycle}):
        assert report.load_lifecycle_payload(Path("report_20260803.md"), 20) is None
        lifecycle.build_window_payload.side_effect = RuntimeError("empty test store")
        assert report.load_lifecycle_payload(Path("report_20260803.md"), 20) is None
    assert pool.close_pool.call_count == 2


def test_contract_failure_skips_render_retry():
    from contextlib import redirect_stderr
    from io import StringIO
    from tempfile import TemporaryDirectory
    from unittest.mock import Mock
    from html_report.cli import RenderJob, render_report
    with TemporaryDirectory() as tmp:
        output = Path(tmp) / "report.html"
        builder = Mock()
        builder.render.side_effect = contract.ContractError("missing section")
        with redirect_stderr(StringIO()):
            status = render_report(description="test", argv=["--input", "report.md"],
                                   build_job=lambda args: RenderJob("body", builder, output))
        assert status == 1 and builder.render.call_count == 1 and not output.exists()


def test_published_gate_patterns_match_content_contract():
    import yaml
    outputs = yaml.safe_load((ROOT / "outputs.yaml").read_text())
    def visit(value):
        if isinstance(value, dict):
            if "forbidden_patterns" in value:
                yield value["forbidden_patterns"]
            for child in value.values():
                yield from visit(child)
        elif isinstance(value, list):
            for child in value:
                yield from visit(child)
    patterns = [p.pattern for p in contract._FORBIDDEN_ADVICE_PATTERNS.values()]
    assert patterns in list(visit(outputs))


def test_annotated_stock_names_survive_daily_and_monthly_filters():
    stocks = {"300750.SZ": {"name": "宁德 时代"}, "600000.SH": {"name": "浦发 银行"}}
    block = {"name_to_ts_code": {"宁德 时代": "300750.SZ"}, "by_ts_code": stocks}
    payload = report.extract_stock_kline_payload({**block, "monthly": block}, None,
                                                  table_text="| 宁德时代（龙头） | 浦发银行(银行) |")
    for data in (payload, payload["monthly"]):
        assert data["name_to_ts_code"]["宁德时代"] == "300750.SZ"
        assert set(data["by_ts_code"]) == set(stocks)


def test_kline_js_averages_recover_after_missing_close():
    from playwright.sync_api import sync_playwright
    from html_report.render_check import _browser_launch_options
    def js_function(name):
        start = report.KLINE_CHARTS_JS.index("function " + name + "(")
        return report.KLINE_CHARTS_JS[start:report.KLINE_CHARTS_JS.index("\n}", start) + 2]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**_browser_launch_options())
        page = browser.new_page()
        page.add_script_tag(content=js_function("rollingAverage") + "\n" + js_function("normalizeStockName"))
        assert page.evaluate("rollingAverage([1,2,NaN,4,5,null,0,2].map(close => ({close})), 2)") == [
            None, 1.5, None, None, 4.5, None, None, 1]
        assert page.evaluate("normalizeStockName('宁德 时代（龙头）(观察)')") == "宁德时代"
        browser.close()


def test_forward_followup_bullet_checks_each_joined_horizon():
    pulse = {"available": True, "gate": True}
    signal = {"key": "pulse_gate", "publishable": True,
              "horizons": [{"horizon_days": day, "n": 13} for day in (2, 3)],
              "gate_detail": {"publishable_horizons": [3]}}
    evidence = {"forward_odds": {"available": True, "pulse": pulse, "signals": [signal]}}
    for joiner in ("/", "、"):
        body = f"- 前瞻轴：情绪脉冲触发\n- 历史 13 次同类日之后 +2{joiner}+3 日"
        problems = []
        audit = contract._validate_forward_axis({"pos_gate": contract.MarkdownSection(2, "", "", body)},
                                                evidence, problems)
        assert audit["sample_size_cited"] and audit["mentioned_horizons"] == [2, 3]
        assert audit["unsupported_horizons"] == [2] and len(problems) == 1


def test_provenance_scaled_halfway_jitter():
    import math
    for scale in (0.01, 100):
        # A derived reading can accumulate several binary rounding steps before scaling.
        candidate = 1.25 / scale
        for _ in range(4):
            candidate = math.nextafter(candidate, math.inf)
        numbers = contract._NumberProvenance({"reading": candidate})
        assert "1.2" in numbers
        assert "1.19" not in numbers
