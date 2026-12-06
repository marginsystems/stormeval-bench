from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .client import StormevalApiError, StormevalClient
from .formats import load_json_source, parse_reviews_input
from .martian import MARTIAN_COMMIT, MARTIAN_REPO_URL, load_golden_prs, verify_vendor_checksums
from .mcp_server import serve_stdio
from .runner import BudgetExceededError, run_martian_pipeline
from .scoring import format_score_table, verify_judged_payload


def _cmd_tracks(args: argparse.Namespace) -> int:
    client = StormevalClient(api_base=args.api_base)
    data = client.list_tracks()
    tracks = data.get("tracks", [])
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    print(f"{'Track ID':<22} {'Kind':<8} {'PRs':>4} {'Public':>7} {'Held-out':>9} {'Judge':<10} Name")
    print("-" * 84)
    for t in tracks:
        print(
            f"{t['id']:<22} {t['kind']:<8} {t['pr_count']:>4} {t['public_items_count']:>7} "
            f"{t['private_items_count']:>9} {t['default_judge']:<10} {t['name']}"
        )
    return 0


def _cmd_prs(args: argparse.Namespace) -> int:
    track_id = args.track
    if track_id == "martian-offline-50" and not args.api_base:
        prs = load_golden_prs()
        if args.json:
            out = [
                {
                    "key": pr["key"],
                    "project": pr["project"],
                    "project_name": pr["project_name"],
                    "pull_request": pr["url"],
                    "original_url": pr["original_url"],
                    "pr_title": pr["pr_title"],
                    "answer_key_items": len(pr["comments"]),
                }
                for pr in prs
            ]
            print(json.dumps(out, indent=2))
            return 0
        for idx, pr in enumerate(prs, 1):
            print(f"{idx:2d}. [{pr['project_name']:<9}] {pr['url']}  ({len(pr['comments'])} items)")
        print(f"\nTotal: {len(prs)} pull requests, {sum(len(p['comments']) for p in prs)} golden items")
        return 0

    client = StormevalClient(api_base=args.api_base)
    bundle = client.get_track_prs(track_id)
    prs = bundle.get("prs", [])
    track = bundle.get("track", {})
    if args.json:
        print(json.dumps(prs, indent=2))
        return 0
    for idx, pr in enumerate(prs, 1):
        label = pr.get("project_name") or pr.get("language") or pr.get("project") or "PR"
        title = pr.get("pr_title") or ""
        suffix = f"  {title[:64]}" if title else ""
        print(f"{idx:2d}. [{label:<10}] {pr['pull_request']}{suffix}")
    pub = track.get("public_items_count", 0)
    priv = track.get("private_items_count", 0)
    print(f"\nTrack: {track_id} | {len(prs)} pull requests | {pub} public items, {priv} private held-out items")
    return 0


def _cmd_check_vendor(_: argparse.Namespace) -> int:
    results = verify_vendor_checksums()
    failed = 0
    for rel_path, ok, expected, actual in results:
        status = "OK" if ok else "FAIL"
        print(f"[{status}] {rel_path}")
        if not ok:
            print(f"       expected {expected}")
            print(f"       actual   {actual}")
            failed += 1
    print(f"\nUpstream: {MARTIAN_REPO_URL} @ {MARTIAN_COMMIT}")
    if failed:
        print(f"Verification failed: {failed} file(s) mismatch.", file=sys.stderr)
        return 1
    print(f"All {len(results)} vendored Martian files match commit {MARTIAN_COMMIT[:7]} byte-for-byte.")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    payload = load_json_source(args.input)
    prs = load_golden_prs()
    report = verify_judged_payload(payload, prs, tool_override=args.tool)
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    print(format_score_table(report))
    if report["matches_stored_totals"] is True:
        print("\nVerified: recomputed totals match stored summary and Martian's golden answer key.")
    elif report["matches_stored_totals"] is False:
        print("\nMismatch: recomputed totals differ from stored summary!", file=sys.stderr)
        return 2
    else:
        print("\nVerified against Martian's golden answer key.")
    return 0


def _cmd_score(args: argparse.Namespace) -> int:
    payload = load_json_source(args.input)
    try:
        result = run_martian_pipeline(
            payload,
            tool_override=args.tool,
            judge=args.judge,
            base_url=args.base_url,
            work_dir=Path(args.work_dir) if args.work_dir else None,
            max_usd=args.max_usd,
            allow_partial=args.allow_partial,
            structured=args.structured,
            direct=args.direct,
            quiet=args.quiet,
        )
    except BudgetExceededError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 73

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(result["summary"], indent=2))
    else:
        print(format_score_table(result["summary"]))
        print(f"\nJudged output written to: {out_path}")
    return 0


