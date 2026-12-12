"""Keep raw observations and rejected candidates outside the shareable site."""

from __future__ import annotations

import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

from .anomaly import analyze_run
from .collector import capture_snapshot
from .opportunity import final_priority, finding_sort_key
from .research import Unavailable


def save(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as f:
        f.write(text)
    Path(f.name).replace(path)


def archive(path, data):
    save(path, json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n")


def analyze(config, store, report, reviewer=None, max_ai=None):
    rows = report["findings"]
    metadata = {
        c: store.metadata_for_run(report["run_id"], c) for c in {r["country"] for r in rows}
    }
    for row in rows:
        row["country_name"] = config.country_name(row["country"])
    groups = {}
    for row in sorted(rows, key=finding_sort_key):
        groups.setdefault(row["app_id"], []).append(row)
    apps = []
    for position, (key, group) in enumerate(groups.items()):
        main = group[0]
        details = metadata[main["country"]][key]
        facts = {
            "app_id": key,
            "name": main["name"],
            "developer": main["artist_name"],
            "description": (details["description"] or "")[:6000],
            "rankings": [
                {k: r[k] for k in ("country", "chart_name", "rank_6h", "current_rank")}
                for r in group
            ],
        }
        item = dict(
            facts,
            signals=group,
            heat_tier=min(row["heat_tier"] for row in group),
            severity="WATCH",
            assessment=None,
        )
        if reviewer and (max_ai is None or position < max_ai):
            try:
                assessment = reviewer(facts)
                item["assessment"] = assessment
                item["severity"] = final_priority(item["heat_tier"], assessment["route"])
            except Unavailable as error:
                print(f"{key} 本轮暂存待分析。{error}", file=sys.stderr)
        apps.append(item)
    apps.sort(key=lambda a: finding_sort_key(dict(a["signals"][0], severity=a["severity"])))
    return apps


def private_notes(apps):
    """Plain text makes the no-AI workflow useful without publishing unreviewed data."""
    lines = ["本机候选清单 · 内部使用", "榜位变化仅供研究。", ""]
    for app in apps:
        lines.append(f"[{app['severity']}] {app['name']}　{app['developer'] or ''}")
        for row in app["signals"]:
            lines.append(
                f"{row['country_name']} / {row['chart_name']}　{row['signals'][0]['message']}"
            )
        lines.append(app["description"] or "暂无官方介绍")
        lines.append("")
    if not apps:
        lines.append("本轮没有候选。")
    return "\n".join(lines)


def run(cfg, store, *, reviewer=None, max_ai=None, demo=False, **capture_args):
    from .report import render

    capture = capture_snapshot(cfg, store, **capture_args)
    key = capture.run_id
    try:
        report = analyze_run(cfg, store, key)
        apps = analyze(cfg, store, report, reviewer, max_ai)
        checks = Counter(c["status"] for c in report["market_checks"])
        summary = dict(
            run_id=key,
            at=report["captured_at"],
            version=cfg.rule_version,
            demo=demo,
            feeds=len(report["market_checks"]),
            valid=checks["success"],
            feed_states=dict(checks),
            status=capture.status,
            candidates=len(apps),
            counts=dict(Counter(a["severity"] for a in apps)),
            problems=len(capture.metadata_warnings),
        )
        private = cfg.root / "private" / f"run-{key}"
        archive(
            private / "report.json",
            dict(report, apps=apps, summary=summary, warnings=capture.metadata_warnings),
        )
        save(private / "candidates.txt", private_notes(apps))
        archive(private / "summary.json", summary)
        history = [
            json.loads(p.read_text(encoding="utf-8"))
            for p in private.parent.glob("run-*/summary.json")
        ]
        history.sort(key=lambda x: x["run_id"], reverse=True)
        public = [a for a in apps if a["severity"] in {"P0", "P1"}]
        render(cfg.reports_dir, history, summary, public)
        store.finish_analysis(
            key,
            "success",
            report_path=f"run-{key}/report.json",
            rule_version=cfg.rule_version,
            rules_config_hash=report["rules_config_hash"],
            valid_comparison_count=summary["valid"],
        )
        return summary
    except Exception:
        store.finish_analysis(key, "error", error_text="分析或报告写入失败")
        raise
