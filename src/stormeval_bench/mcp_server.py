from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from . import __version__
from .client import StormevalApiError, StormevalClient

PROTOCOL_VERSION = "2024-11-05"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "stormeval_list_tracks",
        "description": "List active StormEval code review benchmark tracks, PR counts, and answer-key sizes.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "stormeval_get_prs",
        "description": "Return the pull requests (URLs, titles, projects) for a StormEval benchmark track.",
        "inputSchema": {
            "type": "object",
            "properties": {"track_id": {"type": "string", "default": "martian-offline-50"}},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "stormeval_get_leaderboard",
        "description": "Read published StormEval leaderboard rows with dates, tool versions, runner labels, caveats, and raw data links.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "track_id": {"type": "string", "default": "martian-offline-50"},
                "profile": {"type": "string", "enum": ["strict", "core", "all"], "default": "core"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "stormeval_get_submission",
        "description": "Inspect a StormEval submission by UUID, including status, scores, caveats, and raw data link.",
        "inputSchema": {
            "type": "object",
            "properties": {"submission_id": {"type": "string"}},
            "required": ["submission_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "stormeval_check_quota",
        "description": "Check remaining monthly sponsored StormEval judge spend ($10/team/month cap, $3/run hard stop).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "stormeval_submit_run",
        "description": "Submit a tool's PR review comments to StormEval for free sponsored GPT-5.2 judging and public board listing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "track_id": {"type": "string", "default": "martian-offline-50"},
                "tool_name": {"type": "string"},
                "tool_version": {"type": "string"},
                "runner_type": {"type": "string", "enum": ["vendor", "third_party", "public_prs"], "default": "vendor"},
                "is_development_set": {"type": "boolean", "default": False},
                "caveats": {"type": "array", "items": {"type": "string"}},
                "source_url": {"type": "string"},
                "reviews": {"type": ["array", "object"]},
            },
            "required": ["tool_name", "tool_version", "reviews"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    },
]


def _tool_result(payload: Any, is_error: bool = False) -> dict[str, Any]:
    res: dict[str, Any] = {
        "content": [{"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=False)}],
    }
    if is_error:
        res["isError"] = True
    return res


def handle_rpc_message(message: dict[str, Any], client: StormevalClient) -> dict[str, Any] | None:
    req_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        requested_version = params.get("protocolVersion") if isinstance(params, dict) else None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": str(requested_version or PROTOCOL_VERSION),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "stormeval-bench", "version": __version__},
                "instructions": (
                    "StormEval public code review benchmark. Use stormeval_get_prs to fetch benchmark PRs, "
                    "stormeval_get_leaderboard to view scores, and stormeval_submit_run to submit reviews for free sponsored judging."
                ),
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}

    if method == "tools/call":
        name = params.get("name") if isinstance(params, dict) else None
        args = params.get("arguments") if isinstance(params, dict) else {}
        if not isinstance(args, dict):
            args = {}
        try:
            if name == "stormeval_list_tracks":
                result = _tool_result(client.list_tracks())
            elif name == "stormeval_get_prs":
                result = _tool_result(client.get_track_prs(str(args.get("track_id") or "martian-offline-50")))
            elif name == "stormeval_get_leaderboard":
                result = _tool_result(
                    client.get_leaderboard(
                        str(args.get("track_id") or "martian-offline-50"),
                        str(args.get("profile") or "core"),
                    )
                )
            elif name == "stormeval_get_submission":
                sub_id = str(args.get("submission_id") or "").strip()
                if not sub_id:
                    result = _tool_result({"error": "invalid_request", "message": "submission_id is required"}, is_error=True)
                else:
                    result = _tool_result(client.get_submission(sub_id))
            elif name == "stormeval_check_quota":
                result = _tool_result(client.get_quota())
            elif name == "stormeval_submit_run":
                result = _tool_result(
                    client.submit_run(
                        track_id=str(args.get("track_id") or "martian-offline-50"),
                        tool_name=str(args["tool_name"]),
                        tool_version=str(args["tool_version"]),
                        runner_type=str(args.get("runner_type") or "vendor"),
                        is_development_set=bool(args.get("is_development_set", False)),
                        caveats=[str(c) for c in (args.get("caveats") or [])],
                        source_url=str(args["source_url"]) if args.get("source_url") else None,
                        reviews=args["reviews"],
                    )
                )
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {name}"},
                }
        except StormevalApiError as exc:
            result = _tool_result({"error": exc.error, "status": exc.status, "message": exc.message}, is_error=True)
        except Exception as exc:
            result = _tool_result({"error": "tool_error", "message": str(exc)}, is_error=True)
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(client: StormevalClient, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout
    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            out_stream.write(json.dumps(err) + "\n")
            out_stream.flush()
            continue
        if not isinstance(msg, dict):
            continue
        reply = handle_rpc_message(msg, client)
        if reply is not None:
            out_stream.write(json.dumps(reply, ensure_ascii=False) + "\n")
            out_stream.flush()
    return 0