def _cmd_submit(args: argparse.Namespace) -> int:
    payload = load_json_source(args.input)
    reviews_payload = payload["reviews"] if isinstance(payload, dict) and "reviews" in payload else payload
    if args.track == "martian-offline-50":
        prs = load_golden_prs()
        _, normalized, _ = parse_reviews_input(payload, prs, tool_override=args.tool, allow_partial=False)
        reviews_payload = {
            k: {
                "pull_request": v["pull_request"],
                "review_body": v["review_body"],
                "inline_comments": v["inline_comments"],
            }
            for k, v in normalized.items()
        }

    client = StormevalClient(api_base=args.api_base, token=args.token)
    submitted = client.submit_run(
        track_id=args.track,
        tool_name=args.tool,
        tool_version=args.tool_version,
        runner_type=args.runner,
        is_development_set=args.dev_set,
        caveats=args.caveat or [],
        source_url=args.source_url,
        reviews=reviews_payload,
    )

    if args.wait:
        final_state = client.wait_for_submission(
            submitted["submission_id"],
            poll_interval_seconds=args.poll_interval,
            timeout_seconds=args.timeout,
        )
        if args.json:
            print(json.dumps(final_state, indent=2))
            return 0 if final_state.get("status") == "completed" else 1
        print(f"Submission {final_state['id']} finished with status: {final_state['status']}")
        if final_state.get("summary") and isinstance(final_state["summary"].get("totals"), dict):
            summary_view = {
                "tool": final_state.get("tool_slug"),
                "judge": final_state.get("judge_model"),
                **final_state["summary"],
            }
            print("")
            print(format_score_table(summary_view))
        if final_state.get("raw_data_url"):
            print(f"\nRaw data: {final_state['raw_data_url']}")
        return 0 if final_state.get("status") == "completed" else 1

    if args.json:
        print(json.dumps(submitted, indent=2))
        return 0
    print(f"Submitted: {submitted['submission_id']} (status: {submitted['status']})")
    print(f"Track:     {submitted['track_id']} | Judge: {submitted['judge_model']}")
    print(f"Remaining: ${submitted['team_remaining_usd']:.2f} of monthly sponsored budget")
    print(f"Poll:      stormeval-bench status {submitted['submission_id']} --wait")
    print(f"Raw data:  {submitted['raw_data_url']}")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    client = StormevalClient(api_base=args.api_base, token=args.token)
    state = (
        client.wait_for_submission(args.submission_id, poll_interval_seconds=args.poll_interval, timeout_seconds=args.timeout)
        if args.wait
        else client.get_submission(args.submission_id)
    )
    if args.json:
        print(json.dumps(state, indent=2))
        return 0
    print(f"Submission: {state['id']}")
    print(f"Tool:       {state['tool_name']} ({state['tool_version']}) | Runner: {state.get('runner_label', state['runner_type'])}")
    print(f"Track:      {state['track_id']} | Judge: {state['judge_model']} | Status: {state['status']}")
    if state.get("summary") and isinstance(state["summary"].get("totals"), dict):
        print("")
        print(format_score_table({"tool": state["tool_slug"], "judge": state["judge_model"], **state["summary"]}))
    if state.get("error_message"):
        print(f"\nError: {state['error_message']}", file=sys.stderr)
    if state.get("raw_data_url"):
        print(f"\nRaw data: {state['raw_data_url']}")
    return 0


def _cmd_quota(args: argparse.Namespace) -> int:
    client = StormevalClient(api_base=args.api_base, token=args.token)
    quota = client.get_quota()
    if args.json:
        print(json.dumps(quota, indent=2))
        return 0
    print(f"Team:      {quota.get('team_label', quota['team_key'])} ({quota['month_bucket']} UTC)")
    print(f"Settled:   ${quota['team_settled_usd']:.2f}")
    print(f"Reserved:  ${quota['team_reserved_usd']:.2f}")
    print(f"Remaining: ${quota['team_remaining_usd']:.2f} / ${quota['team_cap_usd']:.2f} monthly cap (${quota['run_cap_usd']:.2f}/run hard stop)")
    return 0


