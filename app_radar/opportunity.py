from __future__ import annotations

from typing import Any, Dict, Mapping, Sequence, Tuple

HEAT_ORDER = {"A": 0, "B": 1, "C": 2}
ROUTE_ORDER = {"whole": 0, "feature": 1, "review": 2, "reject": 3}
FINAL_PRIORITY_ORDER = {"P0": 0, "P1": 1, "WATCH": 2, "REJECT": 3}

ROUTE_CODES = {
    "whole": "S",
    "feature": "F",
    "review": "W",
    "reject": "X",
}

ALLOWED_REASON_CODES = {
    "S01",
    "F01",
    "H01",
    "H02",
    "H03",
    "H04",
    "X01",
    "X02",
    "X03",
    "X04",
    "X05",
    "X06",
    "X07",
    "X08",
    "X09",
    "X10",
    "X11",
    "X12",
    "X13",
    "X14",
    "X15",
    "O01",
    "E01",
    "E02",
    "E03",
}

CONFIRMATION_FAMILIES = {"persistence", "breadth", "behavior"}


def confirmation_families(finding: Mapping[str, Any]) -> Tuple[str, ...]:
    families = {
        str(signal.get("family"))
        for signal in finding.get("signals", [])
        if str(signal.get("family")) in CONFIRMATION_FAMILIES
    }
    return tuple(sorted(families))


def heat_tier_for_finding(
    finding: Mapping[str, Any], rules: Mapping[str, Any]
) -> Tuple[str, Tuple[str, ...]]:
    """Map the rank event and explicit confirmations to A/B without scoring.

    ``C`` remains valid for frozen historical reports, but new runs merge the
    former weak-signal tier into B.
    """
    rank_priority = str(finding.get("rank_priority") or finding.get("severity") or "P1").upper()
    confirmations = confirmation_families(finding)
    if rank_priority == "P0":
        tier = "A" if confirmations else "B"
    else:
        tier = "B"
    return tier, confirmations


def heat_reason_codes(rank_priority: str, confirmations: Sequence[str]) -> Tuple[str, ...]:
    codes = ["H01"] if str(rank_priority).upper() == "P0" else []
    mapping = {"persistence": "H02", "breadth": "H03", "behavior": "H04"}
    codes.extend(mapping[item] for item in confirmations if item in mapping)
    return tuple(codes)


