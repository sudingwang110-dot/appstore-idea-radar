from __future__ import annotations

import hashlib
import json
import math
import statistics
from datetime import datetime, timedelta
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from .config import Config
from .opportunity import finding_sort_key, heat_reason_codes, heat_tier_for_finding
from .store import RadarStore
from .time_utils import from_iso, parse_apple_date


def heat(rank: int, limit: int) -> float:
    """把名次转换成可比较的热度位置；越靠前，单位名次越重要。"""
    return math.log(float(limit + 1) / float(rank))


def speed(old_rank: int, new_rank: int) -> float:
    return math.log(float(old_rank) / float(new_rank))


def _signal(code: str, points: int, family: str, message: str) -> Dict[str, Any]:
    return {"code": code, "points": points, "family": family, "message": message}


def _rank(rows: Mapping[str, Mapping[str, Any]], app_id: str) -> Optional[int]:
    row = rows.get(app_id)
    return int(row["rank"]) if row is not None else None


def _active_overtakes(
    app_id: str,
    previous: Mapping[str, Mapping[str, Any]],
    current: Mapping[str, Mapping[str, Any]],
) -> Tuple[int, float]:
    if app_id not in previous or app_id not in current:
        return 0, 0.0
    old_rank = int(previous[app_id]["rank"])
    new_rank = int(current[app_id]["rank"])
    gained = max(old_rank - new_rank, 1)
    overtakes = 0
    for other_id in set(previous).intersection(current):
        if other_id == app_id:
            continue
        if int(previous[other_id]["rank"]) < old_rank and int(current[other_id]["rank"]) > new_rank:
            overtakes += 1
    return overtakes, min(1.0, overtakes / float(gained))


def _quality_check(
    current: Mapping[str, Mapping[str, Any]],
    previous: Mapping[str, Mapping[str, Any]],
    config: Config,
) -> Dict[str, Any]:
    shared = set(current).intersection(previous)
    new_count = len(set(current) - set(previous))
    turnover_ratio = new_count / float(max(config.result_limit, 1))
    shifts = [
        abs(int(current[app_id]["rank"]) - int(previous[app_id]["rank"])) for app_id in shared
    ]
    median_shift = float(statistics.median(shifts)) if shifts else None
    issues: List[str] = []
    if len(shared) < int(config.rules["data_break_minimum_shared_apps"]):
        issues.append("共同 App 只有 {} 个，疑似整榜换序或采集口径变化".format(len(shared)))
    if median_shift is not None and median_shift > float(
        config.rules["data_break_median_rank_shift"]
    ):
        issues.append("共同 App 名次变化中位数为 {:.1f}，疑似整榜异常".format(median_shift))
    if turnover_ratio > float(config.rules["data_break_turnover_ratio"]):
        issues.append("榜单换入比例为 {:.0%}，超过数据安全阈值".format(turnover_ratio))
    return {
        "shared_count": len(shared),
        "new_count": new_count,
        "turnover_ratio": turnover_ratio,
        "median_abs_rank_shift": median_shift,
        "issues": issues,
    }


def _append_context_signals(
    finding: Dict[str, Any],
    current_at: datetime,
    current_row: Mapping[str, Any],
    metadata: Optional[Mapping[str, Any]],
    config: Config,
) -> None:
    release_date = parse_apple_date(current_row["release_date"])
    if release_date:
        age_days = max(0, (current_at - release_date).days)
        finding["context"]["release_age_days"] = age_days
        if age_days <= int(config.rules["fresh_app_days"]):
            finding["signals"].append(
                _signal("FRESH_APP", 0, "context", "上架仅 {} 天，属于新品异动".format(age_days))
            )

    if metadata:
        finding["context"]["version"] = metadata["version"]
        finding["context"]["rating"] = metadata["average_user_rating"]
        finding["context"]["rating_count"] = metadata["user_rating_count"]
        finding["context"]["genre"] = metadata["primary_genre_name"]
        version_date = parse_apple_date(metadata["current_version_release_date"])
        age_days = finding["context"].get("release_age_days")
        if (
            version_date
            and age_days is not None
            and age_days >= int(config.rules["revival_app_days"])
            and (current_at - version_date).days <= int(config.rules["recent_update_days"])
        ):
            finding["signals"].append(
                _signal("OLD_APP_REVIVAL", 0, "context", "老 App 在近期更新后重新上升")
            )