def _cmd_leaderboard(args: argparse.Namespace) -> int:
    client = StormevalClient(api_base=args.api_base)
    board = client.get_leaderboard(track_id=args.track, profile=args.profile)
    if args.json:
        print(json.dumps(board, indent=2))
        return 0
    profile = board["profile"]
    rows = board.get("rows", [])
    has_split = any(isinstance(r.get("public_totals"), dict) and isinstance(r.get("private_totals"), dict) for r in rows)
    print(f"StormEval Leaderboard | Track: {board['track_id']} | Profile: {profile}")
    print("")
    if has_split:
        print(f"{'#':>2}  {'Tool':<22} {'Date':<10} {'Runner':<18} {'Found':>5} {'False':>5} {'F1':>6} {'PubF1':>6} {'PrivF1':>6}")
        print("-" * 92)
    else:
        print(f"{'#':>2}  {'Tool':<24} {'Date':<10} {'Runner':<20} {'Found':>5} {'False':>5} {'Prec':>6} {'Rec':>6} {'F1':>6}")
        print("-" * 92)
    for idx, row in enumerate(rows, 1):
        m = row["totals"][profile]
        if has_split:
            pub_f1 = row.get("public_totals", {}).get(profile, {}).get("f1")
            priv_f1 = row.get("private_totals", {}).get(profile, {}).get("f1")
            pub_str = f"{pub_f1:>6.2f}" if isinstance(pub_f1, (int, float)) else "     -"
            priv_str = f"{priv_f1:>6.2f}" if isinstance(priv_f1, (int, float)) else "     -"
            print(
                f"{idx:>2}  {row['tool_name'][:22]:<22} {row['run_date']:<10} {row['runner_label'][:18]:<18} "
                f"{m['hits']:>5} {m['false_alarms']:>5} {m['f1']:>6.2f} {pub_str} {priv_str}"
            )
        else:
            print(
                f"{idx:>2}  {row['tool_name'][:24]:<24} {row['run_date']:<10} {row['runner_label'][:20]:<20} "
                f"{m['hits']:>5} {m['false_alarms']:>5} {m['precision']:>5.1f}% {m['recall']:>5.1f}% {m['f1']:>6.2f}"
            )
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    client = StormevalClient(api_base=args.api_base, token=args.token)
    return serve_stdio(client)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stormeval-bench",
        description="Reproducible code review benchmark runner, submission CLI, and MCP server.",
    )
    parser.add_argument("--version", action="version", version=f"stormeval-bench {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_score = sub.add_parser("score", help="Score a tool's review comments locally on Martian's 50-PR offline set.")
    p_score.add_argument("input", help="Path or URL to review comments JSON (StormEval, dataset.json, or Martian format).")
    p_score.add_argument("--tool", help="Override tool name.")
    p_score.add_argument("--judge", help="Judge model name (default: gpt-5.2 with OPENAI_API_KEY, openai/gpt-5.2 with MARTIAN_API_KEY).")
    p_score.add_argument("--base-url", help="OpenAI-compatible API base URL.")
    p_score.add_argument("--out", default="stormeval-judged.json", help="Output path for the judged JSON file.")
    p_score.add_argument("--work-dir", help="Optional directory to keep Martian's intermediate files for resuming.")
    p_score.add_argument("--max-usd", type=float, default=None, help="Hard spend cap in USD (aborts if reached).")
    p_score.add_argument("--allow-partial", action="store_true", help="Score only the PRs present in input instead of all 50.")
    p_score.add_argument("--structured", action="store_true", help="Pass --structured to Martian's judge step.")
    p_score.add_argument("--direct", action="store_true", help="Bypass the local metering proxy and connect straight to the API.")
    p_score.add_argument("--quiet", action="store_true", help="Suppress stage progress output on stderr.")
    p_score.add_argument("--json", action="store_true", help="Print JSON summary to stdout.")
    p_score.set_defaults(func=_cmd_score)

    p_verify = sub.add_parser("verify", help="Recompute and verify scores from any judged JSON file at $0 cost.")
    p_verify.add_argument("input", help="Path or URL to a judged JSON file (StormEval, dataset.json, or Martian evaluations.json).")
    p_verify.add_argument("--tool", help="Tool slug (required only for multi-tool Martian evaluations.json).")
    p_verify.add_argument("--json", action="store_true", help="Print JSON verification report to stdout.")
    p_verify.set_defaults(func=_cmd_verify)

    p_submit = sub.add_parser("submit", help="Submit review comments to hosted StormEval for free sponsored judging.")
    p_submit.add_argument("input", help="Path or URL to review comments JSON.")
    p_submit.add_argument("--tool", required=True, help="Display name of the reviewed tool.")
    p_submit.add_argument("--tool-version", "--version-tag", dest="tool_version", required=True, help="Version, commit, or release date of the tool.")
    p_submit.add_argument("--runner", choices=["vendor", "third_party", "public_prs"], default="vendor", help="Who ran the tool.")
    p_submit.add_argument("--track", default="martian-offline-50", help="Benchmark track ID (default: martian-offline-50).")
    p_submit.add_argument("--dev-set", action="store_true", help="Mark that these PRs or answer key were used in development.")
    p_submit.add_argument("--caveat", action="append", help="Disclosure note to show on the board row (repeatable).")
    p_submit.add_argument("--source-url", help="Optional URL to tool docs, repo, or write-up.")
    p_submit.add_argument("--wait", action="store_true", help="Wait for judging to finish and print final scores.")
    p_submit.add_argument("--poll-interval", type=float, default=5.0, help="Seconds between status polls when --wait is set.")
    p_submit.add_argument("--timeout", type=float, default=900.0, help="Max wait seconds when --wait is set.")
    p_submit.add_argument("--api-base", help="Hosted StormEval API base URL.")
    p_submit.add_argument("--token", help="Bearer token (Mergestorm API key or GitHub token).")
    p_submit.add_argument("--json", action="store_true", help="Print JSON output.")
    p_submit.set_defaults(func=_cmd_submit)

    p_status = sub.add_parser("status", help="Check the status and scores of a hosted StormEval submission.")
    p_status.add_argument("submission_id", help="Submission UUID.")
    p_status.add_argument("--wait", action="store_true", help="Wait until judging finishes.")
    p_status.add_argument("--poll-interval", type=float, default=5.0, help="Seconds between polls.")
    p_status.add_argument("--timeout", type=float, default=900.0, help="Max wait seconds.")
    p_status.add_argument("--api-base", help="Hosted StormEval API base URL.")
    p_status.add_argument("--token", help="Optional Bearer token.")
    p_status.add_argument("--json", action="store_true", help="Print JSON output.")
    p_status.set_defaults(func=_cmd_status)

    p_quota = sub.add_parser("quota", help="Check your team's remaining monthly sponsored StormEval budget.")
    p_quota.add_argument("--api-base", help="Hosted StormEval API base URL.")
    p_quota.add_argument("--token", help="Bearer token (Mergestorm API key or GitHub token).")
    p_quota.add_argument("--json", action="store_true", help="Print JSON output.")
    p_quota.set_defaults(func=_cmd_quota)

    p_board = sub.add_parser("leaderboard", help="Display the public StormEval leaderboard.")
    p_board.add_argument("--track", default="martian-offline-50", help="Track ID (default: martian-offline-50).")
    p_board.add_argument("--profile", choices=["strict", "core", "all"], default="core", help="Scoring profile.")
    p_board.add_argument("--api-base", help="Hosted StormEval API base URL.")
    p_board.add_argument("--json", action="store_true", help="Print JSON output.")
    p_board.set_defaults(func=_cmd_leaderboard)

    p_mcp = sub.add_parser("mcp", help="Run the StormEval stdio MCP server.")
    p_mcp.add_argument("--api-base", help="Hosted StormEval API base URL.")
    p_mcp.add_argument("--token", help="Bearer token (or set STORMEVAL_TOKEN / MERGESTORM_API_KEY / GITHUB_TOKEN).")
    p_mcp.set_defaults(func=_cmd_mcp)

    p_tracks = sub.add_parser("tracks", help="List active StormEval benchmark tracks (Martian + monthly Fresh cohorts).")
    p_tracks.add_argument("--api-base", help="Hosted StormEval API base URL.")
    p_tracks.add_argument("--json", action="store_true", help="Print JSON output.")
    p_tracks.set_defaults(func=_cmd_tracks)

    p_prs = sub.add_parser("prs", help="List pull requests in a StormEval track (offline Martian 50 or hosted Fresh cohort).")
    p_prs.add_argument("--track", default="martian-offline-50", help="Track ID (default: martian-offline-50).")
    p_prs.add_argument("--api-base", help="Hosted StormEval API base URL (required only to override default for Fresh tracks).")
    p_prs.add_argument("--json", action="store_true", help="Print PR manifest as JSON.")
    p_prs.set_defaults(func=_cmd_prs)

    p_check = sub.add_parser("check-vendor", help="Verify SHA-256 integrity of vendored Martian pipeline files.")
    p_check.set_defaults(func=_cmd_check_vendor)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except StormevalApiError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