def normalize_assessment(value: Any) -> Dict[str, Any]:
    """Return one safe decision record with technical and product gates.

    Product completeness and evidence availability are deliberately separate.
    A completed Codex judgment may pass from frozen App Store facts even when
    external search finds nothing useful or fails technically; the evidence
    mode remains visible so readers know how strong that judgment is.
    """
    if hasattr(value, "model_dump"):
        value = value.model_dump()
    source = dict(value) if isinstance(value, Mapping) else {}
    route = str(source.get("route") or "review").lower()
    if route not in ROUTE_CODES:
        route = "review"
    reason_codes = [
        str(item).upper()
        for item in source.get("reason_codes", [])
        if str(item).upper() in ALLOWED_REASON_CODES
    ]
    whole_result = str(source.get("whole_app_result") or "unclear")
    feature_result = str(source.get("feature_result") or "unclear")
    if whole_result not in {"pass", "fail", "unclear"}:
        whole_result = "unclear"
    if feature_result not in {"pass", "fail", "unclear"}:
        feature_result = "unclear"
    research_completed = bool(source.get("research_completed"))
    assessment_completed = bool(source.get("assessment_completed", research_completed))
    try:
        research_source_count = max(0, int(source.get("research_source_count") or 0))
    except (TypeError, ValueError):
        research_source_count = 0
    try:
        minimum_research_sources = max(1, int(source.get("minimum_research_sources") or 2))
    except (TypeError, ValueError):
        minimum_research_sources = 2
    opportunity_result = str(source.get("opportunity_result") or "unclear")
    if opportunity_result not in {"pass", "fail", "unclear"}:
        opportunity_result = "unclear"
    research_source_kinds = {
        str(item)
        for item in source.get("research_source_kinds", [])
        if str(item) in {"developer_official", "independent", "user_discussion"}
    }
    evidence_mode = str(source.get("evidence_mode") or "").strip().lower()
    if evidence_mode not in {"external_sources", "no_external_sources", "search_failed"}:
        if not research_completed:
            evidence_mode = "search_failed"
        elif (
            research_source_count >= minimum_research_sources
            and "developer_official" in research_source_kinds
            and research_source_kinds & {"independent", "user_discussion"}
        ):
            evidence_mode = "external_sources"
        else:
            evidence_mode = "no_external_sources"
    loop_complete = all(source.get(key) for key in ("input_zh_cn", "process_zh_cn", "output_zh_cn"))
    route_consistent = (
        (route == "whole" and whole_result == "pass")
        or (
            route == "feature"
            and whole_result == "fail"
            and feature_result == "pass"
            and source.get("feature_name_zh_cn")
            and source.get("target_user_zh_cn")
            and source.get("usage_scene_zh_cn")
        )
        or (route == "review")
        or (route == "reject")
    )
    if not route_consistent:
        route = "reject" if assessment_completed else "review"
        reason_codes.append("X09")
    if route in {"whole", "feature"} and not loop_complete:
        route = "reject" if assessment_completed else "review"
        reason_codes.append("X07")

    # A completed judgment must still clear the product-value gate. External
    # source scarcity changes the evidence label, not the route by itself.
    if assessment_completed:
        if route == "review":
            route = "reject"
            reason_codes.append("X11")
        if route in {"whole", "feature"}:
            delivery_advantage = str(
                source.get("delivery_advantage_zh_cn")
                or source.get("mini_program_advantage_zh_cn")
                or ""
            ).strip()
            product_fields = {
                "demand_evidence_zh_cn": "X12",
                "differentiation_zh_cn": "X14",
            }
            for key, code in product_fields.items():
                if not str(source.get(key) or "").strip():
                    route = "reject"
                    reason_codes.append(code)
            if not delivery_advantage:
                route = "reject"
                reason_codes.append("X13")
            if opportunity_result != "pass":
                route = "reject"
                if not any(code in reason_codes for code in {"X12", "X13", "X14"}):
                    reason_codes.append("X12")

    # Positive codes are derived from the validated route, never trusted from
    # an inconsistent model response.
    reason_codes = [
        item for item in reason_codes if item not in {"S01", "F01", "O01", "E01", "E02", "E03"}
    ]
    if route == "whole":
        reason_codes = [item for item in reason_codes if item != "X15"]
        reason_codes.insert(0, "S01")
        if assessment_completed:
            reason_codes.insert(1, "O01")
    elif route == "feature":
        reason_codes = [item for item in reason_codes if item != "X15"]
        reason_codes.insert(0, "F01")
        if assessment_completed:
            reason_codes.insert(1, "O01")
    elif not reason_codes:
        reason_codes.append("X09")
    if assessment_completed:
        evidence_code = {
            "external_sources": "E01",
            "no_external_sources": "E02",
            "search_failed": "E03",
        }[evidence_mode]
        reason_codes.append(evidence_code)
    result = {
        "route": route,
        "route_code": ROUTE_CODES[route],
        "whole_app_result": whole_result,
        "feature_result": feature_result,
        "reason_codes": list(dict.fromkeys(reason_codes)),
        "decision_summary_zh_cn": str(
            source.get("decision_summary_zh_cn") or "研究任务未完成，暂存内部等待重试"
        ),
        "feature_name_zh_cn": source.get("feature_name_zh_cn"),
        "target_user_zh_cn": source.get("target_user_zh_cn"),
        "usage_scene_zh_cn": source.get("usage_scene_zh_cn"),
        "input_zh_cn": source.get("input_zh_cn"),
        "process_zh_cn": source.get("process_zh_cn"),
        "output_zh_cn": source.get("output_zh_cn"),
        "opportunity_result": opportunity_result,
        "demand_evidence_zh_cn": source.get("demand_evidence_zh_cn"),
        "delivery_advantage_zh_cn": source.get("delivery_advantage_zh_cn")
        or source.get("mini_program_advantage_zh_cn"),
        "mini_program_advantage_zh_cn": source.get("mini_program_advantage_zh_cn"),
        "differentiation_zh_cn": source.get("differentiation_zh_cn"),
        "risk_notes_zh_cn": [
            str(item) for item in source.get("risk_notes_zh_cn", []) if str(item).strip()
        ][:10],
        "research_completed": research_completed,
        "assessment_completed": assessment_completed,
        "evidence_mode": evidence_mode,
        "research_source_count": research_source_count,
        "research_source_kinds": sorted(research_source_kinds),
    }
    return result


def final_priority(heat_tier: str, route: str) -> str:
    route_value = str(route).lower()
    if route_value == "reject":
        return "REJECT"
    if route_value == "review":
        return "WATCH"
    if route_value not in {"whole", "feature"}:
        return "WATCH"
    if heat_tier == "A":
        return "P0"
    if heat_tier == "B":
        return "P1"
    return "WATCH"


def finding_sort_key(finding: Mapping[str, Any]) -> Tuple[Any, ...]:
    """Fixed, explainable order from the rule contract; no score participates."""
    current_rank = int(finding.get("current_rank") or 999)
    rank_6h = finding.get("rank_6h")
    gain_6h = int(rank_6h) - current_rank if rank_6h is not None else 0
    persistence = sum(
        1 for signal in finding.get("signals", []) if signal.get("family") == "persistence"
    )
    markets = len((finding.get("context") or {}).get("resonant_markets") or [])
    rating_growth = int((finding.get("context") or {}).get("rating_delta_24h") or 0)
    return (
        FINAL_PRIORITY_ORDER.get(str(finding.get("severity")), 99),
        current_rank,
        -gain_6h,
        -persistence,
        -markets,
        -rating_growth,
        str(finding.get("app_id") or ""),
    )