def _append_rating_signal(
    finding: Dict[str, Any],
    current_meta: Optional[Mapping[str, Any]],
    previous_meta: Optional[Mapping[str, Any]],
    config: Config,
) -> None:
    if not current_meta or not previous_meta:
        return
    current_count = current_meta["user_rating_count"]
    previous_count = previous_meta["user_rating_count"]
    if current_count is None or previous_count is None:
        return
    delta = int(current_count) - int(previous_count)
    ratio = delta / float(max(int(previous_count), 1))
    qualifies = delta >= int(config.rules["rating_large_absolute"]) or (
        delta >= int(config.rules["rating_min_absolute"])
        and ratio >= float(config.rules["rating_min_ratio"])
    )
    if qualifies:
        finding["signals"].append(
            _signal(
                "RATING_VELOCITY",
                2,
                "behavior",
                "24 小时新增 {} 个评分（{:.1%}），提供榜外行为佐证".format(delta, ratio),
            )
        )
        finding["context"]["rating_delta_24h"] = delta


def _rank_event(
    current_rank: int,
    previous_rank: Optional[int],
    overtakes: int,
    active_ratio: float,
    config: Config,
    reference_depth: Optional[int] = None,
) -> Optional[Tuple[str, Dict[str, Any]]]:
    """Return the one strong rank event allowed by the current rule version."""
    if previous_rank is None or previous_rank > config.result_limit:
        if previous_rank is None:
            prior_text = "上轮未进入已采集前 {}".format(int(reference_depth or config.fetch_limit))
        else:
            prior_text = "上轮第 {} 名".format(previous_rank)
        movement_text = "本轮进入监测前 {} 的第 {} 名".format(config.result_limit, current_rank)
        if previous_rank is not None:
            movement_text += "，上升 {} 名".format(previous_rank - current_rank)
        if current_rank <= int(config.rules["new_entry_p0_max_rank"]):
            return "P0", _signal(
                "ROUND_ENTRY",
                3,
                "rank",
                "{}，{}".format(prior_text, movement_text),
            )
        return None

    ranks_gained = previous_rank - current_rank
    is_active_rise = overtakes >= int(config.rules["minimum_overtakes"]) and active_ratio >= float(
        config.rules["minimum_active_ratio"]
    )
    if not is_active_rise:
        return None
    if ranks_gained >= int(config.rules["rank_jump_p0_minimum"]) and current_rank <= int(
        config.rules["rank_jump_p0_max_rank"]
    ):
        return "P0", _signal(
            "RANK_JUMP_P0_6H",
            3,
            "rank",
            "6 小时从第 {} 名升到第 {} 名，上升 {} 名".format(
                previous_rank, current_rank, ranks_gained
            ),
        )
    return None


def _detect_reversals(
    current: Mapping[str, Mapping[str, Any]],
    six_hours: Mapping[str, Mapping[str, Any]],
    twelve_hours: Mapping[str, Mapping[str, Any]],
    config: Config,
) -> List[Dict[str, Any]]:
    limit = config.result_limit
    reversals: List[Dict[str, Any]] = []
    for app_id in set(six_hours).intersection(twelve_hours):
        rank_12 = int(twelve_hours[app_id]["rank"])
        rank_6 = int(six_hours[app_id]["rank"])
        if speed(rank_12, rank_6) < float(config.rules["reversal_min_rise_log"]):
            continue
        rank_now = int(current[app_id]["rank"]) if app_id in current else limit + 1
        denominator = heat(rank_6, limit) - heat(rank_12, limit)
        if denominator <= 0:
            continue
        retention = (heat(rank_now, limit) - heat(rank_12, limit)) / denominator
        if retention < float(config.rules["reversal_retention_threshold"]):
            row = current.get(app_id) or six_hours[app_id]
            reversals.append(
                {
                    "app_id": app_id,
                    "name": row["name"],
                    "rank_12h": rank_12,
                    "rank_6h": rank_6,
                    "current_rank": rank_now if rank_now <= limit else None,
                    "retention": retention,
                }
            )
    return sorted(reversals, key=lambda item: item["retention"])[:10]


