from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Union


@dataclass(frozen=True)
class Market:
    code: str
    name: str


@dataclass(frozen=True)
class Chart:
    """One independently captured and compared App Store ranking feed.

    ``slug`` is the stable database identity.  The two historical overall
    feeds deliberately keep their old slugs (``top-free``/``top-paid``), while
    category feeds include the Apple genre id so feeds can never be compared
    across categories by accident.
    """

    slug: str
    name: str
    scope: str = "overall"
    price_type: str = ""
    category_id: Optional[str] = None
    category_name: Optional[str] = None

    def __post_init__(self) -> None:
        price_type = self.price_type
        if not price_type:
            if self.slug.endswith("top-free"):
                price_type = "free"
            elif self.slug.endswith("top-paid"):
                price_type = "paid"
        object.__setattr__(self, "price_type", price_type)


@dataclass(frozen=True)
class Config:
    root: Path
    timezone: str
    rule_version: str
    database_path: Path
    reports_dir: Path
    snapshot_interval_hours: int
    countries: List[Market]
    charts: List[Chart]
    fetch_limit: int
    result_limit: int
    lookup_metadata: bool
    request_timeout_seconds: int
    rules: Dict[str, Any]

    def country_name(self, code: str) -> str:
        return next((item.name for item in self.countries if item.code == code), code)

    def chart_name(self, slug: str) -> str:
        return next((item.name for item in self.charts if item.slug == slug), slug)

    def chart_for(self, slug: str) -> Optional[Chart]:
        return next((item for item in self.charts if item.slug == slug), None)


PROJECT = Path(__file__).resolve().parents[1]
EXAMPLE = PROJECT / "config.example.json"


def load_config(path: Union[str, Path] = EXAMPLE, *, output=None) -> Config:
    """Use fixed output paths. Never read the owner's personal configuration."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    defaults = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    countries = [Market(**item) for item in raw["countries"]]
    charts = [Chart(**item) for item in raw["charts"]]
    if not countries or not charts:
        raise ValueError("请至少保留一个市场和一个榜单")
    if len({m.code for m in countries}) != len(countries) or len({c.slug for c in charts}) != len(
        charts
    ):
        raise ValueError("市场代码和榜单标识不能重复")
    for market in countries:
        if not (
            len(market.code) == 2
            and market.code.isascii()
            and market.code.isalpha()
            and market.code.islower()
        ):
            raise ValueError("市场代码应为两个小写字母")
    for chart in charts:
        if chart.price_type not in {"free", "paid"} or chart.scope not in {"category", "overall"}:
            raise ValueError("请检查榜单范围和价格类型")
        slug = "top-" + chart.price_type
        if chart.scope == "category":
            if not (isinstance(chart.category_id, str) and chart.category_id.isdigit()):
                raise ValueError("分类榜需要数字字符串 category_id")
            slug = "category-" + chart.category_id + "-" + slug
        if chart.slug != slug:
            raise ValueError("榜单标识应为 " + slug)
    rules = raw["rules"]
    if set(rules) != set(defaults["rules"]) or any(
        type(x) not in (float, int) or not 0 <= x < float("inf") for x in rules.values()
    ):
        raise ValueError("规则必须与示例字段一致，阈值必须是非负数")
    for name in ("minimum_active_ratio", "minimum_feed_completeness", "data_break_turnover_ratio"):
        if not 0 < rules[name] <= 1:
            raise ValueError(name + " 应在 (0, 1] 内")
    target = Path(output) if output is not None else PROJECT / "output" / "live"
    return Config(
        root=target,
        timezone="Asia/Shanghai",
        rule_version=str(raw["rule_version"]),
        database_path=target / "private" / "radar.sqlite3",
        reports_dir=target / "site",
        snapshot_interval_hours=6,
        countries=countries,
        charts=charts,
        fetch_limit=100,
        result_limit=50,
        lookup_metadata=True,
        request_timeout_seconds=20,
        rules=rules,
    )
