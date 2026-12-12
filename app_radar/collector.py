from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Mapping, Set, Tuple

from .apple import AppleDataError, FeedResult, feed_url, fetch_chart, lookup_apps
from .config import Config
from .store import RadarStore
from .time_utils import scheduled_slot_for, utc_now


@dataclass
class CaptureSummary:
    run_id: int
    status: str = "running"
    successful_feeds: int = 0
    stale_feeds: int = 0
    failed_feeds: List[str] = field(default_factory=list)
    metadata_warnings: List[str] = field(default_factory=list)
    metadata_candidate_count: int = 0
    metadata_observation_count: int = 0


class CaptureInterrupted(RuntimeError):
    """An unexpected capture failure tied to the run that actually started."""

    def __init__(self, run_id: int, cause: Exception) -> None:
        self.run_id = run_id
        super().__init__(str(cause))


def capture_snapshot(
    config: Config,
    store: RadarStore,
    *,
    captured_at=None,
    chart_reader=fetch_chart,
    lookup=lookup_apps,
) -> CaptureSummary:
    """The offline replay injects its own clock and readers, never the live network."""
    captured_at = captured_at or utc_now()
    run_id = store.begin_run(
        captured_at,
        scheduled_slot_for(
            captured_at,
            config.timezone,
            config.snapshot_interval_hours,
        ),
    )
    try:
        return _capture_started(config, store, run_id, captured_at, chart_reader, lookup)
    except CaptureInterrupted:
        raise
    except Exception as exc:
        raise CaptureInterrupted(run_id, exc) from exc


