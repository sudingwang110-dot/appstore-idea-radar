"""Entry point. Network and AI are both opt-in."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from dataclasses import replace
from functools import partial
from pathlib import Path

from .config import EXAMPLE, PROJECT, load_config
from .demo import replay
from .pipeline import run
from .research import Unavailable, executable, research
from .store import RadarStore


def main(argv=None):
    parser = argparse.ArgumentParser(description="AI 产品灵感雷达")
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("demo", help="用两轮虚构榜单离线演示")
    subs.add_parser("doctor", help="检查本机 Codex 登录状态，不发起模型请求")
    live = subs.add_parser("run", help="访问 Apple 公开榜单并生成本机报告")
    live.add_argument("--config", type=Path, default=EXAMPLE)
    live.add_argument("--market", help="只运行一个市场，如 sg")
    live.add_argument("--chart", help="只运行一个榜单，如 top-free")
    live.add_argument("--ai", action="store_true", help="调用已登录的 Codex，消耗自己的额度")
    live.add_argument("--max-ai", type=int, default=3, help="本轮最多分析多少款应用，默认 3")
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            executable()
            print("已发现可用且已登录的 Codex CLI。没有调用模型。")
            return 0
        if args.command == "demo":
            summary = replay()
            directory = PROJECT / "output" / "demo" / "site"
        else:
            if args.max_ai < 1:
                parser.error("--max-ai 必须大于 0")
            cfg = load_config(args.config)
            if args.market:
                cfg = replace(cfg, countries=[m for m in cfg.countries if m.code == args.market])
            if args.chart:
                cfg = replace(cfg, charts=[c for c in cfg.charts if c.slug == args.chart])
            if not cfg.charts or not cfg.countries:
                parser.error("找不到指定市场或榜单，请对照配置文件")
            reviewer = None
            if args.ai:
                try:
                    reviewer = partial(research, executable())
                except Unavailable as exc:
                    print(exc, file=sys.stderr)
            with RadarStore(cfg.database_path) as store:
                summary = run(cfg, store, reviewer=reviewer, max_ai=args.max_ai)
            directory = cfg.reports_dir
        print("可比较榜单 {valid}/{feeds}，候选 {candidates} 款".format(**summary))
        counts = summary["counts"]
        print("  ".join(f"{key} {counts.get(key, 0)}" for key in ["P0", "P1", "WATCH", "REJECT"]))
        print((directory / "index.html").as_uri())
        if args.command == "run":
            notes = cfg.root / "private" / ("run-%d" % summary["run_id"]) / "candidates.txt"
            print("本机候选清单", notes)
            if summary["feed_states"].get("warming_up"):
                print("已建立新榜单基线。约 6 小时后用同样的参数再采集一次。")
        if summary["status"] == "error":
            print("本轮没有成功采集的榜单，请查看 private 目录中的报告。", file=sys.stderr)
            return 1
        return 0
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, RuntimeError) as exc:
        print(f"雷达没有完成本次操作。{exc}", file=sys.stderr)
        return 1
