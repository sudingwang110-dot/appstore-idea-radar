from __future__ import annotations

import json
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app_radar.apple import AppleDataError, _modern_entries, feed_url
from app_radar.config import load_config
from app_radar.demo import Fixture, replay
from app_radar.pipeline import run
from app_radar.report import movement
from app_radar.research import Unavailable, decision, research, safe_url
from app_radar.store import RadarStore


class RadarTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.site = self.root / "site"
        cfg = load_config(output=self.root)
        self.cfg = replace(
            cfg,
            countries=[m for m in cfg.countries if m.code == "sg"],
            charts=[cfg.chart_for("category-6002-top-paid")],
        )
        self.fixture = Fixture()
        self.db = RadarStore(cfg.database_path)
        self.addCleanup(self.db.close)
        self.now = datetime(2026, 1, 2, tzinfo=timezone.utc)

    def step(self, n, **options):
        kwargs = dict(
            captured_at=self.now + timedelta(hours=n * 6),
            chart_reader=partial(self.fixture.chart, n),
            lookup=self.fixture.lookup,
        )
        kwargs.update(options)
        return run(self.cfg, self.db, **kwargs)

    def test_distinct_feeds(self):
        cfg = load_config()
        urls = {feed_url(m.code, c, cfg.fetch_limit) for c in cfg.charts for m in cfg.countries}
        self.assertEqual(len(urls), 150)
        self.assertTrue(
            all(
                url.startswith(
                    ("https://rss.marketingtools.apple.com/", "https://itunes.apple.com/")
                )
                for url in urls
            )
        )

    def test_duplicate_apps(self):
        with self.assertRaises(AppleDataError):
            _modern_entries({"results": [{"id": "1", "name": "a"}] * 2})

    def test_replay_is_offline_and_public_output_is_filtered(self):
        with (
            patch("urllib.request.urlopen", side_effect=AssertionError("HTTP")),
            patch("subprocess.Popen", side_effect=AssertionError("subprocess")),
        ):
            s = replay(self.root)
            self.assertEqual(s["counts"], {"P0": 1, "P1": 2, "REJECT": 1})
            home = (self.site / "index.html").read_bytes()
            self.assertEqual(s, replay(self.root))
            self.assertEqual(home, (self.site / "index.html").read_bytes())
        self.assertIn("模拟数据", home.decode())
        self.assertIn("第一份榜单快照", (self.site / "run-1.html").read_text())
        self.assertEqual(len(list(self.site.glob("idea-*.html"))), 3)
        for page in self.site.glob("*"):
            self.assertNotIn("随身测绘传感器", page.read_text())
            self.assertNotIn(str(self.root), page.read_text())
        detail = (self.site / "idea-2-1.html").read_text()
        self.assertIn("新加坡", detail)
        self.assertIn("日本", detail)

    def test_snapshot_without_ai_retains_private_candidates(self):
        self.assertEqual(self.step(0)["valid"], 0)
        s = self.step(1)
        self.assertEqual(s["counts"], {"WATCH": 3})
        self.assertIn("行李分装本", (self.root / "private/run-2/candidates.txt").read_text())
        self.assertNotIn("行李分装本", (self.site / "index.html").read_text())

    def test_no_cross_market_baseline(self):
        self.step(0)
        self.cfg = replace(
            self.cfg, countries=[m for m in load_config().countries if m.code == "jp"]
        )
        self.assertEqual(self.step(1)["feed_states"], {"warming_up": 1})

    def test_repeated_feed_is_stale(self):
        self.step(0)
        result = self.step(1, chart_reader=partial(self.fixture.chart, 0))
        self.assertEqual(result["feed_states"], {"stale": 1})

    def test_error_does_not_delete_archives(self):
        self.step(0)
        path = self.site / "run-1.html"
        original = path.read_bytes()

        def broken(*args):
            raise TimeoutError()

        s = self.step(1, chart_reader=broken)
        self.assertEqual(s["status"], "error")
        self.assertEqual(original, path.read_bytes())

    def test_missing_metadata_not_assumed_to_be_zero(self):
        self.step(0)
        s = self.step(1, lookup=lambda *args, **kwargs: [])
        self.assertEqual(s["candidates"], 0)

    def test_ai_limited(self):
        self.step(0)
        res = self.step(1, reviewer=self.fixture.review, max_ai=1)
        self.assertEqual(res["counts"], {"P1": 1, "WATCH": 2})

    def test_unavailable_keeps_watch(self):
        self.step(0)

        def fail(_):
            raise Unavailable("模拟不可用")

        with patch("sys.stderr"):
            res = self.step(1, reviewer=fail)
        self.assertEqual(res["counts"], {"WATCH": 3})

    def test_invalid_urls_and_html_are_never_active(self):
        self.assertFalse(safe_url("javascript:alert(1)"))
        self.assertFalse(safe_url("https://bad.example@service.example"))
        self.assertTrue(safe_url("https://example.org/test"))
        self.fixture.items["6101"]["name"] = '<img src=x onerror="alert(1)">'
        self.step(0)
        self.step(1, reviewer=self.fixture.review)
        page = (self.site / "index.html").read_text()
        self.assertIn("&lt;img", page)
        self.assertNotIn("<img", page)

    def test_missing_rank_uses_actual_depth(self):
        row = dict(current_rank=6, rank_6h=None, context={"reference_depth_6h": 98})
        self.assertEqual(movement(row), "未进入已采集前 98 → 第 6 名")

    def test_cli_contract_with_simulated_reply(self):
        raw = self.fixture.review(dict(app_id="6102"))
        raw.update(
            queries=["example"],
            sources=[
                dict(kind="independent", url="https://example.org/story", summary="报道"),
                dict(kind="developer_official", url="https://example.com", summary="示例开发者"),
            ],
        )

        def fake(cmd, **kwargs):
            self.assertIn("--search", cmd)
            self.assertEqual(cmd[cmd.index("--sandbox") + 1], "read-only")
            Path(cmd[cmd.index("--output-last-message") + 1]).write_text(json.dumps(raw))
            return CompletedProcess(
                cmd, 0, '{"type":"item.completed","item":{"type":"web_search"}}', ""
            )

        with patch("app_radar.research.run_managed", side_effect=fake):
            result = research("simulated", {"name": "test"})
        self.assertEqual(result["route"], "feature")
        self.assertEqual(result["evidence_mode"], "external_sources")
        raw["input_zh_cn"] = " "
        self.assertEqual(decision(raw)["route"], "reject")

    def test_ai_requires_search_record(self):
        with patch("app_radar.research.run_managed", return_value=CompletedProcess([], 0, "", "")):
            with self.assertRaises(Unavailable):
                research("simulated", {"name": "test"})


if __name__ == "__main__":
    unittest.main()