def _capture_started(
    config: Config, store: RadarStore, run_id: int, captured_at: datetime, chart_reader, lookup
) -> CaptureSummary:
    summary = CaptureSummary(run_id=run_id)
    candidate_ids: Dict[str, Set[str]] = {market.code: set() for market in config.countries}

    jobs: Dict[object, Tuple[str, str]] = {}
    feed_results: Dict[Tuple[str, str], FeedResult] = {}
    feed_errors: Dict[Tuple[str, str], str] = {}

    # A small pool is intentional: Apple's modern total-chart endpoint becomes
    # noticeably less reliable under an eight-request burst. Keeping three
    # workers also lets the expanded 150-feed run stay bounded and comfortably
    # inside a six-hour slot without turning the expansion into a request burst.
    with ThreadPoolExecutor(
        max_workers=min(3, len(config.countries) * len(config.charts))
    ) as executor:
        for market in config.countries:
            for chart in config.charts:
                future = executor.submit(
                    chart_reader,
                    market.code,
                    chart,
                    config.fetch_limit,
                    config.request_timeout_seconds,
                )
                jobs[future] = (market.code, chart.slug)

        for future in as_completed(jobs):
            country, chart = jobs[future]
            try:
                feed_results[(country, chart)] = future.result()
            except Exception as exc:  # 每个榜单独立降级，避免一个市场让整次运行失败。
                feed_errors[(country, chart)] = str(exc)

    minimum_entries = int(
        math.ceil(config.fetch_limit * float(config.rules["minimum_feed_completeness"]))
    )
    for market in config.countries:
        for chart in config.charts:
            key = (market.code, chart.slug)
            source_url = feed_url(market.code, chart, config.fetch_limit)
            if key in feed_errors:
                message = "{}/{}: {}".format(market.code, chart.slug, feed_errors[key])
                store.insert_failed_snapshot(
                    run_id,
                    market.code,
                    chart.slug,
                    captured_at,
                    source_url,
                    feed_errors[key],
                    chart_scope=chart.scope,
                    category_id=chart.category_id,
                    category_name=chart.category_name,
                    price_type=chart.price_type,
                )
                summary.failed_feeds.append(message)
                continue

            result = feed_results[key]
            if len(result.entries) < minimum_entries:
                message = "返回 {} 条，低于有效门槛 {} 条".format(
                    len(result.entries), minimum_entries
                )
                store.insert_snapshot(
                    run_id=run_id,
                    country=market.code,
                    chart=chart.slug,
                    captured_at=captured_at,
                    source_url=result.source_url,
                    source_updated_at=result.updated_at,
                    source_hash=result.content_hash,
                    entries=result.entries,
                    is_stale=False,
                    status="error",
                    error_text=message,
                    chart_scope=chart.scope,
                    category_id=chart.category_id,
                    category_name=chart.category_name,
                    price_type=chart.price_type,
                )
                summary.failed_feeds.append("{}/{}: {}".format(market.code, chart.slug, message))
                continue

            previous = store.latest_successful_snapshot(market.code, chart.slug, before=captured_at)
            is_stale = bool(
                previous
                and previous["source_hash"] == result.content_hash
                and previous["source_updated_at"] == result.updated_at
            )
            store.insert_snapshot(
                run_id=run_id,
                country=market.code,
                chart=chart.slug,
                captured_at=captured_at,
                source_url=result.source_url,
                source_updated_at=result.updated_at,
                source_hash=result.content_hash,
                entries=result.entries,
                is_stale=is_stale,
                chart_scope=chart.scope,
                category_id=chart.category_id,
                category_name=chart.category_name,
                price_type=chart.price_type,
            )
            summary.successful_feeds += 1
            summary.stale_feeds += int(is_stale)
            if not is_stale:
                reference = store.find_reference_snapshot(
                    market.code,
                    chart.slug,
                    captured_at,
                    6,
                    float(config.rules["reference_tolerance_6h_hours"]),
                )
                if reference is not None:
                    previous = store.rankings_for_snapshot(int(reference["id"]))
                    candidate_ids[market.code].update(
                        _metadata_candidates(
                            result.entries,
                            previous,
                            int(reference["entry_count"]),
                            config,
                        )
                    )

    if config.lookup_metadata:
        for market in config.countries:
            app_ids = sorted(candidate_ids[market.code])
            summary.metadata_candidate_count += len(app_ids)
            if not app_ids:
                continue
            try:
                batch_warnings: List[str] = []
                observations = lookup(
                    market.code,
                    app_ids,
                    timeout=config.request_timeout_seconds,
                    warnings=batch_warnings,
                )
                store.save_metadata_observations(run_id, market.code, captured_at, observations)
                summary.metadata_observation_count += len(observations)
                summary.metadata_warnings.extend(
                    "{}: {}".format(market.code, warning) for warning in batch_warnings
                )
            except (AppleDataError, OSError, ValueError) as exc:
                summary.metadata_warnings.append("{}: {}".format(market.code, exc))

    total_feeds = len(config.countries) * len(config.charts)
    if summary.successful_feeds == total_feeds and not summary.metadata_warnings:
        summary.status = "success"
    elif summary.successful_feeds:
        summary.status = "partial"
    else:
        summary.status = "error"

    errors = summary.failed_feeds + ["metadata: " + item for item in summary.metadata_warnings]
    store.finish_run(run_id, utc_now(), summary.status, "\n".join(errors) if errors else None)
    return summary


def _metadata_candidates(
    current_entries: List[Mapping[str, object]],
    previous: Mapping[str, Mapping[str, object]],
    previous_entry_count: int,
    config: Config,
) -> Set[str]:
    """Return a conservative ranking-only superset of possible findings.

    Rating count is the shared final gate, but asking Lookup about every saved
    Top-100 row would multiply requests unnecessarily.  This cheap pass keeps
    every app that *might* later satisfy one P rule; the analyzer remains the
    sole authority for overtakes, rating gate and final severity.
    """

    candidates: Set[str] = set()
    reference_covers_result_zone = previous_entry_count >= config.result_limit
    minimum_jump = int(config.rules["rank_jump_p0_minimum"])
    widest_jump_rank = int(config.rules["rank_jump_p0_max_rank"])
    widest_new_entry_rank = int(config.rules["new_entry_p0_max_rank"])
    for row in current_entries:
        current_rank = int(row["rank"])
        if current_rank > config.result_limit:
            continue
        app_id = str(row["app_id"])
        previous_row = previous.get(app_id)
        if previous_row is None:
            if reference_covers_result_zone and current_rank <= widest_new_entry_rank:
                candidates.add(app_id)
            continue
        previous_rank = int(previous_row["rank"])
        if previous_rank > config.result_limit:
            if current_rank <= widest_new_entry_rank:
                candidates.add(app_id)
            continue
        if current_rank <= widest_jump_rank and previous_rank - current_rank >= minimum_jump:
            candidates.add(app_id)
    return candidates