def analyze_run(config: Config, store: RadarStore, run_id: int) -> Dict[str, Any]:
    run = store.get_run(run_id)
    if run is None:
        raise ValueError("找不到 run_id={}".format(run_id))
    current_at = from_iso(run["captured_at"])
    first_at = store.first_successful_snapshot_time()
    history_days = max(0.0, (current_at - first_at).total_seconds() / 86400) if first_at else 0.0
    findings: List[Dict[str, Any]] = []
    market_checks: List[Dict[str, Any]] = []
    reversals: List[Dict[str, Any]] = []

    for snapshot in store.snapshots_for_run(run_id):
        country = str(snapshot["country"])
        chart = str(snapshot["chart"])
        check: Dict[str, Any] = {
            "country": country,
            "chart": chart,
            "feed_key": chart,
            "chart_name": config.chart_name(chart),
            "chart_scope": str(snapshot["chart_scope"]),
            "category_id": snapshot["category_id"],
            "category_name_zh": snapshot["category_name"],
            "price_type": str(snapshot["price_type"]),
            "status": snapshot["status"],
            "is_stale": bool(snapshot["is_stale"]),
            "entry_count": int(snapshot["entry_count"]),
            "issues": [],
        }
        if snapshot["status"] != "success":
            check["issues"].append(snapshot["error_text"] or "采集失败")
            market_checks.append(check)
            continue
        if bool(snapshot["is_stale"]):
            check["status"] = "stale"
            check["issues"].append("源更新时间和内容哈希均未变化，本轮不重复判定")
            market_checks.append(check)
            continue

        current_all_rows = store.rankings_for_snapshot(int(snapshot["id"]))
        current_rows = {
            app_id: row
            for app_id, row in current_all_rows.items()
            if int(row["rank"]) <= config.result_limit
        }
        references = {
            6: store.find_reference_snapshot(
                country,
                chart,
                current_at,
                6,
                float(config.rules["reference_tolerance_6h_hours"]),
            ),
            12: store.find_reference_snapshot(
                country,
                chart,
                current_at,
                12,
                float(config.rules["reference_tolerance_12h_hours"]),
            ),
            24: store.find_reference_snapshot(
                country,
                chart,
                current_at,
                24,
                float(config.rules["reference_tolerance_24h_hours"]),
            ),
        }
        all_rows_by_window: Dict[int, Dict[str, Mapping[str, Any]]] = {
            window: store.rankings_for_snapshot(int(ref["id"])) if ref else {}
            for window, ref in references.items()
        }
        rows_by_window: Dict[int, Dict[str, Mapping[str, Any]]] = {
            window: {
                app_id: row
                for app_id, row in rows.items()
                if int(row["rank"]) <= config.result_limit
            }
            for window, rows in all_rows_by_window.items()
        }

        if references[6] is None:
            check["status"] = "warming_up"
            check["issues"].append("尚无 6 小时基线，只保存快照，不判异常")
            market_checks.append(check)
            continue

        quality = _quality_check(current_rows, rows_by_window[6], config)
        check.update(quality)
        if quality["issues"]:
            check["status"] = "data_warning"
            market_checks.append(check)
            continue

        reference_depth = int(references[6]["entry_count"])
        new_entry_eligible = reference_depth >= config.result_limit
        check["new_entry_eligible"] = new_entry_eligible
        if not new_entry_eligible:
            check["issues"].append(
                "6 小时参考仅 {} 条：本轮不判“新进监测前 {}”，已有名次的明显上涨仍正常判断".format(
                    reference_depth, config.result_limit
                )
            )

        current_meta = store.metadata_for_run(run_id, country)

        chart_reversals = _detect_reversals(
            current_rows, rows_by_window[6], rows_by_window[12], config
        )
        reversal_ids = {item["app_id"] for item in chart_reversals}
        reversals.extend(
            dict(
                item,
                country=country,
                chart=chart,
                feed_key=chart,
                chart_name=config.chart_name(chart),
                chart_scope=str(snapshot["chart_scope"]),
                category_id=snapshot["category_id"],
                category_name_zh=snapshot["category_name"],
                price_type=str(snapshot["price_type"]),
            )
            for item in chart_reversals
        )

        for app_id, row in current_rows.items():
            if app_id in reversal_ids:
                continue
            metadata = current_meta.get(app_id)
            if metadata is None or metadata["user_rating_count"] is None:
                continue
            rating_count = int(metadata["user_rating_count"])
            if rating_count < 0 or rating_count > int(config.rules["maximum_user_rating_count"]):
                continue

            current_rank = int(row["rank"])
            rank_6 = _rank(all_rows_by_window[6], app_id)
            rank_12 = _rank(all_rows_by_window[12], app_id)
            rank_24 = _rank(all_rows_by_window[24], app_id)
            # 只有上一个参考快照真正包含完整 Top 50 时，“没出现”
            # 才能被解释为“上轮不在 Top 50”。否则可能只是尾部数据缺失。
            if rank_6 is None and not new_entry_eligible:
                continue
            overtakes, active_ratio = (0, 0.0)
            if rank_6 is not None and rank_6 <= config.result_limit:
                overtakes, active_ratio = _active_overtakes(app_id, rows_by_window[6], current_rows)

            rank_event = _rank_event(
                current_rank,
                rank_6,
                overtakes,
                active_ratio,
                config,
                reference_depth=reference_depth,
            )
            if rank_event is None:
                continue
            severity, rank_signal = rank_event
            signals: List[Dict[str, Any]] = [rank_signal]
            context: Dict[str, Any] = {
                "has_6h_reference": True,
                "has_24h_reference": references[24] is not None,
                "reference_depth_6h": reference_depth,
                "reference_depth_24h": (
                    int(references[24]["entry_count"]) if references[24] is not None else None
                ),
                "entered_result_zone": rank_6 is None or rank_6 > config.result_limit,
            }
            if rank_6 is not None:
                context.update(
                    {
                        "rank_change_6h": rank_6 - current_rank,
                        "overtakes_6h": overtakes,
                        "active_ratio_6h": active_ratio,
                    }
                )

            if rank_12 is not None and rank_6 is not None:
                first_speed = speed(rank_12, rank_6)
                second_speed = speed(rank_6, current_rank)
                if (
                    first_speed > 0
                    and second_speed > first_speed
                    and first_speed + second_speed >= float(config.rules["persistent_total_log"])
                ):
                    signals.append(
                        _signal(
                            "CONTINUED_ACCELERATION",
                            2,
                            "persistence",
                            "连续两个 6 小时上涨，且第二段继续加速",
                        )
                    )

            finding: Dict[str, Any] = {
                "run_id": run_id,
                "country": country,
                "chart": chart,
                "feed_key": chart,
                "chart_name": config.chart_name(chart),
                "chart_scope": str(snapshot["chart_scope"]),
                "category_id": snapshot["category_id"],
                "category_name_zh": snapshot["category_name"],
                "price_type": str(snapshot["price_type"]),
                "app_id": app_id,
                "name": row["name"],
                "artist_name": row["artist_name"],
                "app_url": row["app_url"],
                "current_rank": current_rank,
                "rank_6h": rank_6,
                "rank_24h": rank_24,
                "severity": severity,
                "rank_priority": severity,
                "signals": signals,
                "context": context,
            }
            _append_context_signals(finding, current_at, row, metadata, config)
            previous_meta = store.metadata_near(country, app_id, current_at - timedelta(hours=24))
            _append_rating_signal(finding, metadata, previous_meta, config)
            findings.append(finding)

        market_checks.append(check)

    markets_by_app: Dict[str, Set[str]] = {}
    for finding in findings:
        markets_by_app.setdefault(finding["app_id"], set()).add(finding["country"])
    for finding in findings:
        markets = markets_by_app[finding["app_id"]]
        if len(markets) >= 2:
            finding["signals"].append(
                _signal(
                    "CROSS_MARKET_RESONANCE",
                    2,
                    "breadth",
                    "同一轮在 {} 个国家/地区触发异常：{}".format(
                        len(markets), "、".join(sorted(markets))
                    ),
                )
            )
            finding["context"]["resonant_markets"] = sorted(markets)

    for finding in findings:
        heat_tier, confirmations = heat_tier_for_finding(finding, config.rules)
        finding["heat_tier"] = heat_tier
        finding["heat_reason_codes"] = list(
            heat_reason_codes(str(finding["rank_priority"]), confirmations)
        )
        finding["context"]["rank_priority"] = finding["rank_priority"]
        finding["context"]["heat_tier"] = heat_tier
        finding["context"]["heat_confirmations"] = list(confirmations)
        finding["context"]["heat_reason_codes"] = list(finding["heat_reason_codes"])

    findings.sort(key=finding_sort_key)
    rules_config_hash = hashlib.sha256(
        json.dumps(config.rules, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "run_id": run_id,
        "rule_version": config.rule_version,
        "rules_config_hash": rules_config_hash,
        "captured_at": run["captured_at"],
        "run_status": run["status"],
        "history_days": history_days,
        "findings": findings,
        "market_checks": market_checks,
        "reversals": reversals,
    }
