from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .formats import build_martian_benchmark_data, parse_reviews_input
from .martian import MARTIAN_COMMIT, MARTIAN_REPO_URL, assert_vendor_integrity, load_golden_prs, vendor_dir
from .proxy import MeteringProxy
from .scoring import aggregate_judgements, build_pr_judgement

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MARTIAN_BASE_URL = "https://api.withmartian.com/v1"
DEFAULT_OPENAI_JUDGE = "gpt-5.2"
DEFAULT_MARTIAN_JUDGE = "openai/gpt-5.2"


class BudgetExceededError(RuntimeError):
    def __init__(self, max_usd: float, spent_usd: float) -> None:
        super().__init__(f"Judge budget cap ${max_usd:.2f} reached (estimated spend ${spent_usd:.4f})")
        self.max_usd = max_usd
        self.spent_usd = spent_usd


def sanitize_model_name(model: str) -> str:
    return model.strip().replace("/", "_")


def resolve_judge_config(
    judge: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> tuple[str, str, str]:
    env_openai = os.environ.get("OPENAI_API_KEY")
    env_martian = os.environ.get("MARTIAN_API_KEY")

    if api_key:
        resolved_key = api_key
        resolved_base = base_url or os.environ.get("MARTIAN_BASE_URL") or DEFAULT_OPENAI_BASE_URL
        resolved_judge = judge or os.environ.get("MARTIAN_MODEL") or (
            DEFAULT_MARTIAN_JUDGE if "withmartian.com" in resolved_base else DEFAULT_OPENAI_JUDGE
        )
        return resolved_key, resolved_base, resolved_judge

    if env_openai and not (base_url and "withmartian.com" in base_url):
        resolved_base = base_url or DEFAULT_OPENAI_BASE_URL
        resolved_judge = judge or DEFAULT_OPENAI_JUDGE
        return env_openai, resolved_base, resolved_judge

    if env_martian:
        resolved_base = base_url or os.environ.get("MARTIAN_BASE_URL", DEFAULT_MARTIAN_BASE_URL)
        resolved_judge = judge or os.environ.get("MARTIAN_MODEL", DEFAULT_MARTIAN_JUDGE)
        return env_martian, resolved_base, resolved_judge

    raise ValueError("Set OPENAI_API_KEY (or MARTIAN_API_KEY) to run the benchmark judge.")


def run_martian_pipeline(
    payload: Any,
    *,
    tool_override: str | None = None,
    judge: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    work_dir: Path | None = None,
    max_usd: float | None = None,
    allow_partial: bool = False,
    structured: bool = False,
    direct: bool = False,
    quiet: bool = False,
) -> dict[str, Any]:
    assert_vendor_integrity()
    prs = load_golden_prs()
    tool, normalized_reviews, missing_keys = parse_reviews_input(
        payload,
        prs,
        tool_override=tool_override,
        allow_partial=allow_partial,
    )
    resolved_key, upstream_base_url, resolved_judge = resolve_judge_config(
        judge=judge,
        base_url=base_url,
        api_key=api_key,
    )

    benchmark_data = build_martian_benchmark_data(tool, normalized_reviews, prs)
    scored_prs = [pr for pr in prs if pr["key"] in normalized_reviews]

    temp_ctx = tempfile.TemporaryDirectory(prefix="stormeval-bench-") if work_dir is None else None
    active_work_dir = Path(temp_ctx.name) if temp_ctx is not None else work_dir
    assert active_work_dir is not None
    active_work_dir.mkdir(parents=True, exist_ok=True)

    results_dir = active_work_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "benchmark_data.json").write_text(
        json.dumps(benchmark_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    active_proc_lock = threading.Lock()
    active_proc: dict[str, subprocess.Popen[str] | None] = {"proc": None}

    def terminate_active() -> None:
        with active_proc_lock:
            proc = active_proc["proc"]
            if proc is not None and proc.poll() is None:
                proc.terminate()

    use_proxy = (not direct) or (max_usd is not None)
    proxy: MeteringProxy | None = None
    effective_base_url = upstream_base_url
    if use_proxy:
        proxy = MeteringProxy(
            upstream_base_url=upstream_base_url,
            model=resolved_judge,
            max_usd=max_usd,
            on_budget_exceeded=terminate_active,
        ).start()
        effective_base_url = proxy.base_url

    vendor_path = str(vendor_dir())
    existing_pypath = os.environ.get("PYTHONPATH", "")
    pypath = f"{vendor_path}{os.pathsep}{existing_pypath}" if existing_pypath else vendor_path

    env = dict(os.environ)
    env["PYTHONPATH"] = pypath
    env["MARTIAN_API_KEY"] = resolved_key
    env["MARTIAN_BASE_URL"] = effective_base_url
    env["MARTIAN_MODEL"] = resolved_judge

    stages: list[tuple[str, list[str]]] = [
        ("extract", ["code_review_benchmark.step2_extract_comments", "--tool", tool]),
        ("dedup", ["code_review_benchmark.step2_5_dedup_candidates", "--tool", tool]),
        (
            "judge",
            ["code_review_benchmark.step3_judge_comments", "--tool", tool] + (["--structured"] if structured else []),
        ),
    ]

    metering: dict[str, int | float | bool] | None = None
    try:
        for stage_name, mod_args in stages:
            if not quiet:
                print(f"[stormeval-bench] Running Martian stage: {stage_name} ({resolved_judge})...", file=sys.stderr, flush=True)
            cmd = [sys.executable, "-m", *mod_args]
            proc = subprocess.Popen(
                cmd,
                cwd=str(active_work_dir),
                env=env,
                stdout=subprocess.DEVNULL if quiet else sys.stderr,
                stderr=subprocess.DEVNULL if quiet else sys.stderr,
                text=True,
            )
            with active_proc_lock:
                active_proc["proc"] = proc
            returncode = proc.wait()
            with active_proc_lock:
                active_proc["proc"] = None
            if proxy is not None and proxy.state.budget_exceeded:
                assert max_usd is not None
                raise BudgetExceededError(max_usd, proxy.state.estimated_usd)
            if returncode != 0:
                raise RuntimeError(f"Martian stage '{stage_name}' exited with status {returncode}")

        model_dir = results_dir / sanitize_model_name(resolved_judge)
        candidates_file = model_dir / "candidates.json"
        dedup_file = model_dir / "dedup_groups.json"
        evals_file = model_dir / "evaluations.json"

        all_cands = json.loads(candidates_file.read_text(encoding="utf-8")) if candidates_file.exists() else {}
        all_groups = json.loads(dedup_file.read_text(encoding="utf-8")) if dedup_file.exists() else {}
        if not evals_file.exists():
            raise RuntimeError(f"Martian evaluation output missing: {evals_file}")
        all_evals = json.loads(evals_file.read_text(encoding="utf-8"))

        judgements: dict[str, dict[str, Any]] = {}
        public_reviews: dict[str, dict[str, Any]] = {}
        for pr in scored_prs:
            url = pr["url"]
            key = pr["key"]
            review = normalized_reviews[key]
            public_reviews[key] = {
                "pull_request": review["pull_request"],
                "project": review["project"],
                "review_body": review["review_body"],
                "inline_comments": review["inline_comments"],
            }
            if url in all_cands and tool in all_cands[url]:
                cands_list = all_cands[url][tool]
            else:
                cands_list = [{"text": c["body"]} for c in review["review_comments"] if c.get("body")]
            groups = all_groups.get(url, {}).get(tool)
            ev = all_evals.get(url, {}).get(tool)
            if ev is None:
                raise RuntimeError(f"Missing evaluation output for {url}")
            judgements[key] = build_pr_judgement(pr, tool, resolved_judge, cands_list, groups, ev)

        agg = aggregate_judgements(judgements, scored_prs)
    finally:
        if proxy is not None:
            metering = proxy.stop()
        if temp_ctx is not None:
            temp_ctx.cleanup()

    summary: dict[str, Any] = {
        "schema_version": "stormeval-bench/v1",
        "benchmark": "martian-offline-50",
        "benchmark_repository": MARTIAN_REPO_URL,
        "martian_commit": MARTIAN_COMMIT,
        "tool": tool,
        "judge": resolved_judge,
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "missing_pull_requests": len(missing_keys),
        **agg,
    }
    if metering is not None:
        summary["metering"] = metering

    return {
        "summary": summary,
        "reviews": public_reviews,
        "judgements": judgements,
    }
