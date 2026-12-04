from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT.parent / "shared"))

from html_report import RenderPlan
from news_component_plan import (
    ai_components,
    geo_components,
    key_events_component,
    markdown_components,
    probability_component,
)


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


class GeoComponentPlanTests(unittest.TestCase):
    def test_full_geo_board_has_three_independent_components(self) -> None:
        components, datasets = geo_components(geo_watchboard(), geo_history(), LABELS, "2026-08-08")
        self.assertEqual([item["type"] for item in components], [
            "metric_row_board", "metric_row_board", "event_timeline",
        ])
        self.assertEqual(len(datasets["geo-path-rows"]["rows"]), 3)
        w2 = datasets["geo-path-rows"]["rows"][1]
        self.assertEqual(w2["id"], "W2")
        self.assertEqual(w2["delta"]["value"], 15)
        self.assertEqual(len(w2["history"]), 2)
        self.assertEqual(components[-1]["anchor"]["placement"], "before")
        self.assertEqual(components[-1]["anchor"]["section"], "primary")
        RenderPlan(components=components, datasets=datasets)

    def test_geo_without_history_keeps_snapshot_and_explicit_missing_delta(self) -> None:
        components, datasets = geo_components(geo_watchboard(), [], LABELS, "2026-08-08")
        self.assertEqual(len(components), 3)
        self.assertIsNone(datasets["geo-path-rows"]["rows"][0]["delta"]["value"])
        self.assertIn("无上一期可比", components[0]["caption"])

    def test_invalid_nodes_are_skipped_without_dropping_other_figures(self) -> None:
        board = geo_watchboard()
        board["next_nodes"] = [{"name": "坏日期", "date": "not-a-date"}]
        components, _ = geo_components(board, [], LABELS, "2026-08-08")
        self.assertEqual(len(components), 2)
        self.assertTrue(all(item["type"] == "metric_row_board" for item in components))


class AiComponentPlanTests(unittest.TestCase):
    def test_map_preserves_stage_completion_and_links_without_history(self) -> None:
        components, datasets = ai_components(ai_watchboard(), [])
        self.assertEqual(len(components), 1)
        self.assertEqual(components[0]["type"], "ordinal_position_map")
        data = datasets["ai-position-map"]
        self.assertEqual(data["items"][0]["x_stage"], 2)
        self.assertEqual(data["items"][0]["y_score"], 2.5)
        self.assertFalse(data["items"][0]["unlinked"])
        self.assertEqual(data["forms"][0]["score"], 2.5)
        RenderPlan(components=components, datasets=datasets)

    def test_history_produces_vertical_move_and_silent_drop_matrix(self) -> None:
        history = [
            ("2026-08-06", {"frame": {
                "agent_eng_vectors": [{"id": "v-a", "vector": "矢量 A", "stage": "实验"}],
                "product_forms": [{"id": "f-a", "form": "形态 A", "penetration_stage": "早期采用"}],
            }}),
            ("2026-08-07", {"frame": {
                "agent_eng_vectors": [{"id": "v-a", "vector": "矢量 A", "stage": "收敛中"}],
                "product_forms": [],
            }}),
            ("2026-08-08", {"frame": {
                "agent_eng_vectors": [{"id": "v-a", "vector": "矢量 A", "stage": "收敛中"}],
                "product_forms": [],
            }}),
        ]
        components, datasets = ai_components(ai_watchboard(), history)
        self.assertEqual([item["type"] for item in components], ["ordinal_position_map", "state_matrix"])
        move = datasets["ai-position-map"]["moves"][0]
        self.assertEqual(move["from_score"], 1.5)
        matrix = datasets["ai-state-matrix"]
        self.assertTrue(any(cell["state"] == "gone" for cell in matrix["cells"]))
        self.assertIn("没结算就从 frame 里消失", components[1]["caption"])
        RenderPlan(components=components, datasets=datasets)


class CommonComponentPlanTests(unittest.TestCase):
    def test_probability_uses_complete_path_keys(self) -> None:
        component, datasets = probability_component({
            "path": "W2",
            "probabilities": {"W1": 30, "W2": 60, "De": 10},
            "labels": [{"key": key, "label": label} for key, label in LABELS],
        })
        self.assertEqual([row["id"] for row in datasets["news-probabilities"]["rows"]], ["W1", "W2", "De"])
        self.assertEqual(component["options"]["active_key"], "W2")
        RenderPlan(components=[component], datasets=datasets)

    def test_markdown_decorations_share_the_same_plan(self) -> None:
        components = markdown_components([("^W2$", "pill neg")]) + [key_events_component()]
        plan = RenderPlan(components=components, datasets={})
        self.assertEqual(plan.canonical_json().count("news-summary-hero"), 1)


if __name__ == "__main__":
    unittest.main()
