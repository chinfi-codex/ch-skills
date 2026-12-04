from __future__ import annotations

import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from html_report.components_composite import EXAMPLES, render  # noqa: E402


TYPES = {
    "ohlcv_chart",
    "metric_row_board",
    "valuation_band",
    "credit_curve",
    "credit_ladder",
    "ordinal_position_map",
    "tracking_history",
    "master_detail_explorer",
    "dashboard_deck",
}


class _MarkupSecurityAudit(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.problems: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "script":
            self.problems.append("script element")
        self.problems.extend(name for name, _value in attrs if name.lower().startswith("on"))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)


class CompositeComponentTests(unittest.TestCase):
    def test_examples_are_complete_minimal_static_datasets(self) -> None:
        self.assertEqual(set(EXAMPLES), TYPES)
        for kind, example in EXAMPLES.items():
            with self.subTest(kind=kind):
                self.assertEqual(example["component"]["type"], kind)
                self.assertIsInstance(example["data"], (dict, list))
                out = render(example["component"], example["data"])
                self.assertTrue(out.strip())
                self.assertIn(f'data-component="{kind}"', out)
                self.assertNotIn("<script", out.lower())
                self.assertNotRegex(out, r"\son[a-z]+\s*=")

    def test_every_type_has_a_static_empty_state(self) -> None:
        for kind in sorted(TYPES):
            with self.subTest(kind=kind):
                out = render({"type": kind}, {})
                self.assertIn("rc-empty", out)
                self.assertNotIn("<script", out.lower())

    def test_invalid_component_and_unknown_type_are_rejected(self) -> None:
        with self.assertRaises(TypeError):
            render([], {})  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            render({}, {})
        with self.assertRaises(ValueError):
            render({"type": "raw_html"}, {})

    def test_ohlcv_draws_ohlc_ma_amount_and_only_exact_date_events(self) -> None:
        component = {
            "type": "ohlcv_chart",
            "encoding": {
                "date": "day",
                "open": "o",
                "high": "h",
                "low": "l",
                "close": "c",
                "amount": "turnover",
            },
            "options": {"ma_periods": [2], "price_digits": 2},
        }
        data = {
            "rows": [
                {"day": "2024-01-01", "o": 10, "h": 12, "l": 9, "c": 11, "turnover": 100},
                {"day": "2024-01-02", "o": 11, "h": 13, "l": 10, "c": 12, "turnover": 180},
                {"day": "2024-01-03", "o": 12, "h": 14, "l": 11, "c": 13, "turnover": 140},
            ],
            "events": [
                {"date": "2024-01-02", "label": "发布 <Alpha>"},
                {"date": "2024-01", "label": "不能模糊匹配"},
            ],
        }
        out = render(component, data)
        self.assertIn("<svg", out)
        self.assertEqual(out.count('class="rc-candle"'), 3)
        self.assertEqual(out.count('class="rc-amount-bar"'), 3)
        self.assertIn('data-ma-period="2"', out)
        self.assertIn('data-event-date="2024-01-02"', out)
        self.assertNotIn('data-event-date="2024-01"', out)
        self.assertIn("发布 &lt;Alpha&gt;", out)
        self.assertNotIn("发布 <Alpha>", out)

    def test_metric_row_board_projects_value_progress_delta_sparkline_and_badges(self) -> None:
        component = {
            "type": "metric_row_board",
            "encoding": {
                "label": "name",
                "value": "reading",
                "progress": "done",
                "delta": "change",
                "sparkline": "trend",
                "badges": "tags",
            },
            "options": {"delta_suffix": " pct"},
        }
        out = render(component, [{
            "name": "完成率 <核心>",
            "reading": 86.4,
            "unit": "%",
            "done": 0.625,
            "change": 1.2,
            "trend": [1, 3, 2, 5],
            "tags": ["重点", "<风险>"],
        }])
        self.assertIn("完成率 &lt;核心&gt;", out)
        self.assertIn("86.4%", out)
        self.assertRegex(out, r"<progress[^>]*value=\"62\.5\"")
        self.assertIn("+1.2 pct", out)
        self.assertIn('class="rc-sparkline"', out)
        self.assertIn("重点", out)
        self.assertIn("&lt;风险&gt;", out)
        self.assertNotIn("<风险>", out)

    def test_metric_row_board_accepts_structured_delta_progress_and_history(self) -> None:
        out = render(
            {"type": "metric_row_board", "options": {}},
            {"rows": [{
                "label": "路径 W2", "value": 60, "active": True, "color": "var(--neg)",
                "progress": {"value": 60, "domain": [0, 100]},
                "delta": {"value": 2, "unit": "pp", "baseline_date": "2026-08-07"},
                "history": [{"x": "2026-08-07", "y": 58}, {"x": "2026-08-08", "y": 60}],
                "badges": ["当前路径"],
            }]},
        )
        self.assertIn('class="rc-metric-progress"', out)
        self.assertIn('class="rc-sparkline"', out)
        self.assertIn("+2pp", out)
        self.assertIn("较 2026-08-07", out)
        self.assertIn("is-active", out)
        self.assertNotIn("{'value':", out)
        self.assertNotIn("{'date':", out)

    def test_sparkline_requires_two_points_and_does_not_connect_missing_values(self) -> None:
        single = render({"type": "metric_row_board"}, [{"label": "单日", "value": 1, "history": [1]}])
        self.assertNotIn('class="rc-sparkline"', single)
        gapped = render(
            {"type": "metric_row_board"},
            [{"label": "缺口", "value": 2, "history": [1, None, 2]}],
        )
        self.assertIn('class="rc-sparkline"', gapped)
        self.assertIn("M", gapped)

    def test_metric_row_board_honours_max_rows(self) -> None:
        out = render(
            {"type": "metric_row_board", "options": {"max_rows": 1}},
            [{"label": "第一项", "value": 1}, {"label": "第二项", "value": 2}],
        )
        self.assertIn("第一项", out)
        self.assertNotIn("第二项", out)

    def test_valuation_band_draws_price_band_lines_and_fill(self) -> None:
        component = {
            "type": "valuation_band",
            "encoding": {"date": "day", "value": "price", "bands": ["low", "high"]},
            "options": {"band_labels": {"low": "下轨", "high": "上轨"}},
        }
        out = render(component, [
            {"day": "2024-01-01", "price": 12, "low": 10, "high": 16},
            {"day": "2024-01-02", "price": 13, "low": 11, "high": 17},
        ])
        self.assertIn('class="rc-valuation-fill"', out)
        self.assertIn('class="rc-valuation-price"', out)
        self.assertEqual(out.count('class="rc-valuation-band-line"'), 2)
        self.assertIn("下轨", out)
        self.assertIn("上轨", out)

    def test_credit_curve_uses_logarithmic_term_positions(self) -> None:
        component = {
            "type": "credit_curve",
            "encoding": {"term": "tenor", "value": "yield"},
            "options": {"term_suffix": "Y"},
        }
        out = render(component, [
            {"tenor": 1, "yield": 1.8},
            {"tenor": 10, "yield": 2.4},
            {"tenor": 100, "yield": 3.1},
        ])
        self.assertIn('data-x-scale="log"', out)
        self.assertIn('class="rc-credit-curve-line"', out)
        positions = {}
        for match in re.finditer(r"<circle\b[^>]*>", out):
            attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', match.group()))
            if "data-term" in attrs:
                positions[float(attrs["data-term"])] = float(attrs["cx"])
        self.assertEqual(set(positions), {1.0, 10.0, 100.0})
        self.assertAlmostEqual(positions[10.0] - positions[1.0], positions[100.0] - positions[10.0])
        self.assertIn("100Y", out)

    def test_credit_ladder_draws_term_bars_and_amounts(self) -> None:
        out = render({"type": "credit_ladder", "options": {"value_suffix": " 亿"}}, [
            {"label": "1年以内", "amount": 3},
            {"label": "1-3年", "amount": 5},
            {"label": "3年以上", "amount": 2},
        ])
        self.assertEqual(out.count('class="rc-ladder-bar"'), 3)
        self.assertIn('data-value="5"', out)
        self.assertIn("1-3年", out)
        self.assertIn("5 亿", out)

    def test_ordinal_position_map_draws_ordered_axes_completion_objects_and_arrows(self) -> None:
        data = {
            "axes": {
                "x": {"label": "自动化", "levels": ["辅助", "代理"]},
                "y": {"label": "治理", "levels": ["试点", "规模化"]},
            },
            "objects": [{
                "id": "coding",
                "label": "编程助手 <团队>",
                "x": "代理",
                "y": "规模化",
                "previous_x": "辅助",
                "previous_y": "试点",
                "completion": 0.75,
                "details": "已在两个项目使用",
            }],
        }
        out = render({"type": "ordinal_position_map"}, data)
        self.assertIn("自动化", out)
        self.assertIn("治理", out)
        self.assertIn("辅助", out)
        self.assertIn("规模化", out)
        self.assertIn('class="rc-position-move"', out)
        self.assertIn("marker-end=", out)
        self.assertIn('class="rc-object-completion"', out)
        self.assertIn('stroke-dasharray="75 100"', out)
        self.assertIn("编程助手 &lt;团队&gt;", out)
        self.assertIn("已在两个项目使用", out)

    def test_ordinal_position_map_supports_news_ai_adapter_contract(self) -> None:
        data = {
            "x_stages": [
                {"id": "x1", "label": "问答"}, {"id": "x2", "label": "协同"},
                {"id": "x3", "label": "代理"}, {"id": "x4", "label": "自治"},
            ],
            "y_stages": [
                {"id": "y1", "label": "个人"}, {"id": "y2", "label": "团队"},
                {"id": "y3", "label": "组织"}, {"id": "y4", "label": "生态"},
            ],
            "items": [
                {"id": "v1", "name": "研发向量", "x_stage": "x2", "y_stage": "y2",
                 "grad": 0.25, "side": "right", "links": ["f1"], "pain": "上下文分散",
                 "days_label": "30 天"},
                {"id": "v2", "name": "直接坐标", "x_score": 3.5, "y_score": 2.5},
                {"id": "free", "name": "未挂钩试验", "unlinked": True, "note": "待观察"},
            ],
            "forms": [{"id": "f1", "name": "编程副驾", "score": 1.5, "pen": "渗透",
                       "asks": "需求", "segment": "研发", "signal": "活跃"}],
            "objects": [
                {"name": "星标对象", "grade": "star", "vector_id": "v1", "form_id": "f1",
                 "note": "重点跟踪"},
                {"name": "圆点对象", "grade": "circle", "x_score": 2, "y_score": 3},
                {"name": "零档对象", "grade": "star", "x_stage": 0, "y_stage": 0,
                 "note": "底部区域"},
            ],
            "moves": [{"id": "v1", "name": "阶段跃迁", "from_score": 1, "date": "2026-10-26"}],
        }
        out = render({"type": "ordinal_position_map"}, data)
        self.assertIn("问答", out)
        self.assertIn("生态", out)
        self.assertIn('data-x-score="2.25"', out)
        self.assertIn('data-y-score="2.25"', out)
        self.assertIn('data-x-score="3.5"', out)
        self.assertIn('class="rc-form-marker"', out)
        self.assertIn("编程副驾", out)
        self.assertIn("渗透", out)
        self.assertIn('class="rc-grade-star"', out)
        self.assertIn('class="rc-grade-dot"', out)
        self.assertIn('class="rc-position-move"', out)
        move_match = re.search(r'<line\b[^>]*class="rc-position-move"[^>]*>', out)
        self.assertIsNotNone(move_match)
        move_attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', move_match.group()))
        self.assertEqual(move_attrs["x1"], move_attrs["x2"])
        self.assertNotEqual(move_attrs["y1"], move_attrs["y2"])
        self.assertIn("阶段跃迁", out)
        self.assertIn("2026-10-26", out)
        self.assertIn('class="rc-unlinked-lane"', out)
        self.assertIn("未挂钩试验", out)
        self.assertIn("零档对象", out)
        self.assertIn("上下文分散", out)
        self.assertIn("30 天", out)

    def test_dense_ordinal_map_uses_numbered_marks_with_full_key_list(self) -> None:
        data = {
            "x_stages": [{"id": 1, "label": "萌芽"}, {"id": 2, "label": "早期采用"}, {"id": 3, "label": "主流化"}],
            "y_stages": [{"id": 1, "label": "实验"}, {"id": 2, "label": "收敛中"}, {"id": 3, "label": "事实标准"}],
            "items": [
                {"id": f"v-{index}", "name": f"Vector {index}", "x_score": 2.5, "y_score": 2.5}
                for index in range(1, 10)
            ],
            "forms": [
                {"id": "f-shared", "name": f"Form {index}", "score": 2.5, "pen": 2, "asks": 3}
                for index in range(1, 7)
            ],
            "objects": [
                {"name": f"Object {index}", "grade": "a", "vector_id": "v-1", "form_id": "f-shared"}
                for index in range(1, 5)
            ],
        }
        out = render({"type": "ordinal_position_map"}, data)
        svg = out.split("</svg>", 1)[0]
        self.assertIn(">V1</text>", svg)
        self.assertIn(">O1</text>", svg)
        self.assertIn(">F1</text>", svg)
        self.assertNotIn(">Vector 1</text>", svg)
        self.assertNotIn(">Object 1</text>", svg)
        self.assertNotIn(">Form 1</text>", svg)
        self.assertIn("V1 Vector 1", out)
        self.assertIn("O1 Object 1", out)
        self.assertIn("F1 Form 1", out)

    def test_valuation_band_consumes_registry_metric_series_windows_and_current(self) -> None:
        out = render({"type": "valuation_band"}, {
            "metric": {"key": "pe_ttm", "label": "PE-TTM", "current": 14},
            "series": [
                {"trade_date": "2024-01-01", "pe_ttm": 10},
                {"trade_date": "2024-01-02", "pe_ttm": 12},
                {"trade_date": "2024-01-03", "pe_ttm": 13},
            ],
            "windows": {
                "1y": {"sample_size": 3, "min": 9, "p25": 10, "median": 12,
                       "p75": 14, "max": 16, "current_percentile": 50},
                "5y": {"sample_size": 30, "min": 6, "p25": 8, "median": 11,
                       "p75": 15, "max": 20, "current_percentile": 62.5},
            },
        })
        self.assertNotIn("rc-empty", out)
        self.assertIn('data-metric="pe_ttm"', out)
        self.assertIn('data-window="5y"', out)
        self.assertIn('class="rc-valuation-price"', out)
        self.assertIn('class="rc-valuation-fill"', out)
        self.assertEqual(out.count('class="rc-valuation-band-line"'), 5)
        self.assertIn('class="rc-valuation-current"', out)
        self.assertIn('data-value="14"', out)
        self.assertIn("62.5%", out)
        self.assertIn("PE-TTM", out)

    def test_credit_curve_consumes_issuers_rungs_anchors_and_option_exclusion(self) -> None:
        out = render({"type": "credit_curve"}, {
            "issuers": {
                "ALPHA": {
                    "name": "Alpha Issuer", "rung": 1,
                    "points": [
                        {"years": 1, "gspread_bp": 80},
                        {"years": 10, "gspread_bp": 120},
                        {"years": 100, "gspread_bp": 180},
                        {"years": 2, "gspread_bp": 999, "has_embedded_option": True},
                        {"years": 3, "gspread_bp": 0},
                        {"years": 4, "gspread_bp": -20},
                    ],
                },
            },
            "rung_map": {"1": {"name": "核心档", "anchor_5_10y": 110}},
            "exclude_option": True,
        })
        self.assertNotIn("rc-empty", out)
        self.assertIn('data-x-scale="log"', out)
        self.assertIn("Alpha Issuer", out)
        self.assertIn("核心档", out)
        self.assertIn('data-rung="1"', out)
        self.assertIn('class="rc-credit-anchor"', out)
        self.assertIn('data-value="110"', out)
        points = []
        for match in re.finditer(r"<circle\b[^>]*>", out):
            attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', match.group()))
            if "data-term" in attrs:
                points.append(attrs)
        self.assertEqual({item["data-term"] for item in points}, {"1", "10", "100"})
        self.assertNotIn("999", out)
        positions = {float(item["data-term"]): float(item["cx"]) for item in points}
        self.assertAlmostEqual(positions[10] - positions[1], positions[100] - positions[10])

    def test_credit_ladder_orders_rungs_and_treats_assignment_as_audit_only(self) -> None:
        out = render({"type": "credit_ladder", "options": {"members": True}}, {
            "rungs": [
                {"rung": 2, "name": "二档", "median_5_10y": 200,
                 "anchor_5_10y": 180, "members": ["B"]},
                {"rung": 1, "name": "一档", "median_5_10y": 100,
                 "anchor_5_10y": 90, "members": ["A"]},
            ],
            "rung_assignment": {
                "A": {"rung": 2, "source": "人工配置"},
                "GHOST": {"rung": 9, "source": "人工配置"},
            },
        })
        self.assertNotIn("rc-empty", out)
        self.assertEqual(out.count('class="rc-ladder-reading"'), 2)
        self.assertEqual(out.count('class="rc-ladder-anchor"'), 2)
        self.assertNotIn('class="rc-ladder-bar"', out)
        self.assertLess(out.index('data-rung="1"'), out.index('data-rung="2"'))
        self.assertIn('data-value="100"', out)
        self.assertIn('data-value="200"', out)
        self.assertIn('data-rung-assignment="audit-only"', out)
        self.assertIn("GHOST", out)
        self.assertIn("不参与调档", out)
        self.assertNotIn('data-rung="9"', out)

    def test_ohlcv_uses_market_color_semantics_and_zero_valued_event_date(self) -> None:
        data = {
            "rows": [
                {"day": 0, "open": 1, "high": 3, "low": 0.5, "close": 2},
                {"day": 1, "open": 2, "high": 2.5, "low": 0.5, "close": 1},
            ],
            "events": [{"value": 0, "label": "零值事件", "overlay_id": "risk-events"}],
        }

        def wick_colors(semantics: str) -> list[str]:
            out = render({"type": "ohlcv_chart", "color_semantics": semantics}, data)
            colors = []
            for match in re.finditer(r'<line\b(?=[^>]*class="rc-candle-wick")[^>]*>', out):
                attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', match.group()))
                colors.append(attrs["stroke"])
            return colors

        self.assertEqual(wick_colors("cn_market"), ["var(--neg)", "var(--pos)"])
        self.assertEqual(wick_colors("us_market"), ["var(--pos)", "var(--neg)"])
        out = render({"type": "ohlcv_chart", "color_semantics": "cn_market"}, data)
        self.assertIn('data-event-date="0"', out)
        self.assertIn('data-overlay-id="risk-events"', out)
        self.assertIn("零值事件", out)

    def test_ordinal_position_map_separates_same_score_objects_and_form_labels(self) -> None:
        data = {
            "x_stages": [{"id": 1, "label": "X1"}, {"id": 2, "label": "X2"},
                         {"id": 3, "label": "X3"}],
            "y_stages": [{"id": 1, "label": "Y1"}, {"id": 2, "label": "Y2"},
                         {"id": 3, "label": "Y3"}],
            "items": [{"id": "vector", "name": "同分向量", "x_score": 1.5, "y_score": 2.5}],
            "objects": [
                {"id": "object-b", "name": "对象 B", "grade": "circle",
                 "x_score": 1.5, "y_score": 2.5},
                {"id": "object-a", "name": "对象 A", "grade": "circle",
                 "x_score": 1.5, "y_score": 2.5},
            ],
            "forms": [
                {"id": "form-b", "name": "形态 B", "score": 1.5},
                {"id": "form-a", "name": "形态 A", "score": 1.5},
            ],
        }

        def coordinates(payload: dict) -> tuple[dict, dict]:
            out = render({"type": "ordinal_position_map"}, payload)
            points = {}
            for match in re.finditer(r"<circle\b[^>]*>", out):
                attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', match.group()))
                if attrs.get("data-object") in {"vector", "object-a", "object-b"}:
                    points[attrs["data-object"]] = (attrs["cx"], attrs["cy"])
            labels = {}
            for match in re.finditer(r'<text\b(?=[^>]*class="rc-form-label")[^>]*>', out):
                attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', match.group()))
                labels[attrs["data-form-id"]] = (attrs["x"], attrs["y"])
            return points, labels

        points, labels = coordinates(data)
        self.assertNotEqual(points["object-a"], points["object-b"])
        self.assertNotEqual(points["vector"], points["object-a"])
        self.assertNotEqual(labels["form-a"], labels["form-b"])
        reversed_data = {**data, "items": list(reversed(data["items"])),
                         "objects": list(reversed(data["objects"])),
                         "forms": list(reversed(data["forms"]))}
        self.assertEqual(coordinates(reversed_data), (points, labels))

    def test_metric_row_board_draws_full_row_fill_and_explicit_ticks(self) -> None:
        out = render({"type": "metric_row_board"}, {"rows": [{
            "label": "升级阶梯", "value": 5,
            "progress": {"value": 5, "domain": [0, 10], "ticks": [0, 5, 10]},
        }]})
        fill = re.search(r'<span\b(?=[^>]*class="rc-metric-row-progress")[^>]*>', out)
        self.assertIsNotNone(fill)
        fill_attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', fill.group()))
        self.assertIn("position:absolute", fill_attrs["style"])
        self.assertIn("width:50%", fill_attrs["style"])
        self.assertEqual(fill_attrs["aria-hidden"], "true")
        self.assertTrue(out[fill.end():].startswith("</span>"))
        self.assertNotRegex(fill.group(), r"/>$")
        ticks = []
        for match in re.finditer(r'<span\b(?=[^>]*class="rc-metric-tick")[^>]*>', out):
            attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', match.group()))
            ticks.append(attrs)
        self.assertEqual([item["data-tick"] for item in ticks], ["0", "5", "10"])
        self.assertIn("left:50%", ticks[1]["style"])
        self.assertIn('class="rc-metric-progress"', out)

    def test_tracking_history_has_step_sparkline_and_native_details(self) -> None:
        data = {"fields": [{
            "label": "毛利率",
            "history": [
                {"asof": "2026-08-01", "value": 20, "note": "首次", "source": "季报"},
                {"asof": "2026-09-01", "value": 24, "note": "更新 <复核>", "confidence": "高"},
            ],
        }]}
        out = render({"type": "tracking_history"}, data)
        self.assertIn('class="rc-step-sparkline"', out)
        step_svg = re.search(r'<svg class="rc-step-sparkline".*?</svg>', out, re.DOTALL)
        self.assertIsNotNone(step_svg)
        self.assertIn("H", step_svg.group())
        self.assertIn("V", step_svg.group())
        self.assertIn("<details", out)
        self.assertIn("2026-09-01", out)
        self.assertIn("更新 &lt;复核&gt;", out)
        self.assertIn("季报", out)
        self.assertIn("高", out)

    def test_master_detail_is_fully_readable_and_navigable_without_javascript(self) -> None:
        data = {"items": [{
            "id": "item/1",
            "title": "对象 <一>",
            "summary": "全部摘要",
            "group": "观察",
            "details": {"依据": "全部细节 <原文>", "下一步": "复核"},
        }]}
        out = render({"type": "master_detail_explorer"}, data)
        self.assertIn("<nav", out)
        self.assertIn('href="#', out)
        self.assertRegex(out, r"<details[^>]*open")
        self.assertIn("全部摘要", out)
        self.assertIn("全部细节 &lt;原文&gt;", out)
        self.assertIn("复核", out)
        self.assertIn('data-group="观察"', out)
        self.assertIn('data-explorer=', out)
        self.assertIn('data-master-item="item/1"', out)
        self.assertIn('data-item-id="item/1"', out)
        self.assertIn('data-detail-for="item/1"', out)
        self.assertIn('data-filters=', out)
        self.assertNotIn("<script", out.lower())
        self.assertNotRegex(out, r"\son[a-z]+\s*=")

    def test_master_detail_does_not_invent_sort_or_group_controls(self) -> None:
        out = render(
            {"type": "master_detail_explorer"},
            {"items": [{"id": "one", "title": "对象", "group": "组", "details": {}}]},
        )
        self.assertNotIn("data-sort-mode", out)
        self.assertNotIn("data-group-mode", out)

    def test_master_detail_emits_declared_filter_sort_group_and_pagination_hooks(self) -> None:
        component = {
            "type": "master_detail_explorer",
            "options": {
                "filters": [
                    {"key": "search", "type": "search", "label": "搜索"},
                    {"key": "group", "type": "single", "label": "主线"},
                    {"key": "active", "type": "boolean", "label": "有效"},
                    {"key": "tags", "type": "multi", "label": "标签"},
                ],
                "sort_modes": ["input", "title"], "group_modes": ["flat", "group"],
                "page_size": 1, "detail_layout": "flow", "initial_select": "two",
            },
        }
        data = {"items": [
            {"id": "one", "title": "第一项", "group": "A", "tags": ["强"],
             "facets": {"active": True}, "details": {"说明": "一"}},
            {"id": "two", "title": "第二项", "group": "B", "tags": ["弱"],
             "facets": {"active": False}, "details": {"说明": "二"}},
        ]}
        out = render(component, data)
        self.assertIn('data-filter-key="search"', out)
        self.assertIn('data-filter-key="group"', out)
        self.assertIn('data-filter-key="active"', out)
        self.assertIn('multiple="multiple"', out)
        self.assertIn('data-sort-mode="sort"', out)
        self.assertIn('data-group-mode="group"', out)
        self.assertIn('data-more="true"', out)
        self.assertIn('data-page-size="1"', out)
        self.assertIn('data-initial-select="two"', out)
        self.assertIn('data-detail-layout="flow"', out)
        self.assertIn('data-sort-title="第一项"', out)
        self.assertIn('data-active="false"', out)
        self.assertIn('data-filter-empty="true"', out)

    def test_dashboard_deck_composes_only_whitelisted_sections(self) -> None:
        data = {"sections": [
            {
                "type": "metric_row_board",
                "title": "指标 <总览>",
                "data": [{"label": "收入", "value": 12}],
            },
            {"type": "raw_html", "data": {"html": "<script>alert(1)</script>"}},
            {"type": "dashboard_deck", "data": {"sections": []}},
        ]}
        out = render({"type": "dashboard_deck"}, data)
        self.assertIn('data-component="dashboard_deck"', out)
        self.assertIn('data-component="metric_row_board"', out)
        self.assertIn("指标 &lt;总览&gt;", out)
        self.assertIn("收入", out)
        self.assertNotIn("alert(1)", out)
        self.assertNotIn('data-component="raw_html"', out)

    def test_dashboard_deck_honours_section_order_and_registered_aliases(self) -> None:
        data = {"sections": [
            {"type": "kpi", "data": {"items": [{"title": "指标", "value": 1}]}},
            {"type": "calendar", "data": {"events": [{"date": "2026-10-27", "title": "节点"}]}},
        ]}
        out = render(
            {"type": "dashboard_deck", "options": {"section_order": ["calendar", "kpi"]}},
            data,
        )
        self.assertLess(out.index('data-section-type="calendar"'), out.index('data-section-type="kpi"'))
        self.assertIn('class="rc-event-calendar-wrap"', out)
        self.assertIn('class="rc-metric-grid"', out)

    def test_details_and_component_metadata_cannot_inject_markup(self) -> None:
        component = {
            "type": "master_detail_explorer",
            "id": 'x" onclick="alert(1)',
            "title": '<img src=x onerror="alert(1)">',
        }
        out = render(component, {"items": [{
            "id": 'a" onmouseover="alert(1)',
            "title": "安全",
            "summary": "摘要",
            "details": "</details><script>alert(1)</script>",
        }]})
        self.assertNotIn("<img", out)
        self.assertNotIn("<script", out.lower())
        audit = _MarkupSecurityAudit()
        audit.feed(out)
        self.assertEqual(audit.problems, [])
        self.assertIn("&lt;/details&gt;&lt;script&gt;alert(1)&lt;/script&gt;", out)


if __name__ == "__main__":
    unittest.main()
