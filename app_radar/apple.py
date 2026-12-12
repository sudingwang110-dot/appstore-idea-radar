from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Union

from .config import Chart

USER_AGENT = "AppstoreIdeaRadar/0.1 (+local-research-tool)"
RSS_BASE = "https://rss.marketingtools.apple.com/api/v2"
LEGACY_RSS_BASE = "https://itunes.apple.com"
LOOKUP_URL = "https://itunes.apple.com/lookup"


class AppleDataError(RuntimeError):
    pass


@dataclass(frozen=True)
class FeedResult:
    source_url: str
    updated_at: Optional[str]
    content_hash: str
    entries: List[Dict[str, Any]]


def _request_json(url: str, timeout: int, attempts: int = 3) -> Mapping[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        },
    )
    last_error: Optional[BaseException] = None
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                if response.status != 200:
                    raise AppleDataError("HTTP {}".format(response.status))
                payload = json.loads(response.read().decode("utf-8"))
                if not isinstance(payload, dict):
                    raise AppleDataError("返回值不是 JSON 对象")
                return payload
        except (
            urllib.error.URLError,
            urllib.error.HTTPError,
            TimeoutError,
            json.JSONDecodeError,
        ) as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(2**attempt)
    raise AppleDataError("请求失败：{}".format(last_error))


def _chart_spec(chart: Union[str, Chart]) -> Chart:
    if isinstance(chart, Chart):
        return chart
    slug = str(chart)
    return Chart(slug=slug, name=slug)


def feed_url(country: str, chart: Union[str, Chart], limit: int) -> str:
    spec = _chart_spec(chart)
    if spec.scope == "overall":
        return "{}/{}/apps/{}/{}/apps.json".format(RSS_BASE, country, spec.slug, limit)
    if spec.scope != "category" or not spec.category_id:
        raise AppleDataError("分类榜缺少 Apple genre id")
    legacy_chart = {
        "free": "topfreeapplications",
        "paid": "toppaidapplications",
    }.get(spec.price_type)
    if legacy_chart is None:
        raise AppleDataError("不支持的分类榜价格类型：{}".format(spec.price_type))
    return "{}/{}/rss/{}/limit={}/genre={}/json".format(
        LEGACY_RSS_BASE,
        country,
        legacy_chart,
        limit,
        spec.category_id,
    )


def _legacy_overall_url(country: str, price_type: str, limit: int) -> str:
    legacy_chart = {
        "free": "topfreeapplications",
        "paid": "toppaidapplications",
    }.get(price_type)
    if legacy_chart is None:
        raise AppleDataError("不支持的总榜价格类型：{}".format(price_type))
    return "{}/{}/rss/{}/limit={}/json".format(LEGACY_RSS_BASE, country, legacy_chart, limit)


