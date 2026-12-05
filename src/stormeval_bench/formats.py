from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any

from .martian import build_pr_lookup, normalize_url


def load_json_source(source: str) -> Any:
    if source.startswith("http://") or source.startswith("https://"):
        req = urllib.request.Request(source, headers={"User-Agent": "stormeval-bench/0.1.0"})
        with urllib.request.urlopen(req, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    path = Path(source)
    return json.loads(path.read_text(encoding="utf-8"))


def _normalize_comment_entry(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, str):
        return {"path": None, "line": None, "body": raw} if raw.strip() else None
    if not isinstance(raw, dict):
        raise ValueError(f"Unsupported comment entry type: {type(raw).__name__}")
    body = raw.get("body")
    if body is None:
        body = raw.get("text") or raw.get("comment")
    if not isinstance(body, str) or not body.strip():
        return None
    return {
        "path": raw.get("path"),
        "line": raw.get("line"),
        "body": body,
    }


def _extract_review_comments(record: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None, list[dict[str, Any]]]:
    if "review_comments" in record or "comments" in record:
        raw_list = record.get("review_comments") if "review_comments" in record else record.get("comments")
        if not isinstance(raw_list, list):
            raise ValueError("review_comments/comments must be a list")
        review_comments: list[dict[str, Any]] = []
        inline_comments: list[dict[str, Any]] = []
        body_parts: list[str] = []
        for item in raw_list:
            normalized = _normalize_comment_entry(item)
            if normalized is None:
                continue
            review_comments.append(normalized)
            if normalized["path"] is None:
                body_parts.append(normalized["body"])
            else:
                inline_comments.append(normalized)
        review_body = "\n\n---\n\n".join(body_parts) if body_parts else None
        return review_comments, review_body, inline_comments

    raw_inline = record.get("inline_comments", [])
    if not isinstance(raw_inline, list):
        raise ValueError("inline_comments must be a list")
    inline_comments = []
    review_comments = []
    for item in raw_inline:
        normalized = _normalize_comment_entry(item)
        if normalized is None:
            continue
        inline_comments.append(normalized)
        review_comments.append(normalized)
    raw_body = record.get("review_body")
    review_body = raw_body if isinstance(raw_body, str) and raw_body.strip() else None
    if review_body is not None:
        review_comments.append({"path": None, "line": None, "body": review_body})
    return review_comments, review_body, inline_comments


def _resolve_pr(identifier: str, lookup: dict[str, dict]) -> dict:
    pr = lookup.get(identifier) or lookup.get(normalize_url(identifier))
    if pr is None:
        raise ValueError(f"Pull request not in Martian's 50-PR benchmark set: {identifier}")
    return pr


def _is_martian_benchmark_data(payload: Any) -> bool:
    if not isinstance(payload, dict) or not payload:
        return False
    if "reviews" in payload and isinstance(payload["reviews"], (dict, list)):
        return False
    sample = next(iter(payload.values()))
    return isinstance(sample, dict) and isinstance(sample.get("reviews"), list)


def parse_reviews_input(
    payload: Any,
    prs: list[dict],
    tool_override: str | None = None,
    allow_partial: bool = False,
) -> tuple[str, dict[str, dict[str, Any]], list[str]]:
    lookup = build_pr_lookup(prs)
    normalized: dict[str, dict[str, Any]] = {}
    tool = tool_override

    if _is_martian_benchmark_data(payload):
        discovered_tools: set[str] = set()
        for entry in payload.values():
            for review in entry.get("reviews", []):
                if isinstance(review, dict) and review.get("tool"):
                    discovered_tools.add(str(review["tool"]))
        if tool is None:
            if len(discovered_tools) == 1:
                tool = next(iter(discovered_tools))
            else:
                names = ", ".join(sorted(discovered_tools))
                raise ValueError(f"Multiple tools found in input; pass --tool to select one: {names}")
        for raw_url, entry in payload.items():
            pr = _resolve_pr(raw_url, lookup)
            matched = [r for r in entry.get("reviews", []) if isinstance(r, dict) and r.get("tool") == tool]
            if not matched:
                continue
            review_comments, review_body, inline_comments = _extract_review_comments(matched[0])
            normalized[pr["key"]] = {
                "pull_request": pr["url"],
                "project": pr["project_name"],
                "review_body": review_body,
                "inline_comments": inline_comments,
                "review_comments": review_comments,
            }
    else:
        if isinstance(payload, dict):
            if tool is None:
                tool = payload.get("tool") or (
                    payload.get("summary", {}).get("tool") if isinstance(payload.get("summary"), dict) else None
                )
            raw_reviews = payload.get("reviews")
            if raw_reviews is None:
                raise ValueError("Input JSON object must contain a 'reviews' key (list or map)")
        elif isinstance(payload, list):
            raw_reviews = payload
        else:
            raise ValueError("Input JSON must be an object or a list of review records")

        items: list[tuple[str, dict[str, Any]]] = []
        if isinstance(raw_reviews, dict):
            for key, record in raw_reviews.items():
                if not isinstance(record, dict):
                    raise ValueError(f"Review entry for {key} must be a JSON object")
                ident = record.get("pull_request") or record.get("url") or record.get("pr_url") or key
                items.append((str(ident), record))
        elif isinstance(raw_reviews, list):
            for idx, record in enumerate(raw_reviews):
                if not isinstance(record, dict):
                    raise ValueError(f"Review entry at index {idx} must be a JSON object")
                ident = record.get("pull_request") or record.get("url") or record.get("pr_url") or record.get("key")
                if not ident:
                    raise ValueError(f"Review entry at index {idx} is missing pull_request/url")
                items.append((str(ident), record))
        else:
            raise ValueError("'reviews' must be a JSON list or object")

        for ident, record in items:
            pr = _resolve_pr(ident, lookup)
            if pr["key"] in normalized:
                raise ValueError(f"Duplicate review entry for pull request: {pr['url']}")
            review_comments, review_body, inline_comments = _extract_review_comments(record)
            normalized[pr["key"]] = {
                "pull_request": pr["url"],
                "project": pr["project_name"],
                "review_body": review_body,
                "inline_comments": inline_comments,
                "review_comments": review_comments,
            }

    if not tool:
        tool = "submitted-tool"

    missing_keys: list[str] = []
    for pr in prs:
        if pr["key"] not in normalized:
            missing_keys.append(pr["key"])
            if not allow_partial:
                normalized[pr["key"]] = {
                    "pull_request": pr["url"],
                    "project": pr["project_name"],
                    "review_body": None,
                    "inline_comments": [],
                    "review_comments": [],
                }

    return str(tool), normalized, missing_keys


def build_martian_benchmark_data(
    tool: str,
    normalized_reviews: dict[str, dict[str, Any]],
    prs: list[dict],
) -> dict[str, Any]:
    benchmark_data: dict[str, Any] = {}
    for pr in prs:
        review = normalized_reviews.get(pr["key"])
        if review is None:
            continue
        benchmark_data[pr["url"]] = {
            "golden_comments": pr["comments"],
            "reviews": [
                {
                    "tool": tool,
                    "repo_name": pr["key"],
                    "pr_url": pr["url"],
                    "review_comments": review["review_comments"],
                }
            ],
        }
    return benchmark_data
