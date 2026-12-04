from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT.parent / "shared"))

import render_report_html as renderer


GEO_MD = """# 地缘日报 | 2026-08-08

## 一句话结论

今日结论。

## 战况速览

今日边际变化：

1. **事件一** 具体内容。

## 主战线

主战线正文。

## 并行战线

并行正文。

## 能源航运与市场重定价

市场正文。

## 升级阶梯与核阈值

阶梯正文。
"""

AI_MD = """# AI 工程日报 | 2026-08-08

## 一句话结论

今日结论。

## 纵轴 · 能力与技术演进

纵轴正文。

## 横轴 · 渗透率

横轴正文。

## 资本与政策

资本正文。

## 待跟踪

跟踪正文。
"""

LABELS = [("W1", "W1 局部冲突"), ("W2", "W2 直接对抗"), ("De", "De 去升级")]


def geo_watchboard():
    return {
        "as_of": "2026-08-08",
        "frame": {
            "path": "W2",
            "probabilities": {"W1": 30, "W2": 60, "De": 10},
            "escalation_rung": 6,
            "econ_war_rung": 4,
        },
        "next_nodes": [{"name": "能源节点", "date": "2026-08-10", "affects": "energy 能源"}],
    }


def geo_history():
    return [("2026-08-07", {"frame": {
        "probabilities": {"W1": 40, "W2": 45, "De": 15},
        "escalation_rung": 5,
        "econ_war_rung": 4,
    }})]


def ai_watchboard():
    return {
        "as_of": "2026-08-08",
        "frame": {
            "agent_eng_vectors": [{"id": "v-a", "vector": "矢量 A", "stage": "收敛中", "links": ["f-a"]}],
            "product_forms": [{"id": "f-a", "form": "形态 A", "penetration_stage": "早期采用"}],
        },
    }


def ai_history():
    return [
        ("2026-08-07", {"frame": {
            "agent_eng_vectors": [{"id": "v-a", "vector": "矢量 A", "stage": "实验"}],
            "product_forms": [{"id": "f-a", "form": "形态 A", "penetration_stage": "早期采用"}],
        }}),
        ("2026-08-08", ai_watchboard()),
    ]


def manifest(html):
    marker = '<script id="component-manifest" type="application/json">'
    if marker not in html:
        return {"components": []}
    return json.loads(html.split(marker, 1)[1].split("</script>", 1)[0])


def figure_ids(html):
    return [item["id"] for item in manifest(html)["components"] if item.get("kind") != "decoration"]


class NewsRenderPlanIntegrationTests(unittest.TestCase):
    def build(self, profile, markdown, watchboard=None, history=None):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / f"{profile}_2026-08-08.md"
            source.write_text(markdown, encoding="utf-8")
            watchboard_path = None
            if watchboard is not None:
                watchboard_path = root / "watchboard.json"
                watchboard_path.write_text(json.dumps(watchboard, ensure_ascii=False), encoding="utf-8")
            args = SimpleNamespace(
                input=str(source), output=str(root / "report.html"),
                config=str(ROOT / "config" / "report_profiles.yaml"), profile=profile,
                title=None, theme="default", watchboard=str(watchboard_path) if watchboard_path else None,
                history_days=16,
            )
            with patch.object(renderer, "load_state_history", return_value=history or []):
                job = renderer.build_job(args)
                html = job.builder.render(job.markdown_text)
            return job, html

    def test_geo_full_report_uses_three_static_components(self) -> None:
        job, html = self.build("geopolitical_daily", GEO_MD, geo_watchboard(), geo_history())
        self.assertEqual(job.summary["path_board_figures"], 3)
        self.assertFalse(job.summary["probability_chart"])
        ids = figure_ids(html)
        self.assertEqual(ids, ["geo-path-board", "geo-rung-board", "geo-event-timeline"])
        self.assertIn("geo-key-events", html)
        self.assertLess(html.index("geo-path-board"), html.index('data-sec="overview"'))
        self.assertLess(html.index("geo-event-timeline"), html.index('data-sec="primary"'))
        self.assertNotIn("{'value':", html)
        self.assertEqual(html.count('class="rc-sparkline"'), 5)
        self.assertEqual(html.count('class="rc-metric-progress"'), 5)
        self.assertIn("+15pp", html)
        self.assertEqual(html.count("路径分支 · 战争轨迹概率"), 1)
        self.assertIn('class="rc-event-date-timeline"', html)
        self.assertIn('class="rc-event-report-line"', html)
        self.assertIn('data-date="2026-08-08"', html)
        self.assertIn('data-date="2026-08-10"', html)
        self.assertIn("W1", html)
        self.assertIn("W2", html)

    def test_geo_without_watchboard_keeps_key_event_decoration(self) -> None:
        job, html = self.build("geopolitical_daily", GEO_MD)
        self.assertEqual(job.summary["path_board_figures"], 0)
        self.assertFalse(job.summary["probability_chart"])
        self.assertIn("geo-key-events", html)
        self.assertEqual(figure_ids(html), [])
        self.assertTrue(any(item["id"] == "geo-key-events" for item in manifest(html)["components"]))

    def test_probability_fallback_is_a_static_registered_component(self) -> None:
        board = {"frame": {"path": "W2", "probabilities": {"W1": 30, "W2": 60, "De": 10}}}
        with patch.object(renderer, "geo_components", return_value=([], {})):
            job, html = self.build("geopolitical_daily", GEO_MD, board)
        self.assertTrue(job.summary["probability_chart"])
        ids = figure_ids(html)
        self.assertEqual(ids, ["profile-probabilities"])
        self.assertIn('data-component-type="ranked_bar"', html)

    def test_ai_without_history_renders_only_position_map(self) -> None:
        job, html = self.build("ai_daily", AI_MD, ai_watchboard())
        self.assertEqual(job.summary["axis_figures"], 1)
        self.assertEqual(figure_ids(html), ["ai-ordinal-position"])
        self.assertIn("无历史可比", html)

    def test_ai_with_history_renders_map_and_migration_before_tracking(self) -> None:
        job, html = self.build("ai_daily", AI_MD, ai_watchboard(), ai_history())
        self.assertEqual(job.summary["axis_figures"], 2)
        ids = figure_ids(html)
        self.assertEqual(ids, ["ai-ordinal-position", "ai-stage-matrix"])
        self.assertLess(html.index("ai-stage-matrix"), html.index('data-sec="tracking"'))
        self.assertIn("渗透度 →", html)
        self.assertIn("能力成熟度 ↑", html)
        self.assertIn("实验 → 收敛中", html)
        self.assertIn("早期采用 / 收敛中", html)
        self.assertNotIn("days_label", html)
        self.assertNotIn("links:", html)
        self.assertNotIn("2；；", html)
        form_marker = html.split('class="rc-form-marker"', 1)[1].split("</g>", 1)[0]
        self.assertIn('x1="494.00"', form_marker)
        self.assertIn('data-from-y-score="1.5"', html)


if __name__ == "__main__":
    unittest.main()
