"""Optional local Codex adapter. One app per request; no shell interpolation."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from .opportunity import normalize_assessment
from .process_manager import run_managed

FIELDS = (
    "decision_summary",
    "feature_name",
    "target_user",
    "usage_scene",
    "input",
    "process",
    "output",
    "demand_evidence",
    "delivery_advantage",
    "differentiation",
)
KINDS = ["developer_official", "independent", "user_discussion"]
STRING = {"type": "string"}


def _obj(properties):
    return {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
        "required": list(properties),
    }


def _list(item):
    return {"type": "array", "items": item}


SCHEMA = _obj(
    {
        "route": {"type": "string", "enum": ["whole", "feature", "reject"]},
        **{
            key + "_result": {"type": "string", "enum": ["pass", "fail", "unclear"]}
            for key in ("whole_app", "feature", "opportunity")
        },
        **{key + "_zh_cn": STRING for key in FIELDS},
        "risk_notes_zh_cn": _list(STRING),
        "queries": _list(STRING),
        "sources": _list(
            _obj({"url": STRING, "summary": STRING, "kind": {"type": "string", "enum": KINDS}})
        ),
    }
)


class Unavailable(RuntimeError):
    pass


def executable():
    override = os.environ.get("RADAR_CODEX")
    bundled = (
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
    )
    choices = [override] if override else [shutil.which("codex"), bundled]
    for path in choices:
        if not path or not Path(path).is_file():
            continue
        try:
            result = run_managed(
                [path, "login", "status"], timeout=12, purpose="检查本机 Codex 登录状态"
            )
            if result.returncode == 0 and "logged in" in (result.stdout + result.stderr).lower():
                return str(Path(path).absolute())
        except (OSError, subprocess.SubprocessError):
            continue
    raise Unavailable("没有找到已登录的 Codex。请检查 codex login status 或设置 RADAR_CODEX。")


def _searched(output):
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "item.completed":
            continue
        item = event.get("item")
        if isinstance(item, dict) and item.get("type") == "web_search":
            return True
    return False


def safe_url(value):
    if not isinstance(value, str) or not value.startswith("https://"):
        return False
    try:
        parts = urlsplit(value)
        return bool(
            parts.hostname
            and not parts.username
            and not parts.password
            and not any(c.isspace() or c == "\\" for c in value)
        )
    except ValueError:
        return False


def decision(raw, *, demo=False):
    if not isinstance(raw, dict) or raw.get("route") not in ("whole", "feature", "reject"):
        raise Unavailable("缺少有效的分析结论")
    for key in ("risk_notes_zh_cn", "sources", "queries"):
        if not isinstance(raw.get(key), list):
            raise Unavailable("分析结构不完整")
    queries = [q.strip() for q in raw["queries"] if isinstance(q, str) and q.strip()]
    if not demo and not queries:
        raise Unavailable("缺少搜索词，保留为待分析")
    sources = {}
    for item in raw["sources"]:
        if not isinstance(item, dict) or not safe_url(item.get("url")):
            continue
        if item.get("kind") not in KINDS or not isinstance(item.get("summary"), str):
            continue
        host = urlsplit(item["url"]).hostname
        if host in {"apps.apple.com", "itunes.apple.com"} or not item["summary"].strip():
            continue
        sources[item["url"]] = item
        if len(sources) == 4:
            break
    data = {k: raw[k] for k in SCHEMA["properties"] if k in raw}
    for key in FIELDS:
        text = raw.get(key + "_zh_cn")
        data[key + "_zh_cn"] = text.strip() if isinstance(text, str) else ""
    if data["route"] != "reject" and any(not data[k + "_zh_cn"] for k in FIELDS):
        data["route"] = "reject"
    data.update(
        assessment_completed=True,
        research_completed=not demo,
        research_source_count=len(sources),
        research_source_kinds=[item["kind"] for item in sources.values()],
    )
    result = normalize_assessment(data)
    if demo:
        result["evidence_mode"] = "sample"
        result["reason_codes"] = [x for x in result["reason_codes"] if not x.startswith("E")]
    result.update(sources=list(sources.values()), queries=queries)
    return result


def research(binary, facts):
    prompt = Path(__file__).with_name("prompt.txt").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="idea-radar-") as tmp:
        schema = Path(tmp) / "schema.json"
        output = Path(tmp) / "answer.json"
        schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
        cmd = [
            binary,
            "--search",
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "--json",
            "--output-schema",
            str(schema),
            "--output-last-message",
            str(output),
            "-",
        ]
        try:
            result = run_managed(
                cmd,
                purpose="分析一条公开的 App 资料",
                cwd=tmp,
                input=prompt + "\n" + json.dumps(facts, ensure_ascii=False),
                timeout=240,
            )
            if result.returncode or not output.is_file() or not _searched(result.stdout):
                raise Unavailable("Codex 未完成可核对的网页搜索")
            return decision(json.loads(output.read_text(encoding="utf-8")))
        except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
            raise Unavailable("本次分析没有完成，原始榜单已保留") from exc
