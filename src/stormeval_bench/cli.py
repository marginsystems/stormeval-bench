from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .formats import load_json_source
from .martian import MARTIAN_COMMIT, MARTIAN_REPO_URL, load_golden_prs, verify_vendor_checksums
from .runner import BudgetExceededError, run_martian_pipeline
from .scoring import format_score_table, verify_judged_payload


def _cmd_prs(args: argparse.Namespace) -> int:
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stormeval-bench",
        description="Reproducible code review benchmark runner using Martian's unchanged MIT evaluation pipeline.",
    )
    parser.add_argument("--version", action="version", version=f"stormeval-bench {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_score = sub.add_parser("score", help="Score a tool's review comments on Martian's 50-PR offline set.")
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

    p_prs = sub.add_parser("prs", help="List the 50 pull requests in Martian's offline set.")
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
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