def _content_hash(entries: Sequence[Mapping[str, Any]]) -> str:
    digest_source = json.dumps(
        [{"id": item["app_id"], "rank": item["rank"]} for item in entries],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(digest_source).hexdigest()


def _modern_entries(feed: Mapping[str, Any]) -> List[Dict[str, Any]]:
    results = feed.get("results")
    if not isinstance(results, list):
        raise AppleDataError("缺少 feed.results 数组")

    entries: List[Dict[str, Any]] = []
    seen_ids = set()
    for rank, raw in enumerate(results, start=1):
        if not isinstance(raw, dict):
            raise AppleDataError("第 {} 条记录不是对象".format(rank))
        app_id = str(raw.get("id", "")).strip()
        name = str(raw.get("name", "")).strip()
        if not app_id or not name:
            raise AppleDataError("第 {} 条记录缺少 id 或 name".format(rank))
        if app_id in seen_ids:
            raise AppleDataError("App ID 重复：{}".format(app_id))
        seen_ids.add(app_id)
        genres = []
        for genre in raw.get("genres", []) or []:
            if isinstance(genre, dict):
                genres.append(
                    {
                        "id": str(genre.get("genreId", "")),
                        "name": str(genre.get("name", "")),
                    }
                )
        entries.append(
            {
                "app_id": app_id,
                "rank": rank,
                "name": name,
                "artist_name": raw.get("artistName"),
                "release_date": raw.get("releaseDate"),
                "app_url": raw.get("url"),
                "artwork_url": raw.get("artworkUrl100"),
                "genres": genres,
            }
        )
    return entries


def _legacy_label(value: Any) -> Optional[str]:
    if isinstance(value, dict):
        label = value.get("label")
        return str(label) if label is not None else None
    return str(value) if value is not None else None


def _legacy_href(value: Any) -> Optional[str]:
    links = value if isinstance(value, list) else [value]
    candidates: List[Mapping[str, Any]] = [item for item in links if isinstance(item, dict)]
    for item in candidates:
        attributes = item.get("attributes")
        if isinstance(attributes, dict) and attributes.get("rel") == "alternate":
            href = attributes.get("href")
            return str(href) if href else None
    for item in candidates:
        attributes = item.get("attributes")
        if isinstance(attributes, dict) and attributes.get("href"):
            return str(attributes["href"])
    return None


def _legacy_entries(feed: Mapping[str, Any]) -> List[Dict[str, Any]]:
    raw_entries = feed.get("entry", [])
    if isinstance(raw_entries, dict):
        raw_entries = [raw_entries]
    if not isinstance(raw_entries, list):
        raise AppleDataError("缺少 feed.entry 数组")

    entries: List[Dict[str, Any]] = []
    seen_ids = set()
    for rank, raw in enumerate(raw_entries, start=1):
        if not isinstance(raw, dict):
            raise AppleDataError("分类榜第 {} 条记录不是对象".format(rank))
        id_value = raw.get("id")
        id_attributes = id_value.get("attributes") if isinstance(id_value, dict) else None
        app_id = (
            str(id_attributes.get("im:id", "")).strip() if isinstance(id_attributes, dict) else ""
        )
        name = (_legacy_label(raw.get("im:name")) or "").strip()
        if not app_id or not name:
            raise AppleDataError("分类榜第 {} 条记录缺少 im:id 或 im:name".format(rank))
        if app_id in seen_ids:
            raise AppleDataError("App ID 重复：{}".format(app_id))
        seen_ids.add(app_id)

        images = raw.get("im:image", [])
        if isinstance(images, dict):
            images = [images]
        image_url = None
        if isinstance(images, list) and images:
            image_url = _legacy_label(images[-1])

        category = raw.get("category")
        category_attributes = category.get("attributes") if isinstance(category, dict) else None
        genres: List[Dict[str, str]] = []
        if isinstance(category_attributes, dict):
            genre_id = str(category_attributes.get("im:id", ""))
            genre_name = str(
                category_attributes.get("label") or category_attributes.get("term") or ""
            )
            if genre_id or genre_name:
                genres.append({"id": genre_id, "name": genre_name})

        release = raw.get("im:releaseDate")
        # The top-level label is the stable ISO timestamp.  The nested
        # attributes.label is localized display text (for example
        # ``2026年8月1日`` or ``August 1, 2026``) and is not safe to parse or
        # compare across storefronts.
        release_date = _legacy_label(release)

        entries.append(
            {
                "app_id": app_id,
                "rank": rank,
                "name": name,
                "artist_name": _legacy_label(raw.get("im:artist")),
                "release_date": release_date,
                "app_url": _legacy_href(raw.get("link")),
                "artwork_url": image_url,
                "genres": genres,
            }
        )
    return entries


def fetch_chart(country: str, chart: Union[str, Chart], limit: int, timeout: int) -> FeedResult:
    spec = _chart_spec(chart)
    url = feed_url(country, spec, limit)
    use_legacy_parser = spec.scope == "category"
    try:
        payload = _request_json(url, timeout=timeout)
    except (AppleDataError, OSError, TimeoutError):
        if spec.scope != "overall":
            raise
        # The modern Marketing Tools endpoint is occasionally slow for one
        # market while Apple's legacy official RSS remains healthy.  Falling
        # back feed-by-feed keeps a transient total-chart timeout from turning
        # other feeds into a failed round.
        url = _legacy_overall_url(country, spec.price_type, limit)
        payload = _request_json(url, timeout=timeout)
        use_legacy_parser = True
    feed = payload.get("feed")
    if not isinstance(feed, dict):
        raise AppleDataError("缺少 feed 字段")
    entries = _legacy_entries(feed) if use_legacy_parser else _modern_entries(feed)
    updated_value = feed.get("updated")
    updated_at = (
        _legacy_label(updated_value)
        if use_legacy_parser
        else str(updated_value)
        if updated_value is not None
        else None
    )
    return FeedResult(
        source_url=url,
        updated_at=updated_at,
        content_hash=_content_hash(entries),
        entries=entries,
    )


def _chunks(values: Sequence[str], size: int) -> Iterable[Sequence[str]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def lookup_apps(
    country: str,
    app_ids: Sequence[str],
    timeout: int,
    warnings: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    unique_ids = list(dict.fromkeys(str(item) for item in app_ids if item))
    observations: List[Dict[str, Any]] = []
    failed_batches: List[str] = []
    successful_batches = 0
    for batch_number, batch in enumerate(_chunks(unique_ids, 50), start=1):
        query = urllib.parse.urlencode(
            {
                "id": ",".join(batch),
                "country": country,
                "entity": "software",
            }
        )
        try:
            payload = _request_json("{}?{}".format(LOOKUP_URL, query), timeout=timeout)
        except AppleDataError as exc:
            failed_batches.append("第 {} 批（{} 个 App）：{}".format(batch_number, len(batch), exc))
            continue
        successful_batches += 1
        results = payload.get("results", [])
        if not isinstance(results, list):
            failed_batches.append(
                "第 {} 批（{} 个 App）：Lookup API 缺少 results 数组".format(
                    batch_number, len(batch)
                )
            )
            successful_batches -= 1
            continue
        returned_ids = set()
        for raw in results:
            if not isinstance(raw, dict) or raw.get("trackId") is None:
                continue
            returned_ids.add(str(raw["trackId"]))
            observations.append(
                {
                    "app_id": str(raw["trackId"]),
                    "version": raw.get("version"),
                    "current_version_release_date": raw.get("currentVersionReleaseDate"),
                    "average_user_rating": raw.get("averageUserRating"),
                    "user_rating_count": raw.get("userRatingCount"),
                    "primary_genre_name": raw.get("primaryGenreName"),
                    "description": raw.get("description"),
                    "seller_name": raw.get("sellerName"),
                    "price": raw.get("price"),
                    "currency": raw.get("currency"),
                    "raw": raw,
                }
            )
        missing_ids = [str(app_id) for app_id in batch if str(app_id) not in returned_ids]
        if missing_ids:
            preview = "、".join(missing_ids[:5])
            if len(missing_ids) > 5:
                preview += " 等"
            failed_batches.append(
                "第 {} 批缺少 {} / {} 个 App 的 Lookup 结果（{}）".format(
                    batch_number, len(missing_ids), len(batch), preview
                )
            )
            if not returned_ids:
                successful_batches -= 1
    if failed_batches and warnings is not None:
        warnings.extend(failed_batches)
    if failed_batches and successful_batches == 0:
        raise AppleDataError("；".join(failed_batches))
    return observations
