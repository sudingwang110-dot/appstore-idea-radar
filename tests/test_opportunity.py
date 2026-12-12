from __future__ import annotations

import unittest

from app_radar.opportunity import (
    final_priority,
    finding_sort_key,
    heat_tier_for_finding,
    normalize_assessment,
)


class OpportunityRuleTests(unittest.TestCase):
    def finding(self, rank_priority: str, *, family: str | None = None):
        signals = [{"family": "rank"}]
        if family:
            signals.append({"family": family})
        return {
            "app_id": "one",
            "rank_priority": rank_priority,
            "severity": rank_priority,
            "chart_scope": "overall",
            "price_type": "free",
            "current_rank": 10,
            "rank_6h": 30,
            "signals": signals,
            "context": {"rating_count": 50},
        }

    def test_heat_matrix_uses_explicit_confirmation_families(self) -> None:
        rules = {}
        self.assertEqual(heat_tier_for_finding(self.finding("P0"), rules)[0], "B")
        self.assertEqual(
            heat_tier_for_finding(self.finding("P0", family="persistence"), rules)[0],
            "A",
        )
        self.assertEqual(heat_tier_for_finding(self.finding("P1"), rules)[0], "B")
        self.assertEqual(
            heat_tier_for_finding(self.finding("P1", family="breadth"), rules)[0],
            "B",
        )

    def test_low_rating_paid_category_uses_merged_b_tier(self) -> None:
        finding = self.finding("P0")
        finding.update({"chart_scope": "category", "price_type": "paid"})
        finding["context"]["rating_count"] = 10
        self.assertEqual(
            heat_tier_for_finding(finding, {})[0],
            "B",
        )

    def test_final_matrix_has_no_numeric_score(self) -> None:
        self.assertEqual(final_priority("A", "whole"), "P0")
        self.assertEqual(final_priority("A", "feature"), "P0")
        self.assertEqual(final_priority("B", "whole"), "P1")
        self.assertEqual(final_priority("C", "feature"), "WATCH")
        self.assertEqual(final_priority("A", "review"), "WATCH")
        self.assertEqual(final_priority("A", "reject"), "REJECT")

    def test_malformed_assessment_fails_closed_to_review(self) -> None:
        result = normalize_assessment({"route": "unexpected", "reason_codes": []})
        self.assertEqual(result["route"], "review")
        self.assertEqual(result["route_code"], "W")
        self.assertIn("X09", result["reason_codes"])

    def test_inconsistent_or_incomplete_model_route_fails_closed(self) -> None:
        inconsistent = normalize_assessment(
            {
                "route": "whole",
                "whole_app_result": "fail",
                "feature_result": "unclear",
                "reason_codes": ["S01"],
                "input_zh_cn": "照片",
                "process_zh_cn": "识别",
                "output_zh_cn": "结果",
            }
        )
        self.assertEqual(inconsistent["route"], "review")
        self.assertNotIn("S01", inconsistent["reason_codes"])
        self.assertIn("X09", inconsistent["reason_codes"])

        incomplete = normalize_assessment(
            {
                "route": "feature",
                "whole_app_result": "fail",
                "feature_result": "pass",
                "reason_codes": ["F01"],
                "feature_name_zh_cn": "文件转换",
                "target_user_zh_cn": "办公用户",
                "usage_scene_zh_cn": "临时转换文件",
                "input_zh_cn": "文件",
                "process_zh_cn": "格式转换",
                "output_zh_cn": None,
            }
        )
        self.assertEqual(incomplete["route"], "review")
        self.assertNotIn("F01", incomplete["reason_codes"])
        self.assertIn("X07", incomplete["reason_codes"])

    def test_complete_feature_route_remains_eligible(self) -> None:
        result = normalize_assessment(
            {
                "route": "feature",
                "whole_app_result": "fail",
                "feature_result": "pass",
                "reason_codes": [],
                "feature_name_zh_cn": "文件转换",
                "target_user_zh_cn": "办公用户",
                "usage_scene_zh_cn": "临时转换文件",
                "input_zh_cn": "文件",
                "process_zh_cn": "格式转换",
                "output_zh_cn": "转换后的文件",
            }
        )
        self.assertEqual(result["route"], "feature")
        self.assertEqual(result["route_code"], "F")
        self.assertIn("F01", result["reason_codes"])

    def test_completed_research_requires_product_opportunity_not_only_buildability(self) -> None:
        result = normalize_assessment(
            {
                "route": "whole",
                "whole_app_result": "pass",
                "feature_result": "unclear",
                "reason_codes": ["S01"],
                "target_user_zh_cn": "办公用户",
                "usage_scene_zh_cn": "临时整理资料",
                "input_zh_cn": "文件",
                "process_zh_cn": "云端归类",
                "output_zh_cn": "清单",
                "opportunity_result": "unclear",
                "research_completed": True,
                "research_source_count": 2,
                "research_source_kinds": ["developer_official", "independent"],
                "minimum_research_sources": 2,
            }
        )
        self.assertEqual(result["route"], "reject")
        self.assertEqual(final_priority("A", result["route"]), "REJECT")
        self.assertIn("X12", result["reason_codes"])
        self.assertIn("X13", result["reason_codes"])
        self.assertIn("X14", result["reason_codes"])
        self.assertNotIn("S01", result["reason_codes"])

    def test_completed_search_that_is_still_unclear_is_directly_rejected(self) -> None:
        result = normalize_assessment(
            {
                "route": "review",
                "whole_app_result": "unclear",
                "feature_result": "unclear",
                "reason_codes": [],
                "opportunity_result": "unclear",
                "research_completed": True,
                "research_source_count": 2,
                "research_source_kinds": ["developer_official", "user_discussion"],
                "minimum_research_sources": 2,
            }
        )
        self.assertEqual(result["route"], "reject")
        self.assertEqual(result["route_code"], "X")
        self.assertIn("X11", result["reason_codes"])

    def test_completed_research_without_enough_sources_keeps_product_pass(self) -> None:
        result = normalize_assessment(
            {
                "route": "feature",
                "whole_app_result": "fail",
                "feature_result": "pass",
                "reason_codes": ["F01"],
                "feature_name_zh_cn": "文件转换",
                "target_user_zh_cn": "办公用户",
                "usage_scene_zh_cn": "临时转换文件",
                "input_zh_cn": "文件",
                "process_zh_cn": "格式转换",
                "output_zh_cn": "转换后的文件",
                "opportunity_result": "pass",
                "demand_evidence_zh_cn": "用户有临时转换需求。",
                "delivery_advantage_zh_cn": "网页打开即可转换并下载结果。",
                "differentiation_zh_cn": "结合微信文件分享。",
                "research_completed": True,
                "research_source_count": 1,
                "minimum_research_sources": 2,
            }
        )
        self.assertEqual(result["route"], "feature")
        self.assertEqual(result["evidence_mode"], "no_external_sources")
        self.assertIn("E02", result["reason_codes"])
        self.assertNotIn("X15", result["reason_codes"])

    def test_completed_research_with_both_gates_passes(self) -> None:
        result = normalize_assessment(
            {
                "route": "feature",
                "whole_app_result": "fail",
                "feature_result": "pass",
                "reason_codes": [],
                "feature_name_zh_cn": "文件转换",
                "target_user_zh_cn": "办公用户",
                "usage_scene_zh_cn": "临时转换文件",
                "input_zh_cn": "文件",
                "process_zh_cn": "格式转换",
                "output_zh_cn": "转换后的文件",
                "opportunity_result": "pass",
                "demand_evidence_zh_cn": "用户有临时转换需求。",
                "delivery_advantage_zh_cn": "网站或小程序打开即可使用和分享结果。",
                "differentiation_zh_cn": "针对中文办公文件提供轻量转换。",
                "research_completed": True,
                "research_source_count": 2,
                "research_source_kinds": ["developer_official", "user_discussion"],
                "minimum_research_sources": 2,
            }
        )
        self.assertEqual(result["route"], "feature")
        self.assertIn("F01", result["reason_codes"])
        self.assertIn("O01", result["reason_codes"])
        self.assertEqual(
            result["delivery_advantage_zh_cn"],
            "网站或小程序打开即可使用和分享结果。",
        )

    def test_sort_uses_rank_then_gain_instead_of_score(self) -> None:
        first = self.finding("P0")
        first.update({"severity": "P0", "current_rank": 8, "rank_6h": 20, "score": 1})
        second = self.finding("P0")
        second.update({"severity": "P0", "current_rank": 9, "rank_6h": 50, "score": 99})
        self.assertLess(finding_sort_key(first), finding_sort_key(second))
