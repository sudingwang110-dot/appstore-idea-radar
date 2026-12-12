"""Build a portable static site. The database and internal findings stay outside."""

from __future__ import annotations

from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from .pipeline import save
from .research import safe_url
from .time_utils import from_iso


def e(value):
    return escape(str(value or ""), quote=True)


def stamp(s):
    return from_iso(s["at"]).astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y.%m.%d　%H:%M")


def total(summary):
    return sum(summary["counts"].get(k, 0) for k in ("P0", "P1"))


def page(title, body, s, active="current"):
    kind = "离线演示 · 全部为模拟数据" if s["demo"] else "本地报告 · 北京时间"
    nav = "".join(
        f'<a href="{href}" class="{"on" if key == active else ""}">{label}</a>'
        for key, href, label in (
            ("current", "index.html", "最新报告"),
            ("past", "history.html", "历史记录"),
        )
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex,nofollow">
<title>{e(title)} · AI 产品灵感雷达</title><link rel="stylesheet" href="style.css">
<script defer src="filter.js"></script></head>
<body><header><div class="wrap top"><a href="index.html" class="brand">
<svg viewBox="0 0 42 42" width="36" height="36" fill="none" aria-hidden="true">
<circle cx="21" cy="21" r="19" fill="currentColor"/>
<g stroke="#c9f77c" stroke-width="1.4"><circle cx="21" cy="21" r="13" opacity=".65"/>
<circle cx="21" cy="21" r="7" opacity=".65"/><path d="M21 21L34 9"/></g>
<circle cx="27" cy="15.5" r="3" fill="#c9f77c"/><circle cx="15" cy="27" r="2" fill="white"/></svg>
AI 产品灵感雷达</a><nav>{nav}</nav><span class="mode">{kind}</span></div></header>
<main class="wrap">{body}</main>
<footer class="wrap"><span>旺小哥　/　AI 产品灵感雷达</span><span>排名反映热度，付费意愿还需验证。</span></footer></body></html>"""


def signal_text(row):
    return f"{e(row['country_name'])} · {e(row['chart_name'])}"


def movement(row):
    old = row["rank_6h"]
    if old is None:
        old_label = f"未进入已采集前 {int(row['context']['reference_depth_6h'])}"
    else:
        old_label = f"第 {int(old)} 名"
    return old_label + " → 第 " + str(int(row["current_rank"])) + " 名"


def ranks(row):
    before, now = row["rank_6h"], row["current_rank"]
    if before is None:
        return f'<div class="rank absent">6 小时变化<br>{movement(row)}</div>'
    return f"""<div class="rank" aria-label="6 小时变化 {movement(row)}">
    <div class="endpoints"><span>#{int(before)}</span>
    <svg width="76" height="34" viewBox="0 0 76 34" aria-hidden="true">
    <path d="M5 29 L71 5" stroke="currentColor" stroke-width="2"/>
    <circle cx="5" cy="29" r="3.5" fill="white" stroke="currentColor" stroke-width="2"/>
    <circle cx="71" cy="5" r="4.3" fill="currentColor"/></svg><b>#{int(now)}</b></div>
    <div class="caption">6 小时前<span>上升 {int(before) - int(now)} 名</span>本轮</div></div>"""


def tags(app):
    feature = app["assessment"]["route"] == "feature"
    return (
        f'<div class="tags"><b>{e(app["severity"])}</b>'
        f"<span>{'拆一个功能' if feature else '整体可做'}</span>"
        f"<span>热度 {e(app['heat_tier'])}</span></div>"
    )


def card(app, url):
    a = app["assessment"]
    row = app["signals"][0]
    more = f" 等 {len(app['signals'])} 条榜单" if len(app["signals"]) > 1 else ""
    return f"""<a class="entry" data-route="{e(a["route"])}" href="{url}">
    <div>{tags(app)}<h2>{e(a["feature_name_zh_cn"])}</h2>
    <p>{e(a["decision_summary_zh_cn"])}</p>
    <div class="note">{e(app["name"])}　/　{signal_text(row)}{more}</div></div>
    {ranks(row)}<span class="arrow" aria-hidden="true">↗</span></a>"""


def intro(s):
    return f'<div class="eyebrow">第 {int(s["run_id"])} 次采集　 /　{stamp(s)}　 /　北京时间</div>'


def overview(s, apps):
    pending = s["counts"].get("WATCH", 0)
    info = (
        f"{s['valid']} / {s['feeds']} 条榜单可比较　 ·　{int(s['candidates'])} 款候选"
        f"　 ·　{pending} 款待分析"
    )
    content = ""
    if apps:
        content = """<div class="filters" hidden>
        <button type="button" data-filter="all" aria-pressed="true">全部</button>
        <button type="button" data-filter="whole" aria-pressed="false">整体可做</button>
        <button type="button" data-filter="feature" aria-pressed="false">拆一个功能</button></div>"""
        content += "".join(
            card(app, f"idea-{s['run_id']}-{n}.html") for n, app in enumerate(apps, 1)
        )
        content += '<p id="no-results" hidden>没有这个类型的线索，试试“全部”。</p>'
    else:
        if s["status"] == "error":
            text = "本轮没有成功采集的榜单。请检查网络，稍后重新采集。"
        elif s["feed_states"].get("warming_up") and not s["valid"]:
            text = "已保存第一份榜单快照。约 6 小时后再采集同一榜单，就能比较名次变化。"
        elif not s["valid"]:
            text = "本轮没有可比较的新数据，可能是榜单未更新或数据不完整。"
        elif pending:
            text = "本轮有候选待分析。采集时启用已登录的 Codex 才会生成产品判断。"
        else:
            text = "本轮没有符合条件的线索。可以从历史记录查看之前的报告。"
        content = f'<p class="empty">{text}</p>'
    if s["status"] == "partial":
        info += "　 ·　部分数据未取得"
    headline = f"<em>{len(apps)}</em> 个值得研究的方向" if apps else "本轮暂无入选方向"
    return f"""<section class="lead">{intro(s)}<h1>{headline}</h1><p>{info}</p></section>
    {content}<p class="note">P0 和 P1 表示研究顺序。　规则版本 {e(s["version"])}</p>"""


def detail(s, app):
    a = app["assessment"]
    signals = "".join(f"<li>{signal_text(r)}　<b>{movement(r)}</b></li>" for r in app["signals"])
    parts = [
        ("谁会用", "target_user"),
        ("什么时候用", "usage_scene"),
        ("用户提供", "input"),
        ("工具处理", "process"),
        ("用户得到", "output"),
        ("需求依据", "demand_evidence"),
        ("交付优势", "delivery_advantage"),
        ("可以怎么改进", "differentiation"),
    ]
    fields = "".join(f"<dt>{k}</dt><dd>{e(a[v + '_zh_cn'])}</dd>" for k, v in parts)
    risks = "".join(f"<li>{e(r)}</li>" for r in a["risk_notes_zh_cn"])
    mode = {
        "sample": "模拟判断 · 没有调用 AI 或搜索",
        "external_sources": "已找到外部资料，来源仍需自行核实",
        "no_external_sources": "外部资料有限，主要根据榜单和官方介绍推断",
        "search_failed": "搜索未完成",
    }[a["evidence_mode"]]
    sources = "".join(
        f'<li><a href="{e(src["url"])}" rel="noreferrer">{e(src["summary"])} ↗</a></li>'
        for src in a["sources"]
        if safe_url(src["url"])
    )
    queries = f"<p>搜索词　{e('、'.join(a['queries']))}</p>" if a["queries"] else ""
    source = e(app["name"])
    url = app["signals"][0]["app_url"]
    if not s["demo"] and safe_url(url):
        source = f'<a href="{e(url)}" rel="noreferrer">{source} ↗</a>'
    return f"""<a class="back" href="run-{s["run_id"]}.html">← 返回本轮报告</a>
    <section class="lead">{tags(app)}<h1>{e(a["feature_name_zh_cn"])}</h1>
    <p>{e(a["decision_summary_zh_cn"])}</p></section>
    <article><h2>榜单记录　{source}</h2>{intro(s)}<ul>{signals}</ul>
    <h2>{"示例分析" if s["demo"] else "AI 判断"}</h2><dl>{fields}</dl>
    <h2>还需要验证什么</h2><ul>{risks}</ul>
    <h2>资料依据</h2><p>{mode}</p>{queries}<ul>{sources}</ul></article>"""


def render(folder, history, summary, apps):
    folder.mkdir(parents=True, exist_ok=True)
    for asset in ("style.css", "filter.js"):
        save(folder / asset, Path(__file__).with_name(asset).read_text(encoding="utf-8"))
    key = summary["run_id"]
    for n, app in enumerate(apps, 1):
        content = page(app["name"], detail(summary, app), summary)
        save(folder / f"idea-{key}-{n}.html", content)
    current = page("本轮报告", overview(summary, apps), summary)
    save(folder / f"run-{key}.html", current)
    listing = '<section class="lead"><h1>历史记录</h1><p>每次采集独立保留，包括首次基线和空结果。</p></section>'
    for s in history:
        num = int(s["run_id"])
        listing += (
            f'<a href="run-{num}.html" class="history"><span>#{num}　{stamp(s)}</span>'
            f"<span>{int(s['valid'])} 条榜单可比较　 ·　入选 {total(s)} 款　↗</span></a>"
        )
    save(folder / "history.html", page("历史记录", listing, summary, "past"))
    save(folder / "index.html", current)
