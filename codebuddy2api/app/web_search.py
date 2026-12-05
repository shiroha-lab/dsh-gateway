#!/usr/bin/env python3
"""Upstream /agenttool/v1/search request shaping and response parsing for REST and MCP consumers."""
from __future__ import annotations

DEFAULT_RESULTS = 5
MAX_RESULTS = 10
QUERY_TIMEOUT = 20


def request_body(query: str, max_results: int = DEFAULT_RESULTS, *,
                 allowed_domains=None, freshness: str = "") -> dict:
    count = max(1, min(int(max_results or DEFAULT_RESULTS), MAX_RESULTS))
    body = {"query": query, "type": "text2text", "max_results": count}
    if isinstance(allowed_domains, (list, tuple)):
        domains = [str(domain).strip() for domain in allowed_domains
                   if str(domain).strip()]
        if domains:
            body["allowed_domains"] = domains
    if isinstance(freshness, str) and freshness.strip():
        body["freshness"] = freshness.strip()
    return body


def parse_results(payload) -> list:
    """Validate the upstream envelope and return its result items unchanged; raise ValueError on unusable bodies."""
    if not isinstance(payload, dict):
        raise ValueError("搜索响应必须是 JSON 对象")
    code = payload.get("code")
    if code not in (None, 0, "0"):
        raise ValueError(f"搜索失败：{payload.get('msg') or code}")
    results = payload.get("results")
    if not isinstance(results, list):
        raise ValueError("搜索响应缺少 results 列表")
    return [item for item in results
            if isinstance(item, dict) and isinstance(item.get("url"), str) and item["url"]]


# Upstream never names a publication date, so look for the shapes other providers use.
_DATE_KEYS = ("date", "published_at", "publishedAt", "publish_time", "time")


def rest_results(results: list) -> list:
    """Shape upstream items into the REST body the DeepSeek Search API clients validate.

    Clients such as dsh reject an item whose ``date`` is absent rather than null, and
    require ``title`` and ``snippet`` to be strings present or absent, never other types.
    Extra keys such as ``site`` and ``favicon`` are preserved for other consumers.
    """
    shaped = []
    for item in results:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url:
            continue
        row = dict(item)
        title = row.get("title")
        row["title"] = title if isinstance(title, str) else ""
        snippet = row.get("snippet")
        row["snippet"] = snippet if isinstance(snippet, str) else ""
        # A non-string summary fails the same client check, so drop it instead of forwarding.
        if row.get("summary") is not None and not isinstance(row["summary"], str):
            row.pop("summary", None)
        date = ""
        for key in _DATE_KEYS:
            value = row.get(key)
            if isinstance(value, str) and value:
                date = value
                break
        row["date"] = date
        shaped.append(row)
    return shaped


def search_text(query: str, results: list) -> str:
    """Render results as numbered markdown links with footnote-style snippets for MCP clients."""
    lines = [f"{index}. [{item.get('title') or item['url']}]({item['url']})"
             for index, item in enumerate(results, 1)]
    snippets = [(index, str(item.get("snippet") or "").strip()) for index, item in enumerate(results, 1)]
    snippets = [(index, snippet) for index, snippet in snippets if snippet]
    if snippets:
        lines.append("")
        lines.extend(f"[{index}] {snippet}" for index, snippet in snippets)
    return "\n".join(lines)
