"""Two deterministic ranking snapshots. No HTTP, CLI, account or production data."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .apple import FeedResult
from .config import PROJECT, load_config
from .research import decision
from .store import RadarStore


class Fixture:
    def __init__(self):
        items = json.loads((PROJECT / "examples" / "ideas.json").read_text(encoding="utf-8"))
        self.items = {item["id"]: item for item in items}

    def chart(self, step, country, chart, limit, timeout):
        rows = [
            {"app_id": str(800000 + n), "rank": n, "name": f"样本 {n}"} for n in range(1, limit + 1)
        ]
        for item in self.items.values():
            for market, previous, current in item["markets"]:
                if country != market:
                    continue
                rank = current if step else previous
                rows[rank - 1] = dict(
                    app_id=item["id"], rank=rank, name=item["name"], artist_name="示例工作室"
                )
        return FeedResult("demo", str(step), sha256(json.dumps(rows).encode()).hexdigest(), rows)

    def lookup(self, country, app_ids, **kwargs):
        return [
            dict(app_id=key, user_rating_count=72, description=self.items[key]["description"])
            for key in app_ids
            if key in self.items
        ]

    def review(self, facts):
        item = self.items[facts["app_id"]]
        route = item["route"]
        data = dict(
            route=route,
            whole_app_result="pass" if route == "whole" else "fail",
            feature_result="pass" if route == "feature" else "fail",
            opportunity_result="fail" if route == "reject" else "pass",
            risk_notes_zh_cn=[item.get("risk", "")],
            sources=[],
            queries=[],
        )
        mapping = {
            "decision_summary": "reason",
            "target_user": "user",
            "usage_scene": "scene",
            "feature_name": "tool",
            "delivery_advantage": "advantage",
            "differentiation": "difference",
            "input": "input",
            "process": "process",
            "output": "output",
            "demand_evidence": "description",
        }
        data.update({k + "_zh_cn": item.get(v, "") for k, v in mapping.items()})
        return decision(data, demo=True)


def replay(output=None):
    from functools import partial

    from .pipeline import run

    fixtures = Fixture()
    cfg = load_config(output=output or PROJECT / "output" / "demo")
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with TemporaryDirectory() as temp:
        cfg = replace(
            cfg,
            database_path=Path(temp) / "sample.sqlite3",
            countries=[m for m in cfg.countries if m.code in {"jp", "sg"}],
            charts=[c for c in cfg.charts if c.slug == "category-6002-top-paid"],
        )
        with RadarStore(cfg.database_path) as store:
            for step in (0, 1):
                result = run(
                    cfg,
                    store,
                    reviewer=fixtures.review,
                    demo=True,
                    captured_at=base + timedelta(hours=step * 6),
                    chart_reader=partial(fixtures.chart, step),
                    lookup=fixtures.lookup,
                )
    return result
