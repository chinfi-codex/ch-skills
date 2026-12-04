"""The discoverable contract for declarative HTML report components.

The registry is deliberately data, not a plugin system.  Agents can inspect it
with ``python3 -m html_report.component_registry``; skills cannot mutate it at
runtime.  A registry entry describes a renderable component, not merely a name
reserved for future work.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ComponentSpec:
    name: str
    family: str
    kind: str = "figure"
    shape: str = "mapping_or_rows"
    data_keys: tuple[str, ...] = ()
    params: tuple[str, ...] = ()
    required_params: tuple[str, ...] = ()
    uses: tuple[str, ...] = ()
    purpose: str = ""
    rules: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "type": self.name,
            "schema_version": "component/1",
            "family": self.family,
            "kind": self.kind,
            "dataset_shape": self.shape,
            "required_data": list(self.data_keys),
            "parameters": {
                name: {"required": name in self.required_params}
                for name in self.params
            },
            "composition": list(self.uses),
            "purpose": self.purpose,
            "rules": list(self.rules),
            "engines": ["static", "browser"],
        }


def S(name: str, family: str, purpose: str, *, kind: str = "figure",
      shape: str = "mapping_or_rows", data: tuple[str, ...] = (),
      params: tuple[str, ...] = (), required: tuple[str, ...] = (),
      uses: tuple[str, ...] = (), rules: tuple[str, ...] = ()) -> ComponentSpec:
    return ComponentSpec(name, family, kind, shape, data, params, required, uses, purpose, rules)


_SPECS = (
    S("prose", "foundation", "正文、解释与证据", shape="any", params=("frontmatter", "preserve_linebreaks", "allow_raw_html"), rules=("原始 HTML 默认关闭",)),
    S("data_table", "foundation", "多字段精确对照", data=("columns", "rows"), params=("align", "format", "sticky_header", "colorize"), rules=("缺失单元格不得显示为零",)),
    S("matrix_table", "foundation", "双分类维度矩阵", data=("rows", "columns", "cells"), params=("cell_format", "missing_label", "column_groups"), uses=("data_table",)),
    S("status_badge", "foundation", "离散状态与质量标签", kind="decoration", shape="any", params=("tone", "rules", "shape", "max", "unknown_tone"), rules=("未识别状态保持中性",)),
    S("callout", "foundation", "风险、口径与调研提示", data=("kind",), params=("title", "body", "fields", "badges", "collapsible")),
    S("summary_hero", "foundation", "全页核心结论摘要", kind="decoration", shape="any", params=("heading", "heading_prefix", "collect_tags", "max_blocks", "stop_mode", "keyword_pattern"), uses=("prose", "status_badge")),
    S("metric_grid", "foundation", "关键标量与变化", data=("items",), params=("columns", "value_format", "sign_value")),
    S("card_grid", "foundation", "同级对象卡片列表", kind="decoration", data=("items",), params=("layout", "numbered", "severity_field", "max_items", "source", "heading_prefix", "section"), uses=("status_badge",)),
    S("disclosure", "foundation", "次级证据与折叠详情", data=("summary", "content"), params=("mode", "open", "open_latest", "print_open", "heading_pattern")),
    S("version_timeline", "foundation", "报告版本及变化追溯", data=("entries",), params=("sort", "popover", "jump_to_updates", "changelog_heading", "mode"), uses=("event_timeline", "disclosure"), rules=("少于两个版本不生成时间轴",)),

    S("line_chart", "trend", "连续时间或数值趋势", data=("series",), params=("x_type", "y_scale", "show_points", "end_labels", "missing", "unit"), rules=("单条序列至少两个有效点才连线", "缺失默认断线",)),
    S("normalized_line", "trend", "同窗口相对强弱", data=("series",), params=("base", "base_mode", "window", "shared_x", "benchmark_series", "normalize_in"), required=("base_mode", "window"), uses=("line_chart", "reference_overlay"), rules=("基期必须为正且日期轴对齐",)),
    S("xy_line_chart", "trend", "数值横轴多实体曲线", data=("series",), params=("sort_by_x", "connect_min_points", "x_scale", "end_labels"), uses=("line_chart",)),
    S("log_line_chart", "trend", "跨数量级趋势", data=("series",), params=("domain", "non_positive", "tick_values", "show_scale_note"), uses=("line_chart",), rules=("用于刻度的值必须为正",)),
    S("line_area_combo", "trend", "总量面积与因子线", params=("shared_y", "y_scale", "stack_areas", "legend"), uses=("line_chart",)),
    S("sparkline", "trend", "行内迷你历史轨迹", shape="any", params=("mode", "x_mode", "show_endpoints", "anchor_value", "unit"), rules=("不足两点不画趋势",)),

    S("bar_chart", "compare", "分类或期间数值比较", data=("categories", "series"), params=("orientation", "mode", "zero_baseline", "sort", "label_format")),
    S("diverging_bar", "compare", "正负方向与零轴幅度", data=("rows",), params=("zero_axis", "max_rows", "sort", "positive_semantics"), required=("positive_semantics",), uses=("bar_chart",)),
    S("ranked_bar", "compare", "分类排名与强度", data=("rows",), params=("rank_by", "scale", "max_rows", "show_value", "badges", "meta", "ties", "active_key", "value_suffix"), uses=("bar_chart", "status_badge")),
    S("stacked_bar", "compare", "单期或少量期间构成", data=("categories", "segments"), params=("mode", "normalize", "segment_order", "total_field"), uses=("bar_chart",), rules=("所有分段属于同一总量",)),
    S("stacked_area", "compare", "总量及构成的连续变化", data=("times", "bands"), params=("missing", "total", "top_n", "other"), uses=("stacked_bar",), rules=("至少两个时点；单日可降级为堆叠条",)),
    S("progress_scale", "compare", "固定范围中的当前位置", shape="any", params=("domain", "scale", "ticks", "anchor_value", "out_of_range", "value", "label"), required=("domain",)),

    S("scatter_plot", "relation", "两个数值变量的关系", data=("points",), params=("x_domain", "y_domain", "outlier", "zero_lines", "labels", "group_by"), rules=("截断或丢弃越界点必须可审计",)),
    S("heat_wall", "relation", "实体分组强度墙", data=("groups",), params=("color_scale", "domain", "threshold_marks", "tooltip_fields"), required=("color_scale",)),
    S("range_band", "relation", "区间、分位与不确定带", data=("band",), params=("band_mode", "references", "series", "allow_line_only"), required=("band_mode",), uses=("line_chart", "reference_overlay")),
    S("reference_overlay", "relation", "参考线、锚点与事件标记", kind="overlay", params=("host_id", "event_markers", "match", "label_collision"), required=("host_id",), rules=("references 或 event_markers 至少一种；折线宿主合并 references，OHLCV 仅接受 event_markers；宿主与 overlay 必须同锚点",)),
    S("small_multiples", "relation", "同构实体小多图", kind="container", data=("panels",), params=("chart_type", "shared_x", "shared_y", "columns", "window_options", "active_window"), required=("chart_type",), uses=("line_chart", "bar_chart", "scatter_plot")),

    S("state_ribbon", "state", "离散状态持续与切换", data=("rows", "state_map"), params=("merge_runs", "date_axis", "missing_state", "event_bands"), uses=("reference_overlay",)),
    S("state_matrix", "state", "多实体离散状态迁移", data=("entities", "dates", "cells"), params=("state_map", "align_by", "dropped_entities", "show_transition_count"), uses=("state_ribbon",), rules=("按稳定 ID 对齐；无记录不等于沉寂",)),
    S("event_timeline", "state", "稀疏事件节点与车道", data=("events",), params=("date_scale", "lane_collision", "category_map", "popover", "jump", "report_date")),
    S("event_calendar", "state", "少量近期事件卡", data=("events",), params=("sort", "max_items", "mobile_layout"), uses=("card_grid", "event_timeline")),
    S("lifecycle_swimlane", "state", "受控状态机生命周期", data=("entities", "dates", "states"), params=("transitions", "evidence_fields", "window", "currency_policy"), required=("window", "currency_policy"), uses=("state_matrix", "disclosure")),
    S("state_timeline", "state", "状态、数值与门槛复合轴", data=("states",), params=("numeric_panels", "binary_events", "align_dates", "event_bands"), uses=("state_ribbon", "bar_chart", "reference_overlay")),

    S("ohlcv_chart", "composite", "价格、均线、量能与事件", shape="any", params=("window", "price_adjustment", "moving_averages", "amount_field", "layout", "event_markers", "lazy_assets"), required=("price_adjustment",), uses=("bar_chart", "line_chart", "reference_overlay")),
    S("metric_row_board", "composite", "当前值、刻度、变化与轨迹行板", data=("rows",), params=("value_format", "progress", "delta", "history", "sort", "value_suffix", "scale", "ticks"), uses=("progress_scale", "sparkline", "status_badge")),
    S("valuation_band", "composite", "估值历史与分位带", data=("metric", "series", "windows"), params=("current", "disavow_history", "allow_line_only"), uses=("line_chart", "range_band", "reference_overlay")),
    S("credit_curve", "composite", "发行人信用期限结构", data=("issuers", "rung_map", "exclude_option"), params=("y_scale", "end_labels"), uses=("xy_line_chart", "log_line_chart")),
    S("credit_ladder", "composite", "信用档位与锚点", data=("rungs", "rung_assignment"), params=("scale", "anchor", "members"), uses=("ranked_bar", "progress_scale", "reference_overlay"), rules=("不得由渲染器自动调档",)),
    S("ordinal_position_map", "composite", "有序双轴档位定位", data=("x_stages", "y_stages", "items"), params=("objects", "moves", "completion", "unlinked_lane"), uses=("scatter_plot", "reference_overlay"), rules=("完成度缺失使用档中并明确说明",)),
    S("tracking_history", "composite", "字段级历史与来源追溯", data=("fields",), params=("value_format", "sparkline", "inline_markers", "retired_status"), uses=("data_table", "sparkline", "disclosure", "status_badge")),
    S("master_detail_explorer", "composite", "长列表筛选与详情浏览", kind="container", data=("items",), params=("filters", "sort_modes", "group_modes", "page_size", "detail_layout", "initial_select", "lazy_loader"), uses=("data_table", "card_grid", "disclosure", "ohlcv_chart"), rules=("无 JS 显示全部摘要和详情；懒加载仅接受同源 JSON 文本并保留直接链接",)),
    S("dashboard_deck", "composite", "多域晨报摘要组合", kind="container", data=("sections", "section_order"), params=("section_order", "density", "max_signals", "source_transform"), required=("section_order",), uses=("card_grid", "status_badge", "metric_grid", "stacked_bar", "event_calendar")),
)

COMPONENTS = {spec.name: spec for spec in _SPECS}
assert len(COMPONENTS) == len(_SPECS) == 42

_FAMILIES = {
    "foundation": "components_content",
    "state": "components_states",
    "composite": "components_composite",
}


def get_component_spec(name: str) -> ComponentSpec:
    try:
        return COMPONENTS[name]
    except KeyError as exc:
        raise ValueError(f"unknown component type {name!r}; available: {', '.join(COMPONENTS)}") from exc


def component_catalog() -> list[dict[str, Any]]:
    return [spec.as_dict() for spec in _SPECS]


def example_dataset(name: str) -> Any:
    """Return a copy-friendly minimal valid input for conformance tests/docs."""
    spec = get_component_spec(name)
    module_name = _FAMILIES.get(spec.family, "components_charts")
    module = __import__(f"html_report.{module_name}", fromlist=["EXAMPLES"])
    example = module.EXAMPLES[name]
    if isinstance(example, dict) and "data" in example and "component" in example:
        return example["data"]
    return example


def example_options(name: str) -> dict[str, Any]:
    spec = get_component_spec(name)
    defaults = {
        "domain": [0, 100], "base_mode": "window_start", "window": "all",
        "band_mode": "constant", "color_scale": "diverging", "chart_type": "line_chart",
        "positive_semantics": "semantic", "price_adjustment": "前复权",
        "currency_policy": "error", "host_id": "host-chart", "section_order": [],
    }
    return {key: defaults[key] for key in spec.required_params}


if __name__ == "__main__":
    print(json.dumps(component_catalog(), ensure_ascii=False, indent=2))
