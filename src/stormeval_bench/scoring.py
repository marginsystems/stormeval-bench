from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from .martian import PROFILES, PROJECT_NAMES, SEVERITIES, build_pr_lookup, normalize_url


def compute_metrics(hits: int, false_alarms: int, misses: int) -> dict[str, Any]:
    precision = hits / (hits + false_alarms) if (hits + false_alarms) else 0.0
    recall = hits / (hits + misses) if (hits + misses) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    f2 = 5 * precision * recall / (4 * precision + recall) if (4 * precision + recall) else 0.0
    return {
        "items": hits + misses,
        "hits": hits,
        "false_alarms": false_alarms,
        "misses": misses,
        "precision": round(100 * precision, 2),
        "recall": round(100 * recall, 2),
        "f1": round(100 * f1, 2),
        "f2": round(100 * f2, 2),
    }


def profiles_of(category: str | None) -> list[str]:
    if not category:
        return []
    return [name for name, allowed in PROFILES.items() if category in allowed]


def build_pr_judgement(
    pr: dict[str, Any],
    tool: str,
    judge: str,
    cands: list[dict[str, Any]],
    groups: list[list[int]] | None,
    ev: dict[str, Any],
) -> dict[str, Any]:
    texts = [c["text"] for c in cands if c.get("text")]
    if ev.get("skipped"):
        raise ValueError(f"{pr['url']}: evaluation was skipped")
    if ev.get("errors") or ev.get("errors_count"):
        raise ValueError(f"{pr['url']}: judge recorded {ev.get('errors_count')} error(s)")

    gold = pr["comments"]
    gold_texts = [g["comment"] for g in gold]
    gold_meta = {g["comment"]: g for g in gold}

    fp_texts = [x["candidate"] for x in ev.get("false_positives", [])]
    matched_for: dict[str, list[int]] = defaultdict(list)
    for tp in ev.get("true_positives", []):
        matched_for[tp["matched_candidate"]].append(gold_texts.index(tp["golden_comment"]))

    sibling: set[str] = set()
    for grp in groups or []:
        members = {texts[i] for i in grp if 0 <= i < len(texts)}
        if members & set(matched_for):
            sibling |= members - set(matched_for)

    candidates: list[dict[str, Any]] = []
    for idx, text in enumerate(texts):
        if text in fp_texts:
            verdict = "false alarm"
            basis = "matched no answer-key item"
        elif text in matched_for:
            verdict = "hit"
            basis = "matched answer-key item"
        elif text in sibling:
            verdict = "hit"
            basis = "duplicate of a candidate that matched an answer-key item"
        else:
            verdict = "hit"
            basis = (
                "judged a match, directly or through a duplicate, for an answer-key item "
                "that another candidate matched with higher confidence; the benchmark does not count it as a false alarm"
            )
        entry: dict[str, Any] = {"index": idx, "text": text, "verdict": verdict, "basis": basis}
        if text in matched_for:
            entry["answer_key_items"] = sorted(matched_for[text])
        candidates.append(entry)

    hits: list[dict[str, Any]] = []
    for tp in ev.get("true_positives", []):
        g = gold_meta[tp["golden_comment"]]
        cat = tp.get("category") or g.get("category")
        sev = tp.get("severity") or g.get("severity")
        hits.append(
            {
                "answer_key_index": gold_texts.index(tp["golden_comment"]),
                "answer_key_item": tp["golden_comment"],
                "severity": sev,
                "category": cat,
                "profiles": profiles_of(cat),
                "matched_candidate_index": texts.index(tp["matched_candidate"]) if tp["matched_candidate"] in texts else -1,
                "matched_candidate": tp["matched_candidate"],
                "confidence": tp.get("confidence"),
                "reasoning": tp.get("reasoning"),
            }
        )
    hits.sort(key=lambda item: item["answer_key_index"])

    missed: list[dict[str, Any]] = []
    for fn in ev.get("false_negatives", []):
        g = gold_meta[fn["golden_comment"]]
        cat = fn.get("category") or g.get("category")
        sev = fn.get("severity") or g.get("severity")
        missed.append(
            {
                "answer_key_index": gold_texts.index(fn["golden_comment"]),
                "answer_key_item": fn["golden_comment"],
                "severity": sev,
                "category": cat,
                "profiles": profiles_of(cat),
            }
        )
    missed.sort(key=lambda item: item["answer_key_index"])

    counts: dict[str, dict[str, int]] = {}
    for prof, allowed in PROFILES.items():
        counts[prof] = {
            "items": sum(1 for g in gold if g.get("category") in allowed),
            "hits": sum(1 for h in hits if prof in h["profiles"]),
            "false_alarms": ev.get("fp", 0),
            "misses": sum(1 for m in missed if prof in m["profiles"]),
        }

    return {
        "pull_request": pr["url"],
        "project": pr["project_name"],
        "tool": tool,
        "judge": judge,
        "answer_key_items": len(gold),
        "candidates": candidates,
        "hits": hits,
        "missed": missed,
        "duplicate_groups": groups or [],
        "counts": counts,
    }


def aggregate_judgements(judgements: dict[str, dict[str, Any]], prs: list[dict[str, Any]]) -> dict[str, Any]:
    pr_by_key = {pr["key"]: pr for pr in prs}
    totals_raw = {prof: Counter() for prof in PROFILES}
    by_project_raw: dict[str, Counter] = defaultdict(Counter)
    by_sev_raw = {sev: Counter() for sev in SEVERITIES}
    total_candidates = 0
    scored_prs = 0

    for key, j in judgements.items():
        pr = pr_by_key[key]
        scored_prs += 1
        total_candidates += len(j.get("candidates", []))
        gold = pr["comments"]
        gold_by_text = {g["comment"]: g for g in gold}
        fp = j["counts"]["core"]["false_alarms"]

        for prof, allowed in PROFILES.items():
            hits_count = sum(1 for h in j.get("hits", []) if (h.get("category") or gold_by_text.get(h["answer_key_item"], {}).get("category")) in allowed)
            misses_count = sum(1 for m in j.get("missed", []) if (m.get("category") or gold_by_text.get(m["answer_key_item"], {}).get("category")) in allowed)
            totals_raw[prof]["hits"] += hits_count
            totals_raw[prof]["misses"] += misses_count
            totals_raw[prof]["false_alarms"] += fp

        pc = by_project_raw[pr["project"]]
        pc["prs"] += 1
        pc["hits"] += sum(1 for h in j.get("hits", []) if h.get("category") in PROFILES["core"])
        pc["misses"] += sum(1 for m in j.get("missed", []) if m.get("category") in PROFILES["core"])
        pc["false_alarms"] += fp

        for h in j.get("hits", []):
            if h.get("category") in PROFILES["core"] and h.get("severity") in by_sev_raw:
                by_sev_raw[h["severity"]]["hits"] += 1
                by_sev_raw[h["severity"]]["items"] += 1
        for m in j.get("missed", []):
            if m.get("category") in PROFILES["core"] and m.get("severity") in by_sev_raw:
                by_sev_raw[m["severity"]]["items"] += 1

    totals = {
        prof: compute_metrics(c["hits"], c["false_alarms"], c["misses"])
        for prof, c in totals_raw.items()
    }
    core_by_project = {
        proj: {
            "name": PROJECT_NAMES[proj],
            "pull_requests": c["prs"],
            **compute_metrics(c["hits"], c["false_alarms"], c["misses"]),
        }
        for proj, c in sorted(by_project_raw.items())
    }
    core_by_severity = {
        sev: {
            "items": c["items"],
            "hits": c["hits"],
            "misses": c["items"] - c["hits"],
            "recall": round(100 * c["hits"] / c["items"], 2) if c["items"] else None,
        }
        for sev, c in by_sev_raw.items()
    }
    return {
        "pull_requests": scored_prs,
        "candidates": total_candidates,
        "totals": totals,
        "core_by_project": core_by_project,
        "core_by_severity": core_by_severity,
    }


def verify_judged_payload(
    payload: dict[str, Any],
    prs: list[dict[str, Any]],
    tool_override: str | None = None,
) -> dict[str, Any]:
    lookup = build_pr_lookup(prs)

    if isinstance(payload.get("judgements"), dict):
        rebuilt: dict[str, dict[str, Any]] = {}
        tool_name: str | None = tool_override
        judge_name: str | None = None
        for key, entry in payload["judgements"].items():
            ident = entry.get("pull_request") or key
            pr = lookup.get(ident) or lookup.get(normalize_url(str(ident)))
            if pr is None:
                raise ValueError(f"Unknown pull request in judgements: {ident}")
            gold = pr["comments"]
            gold_texts = [g["comment"] for g in gold]
            gold_meta = {g["comment"]: g for g in gold}

            hit_items = [h["answer_key_item"] for h in entry.get("hits", [])]
            missed_items = [m["answer_key_item"] for m in entry.get("missed", [])]
            if sorted(hit_items + missed_items) != sorted(gold_texts):
                raise ValueError(f"{pr['url']}: hits + missed do not match Martian's golden answer key")

            fp_candidates = [c for c in entry.get("candidates", []) if c.get("verdict") == "false alarm"]
            fp_count = len(fp_candidates)
            if "counts" in entry and entry["counts"].get("core", {}).get("false_alarms") != fp_count:
                raise ValueError(
                    f"{pr['url']}: false alarm count mismatch between candidates ({fp_count}) and counts"
                )

            normalized_hits = []
            for h in entry.get("hits", []):
                g = gold_meta[h["answer_key_item"]]
                normalized_hits.append(
                    {
                        **h,
                        "category": g.get("category"),
                        "severity": g.get("severity"),
                        "profiles": profiles_of(g.get("category")),
                    }
                )
            normalized_missed = []
            for m in entry.get("missed", []):
                g = gold_meta[m["answer_key_item"]]
                normalized_missed.append(
                    {
                        **m,
                        "category": g.get("category"),
                        "severity": g.get("severity"),
                        "profiles": profiles_of(g.get("category")),
                    }
                )
            rebuilt[pr["key"]] = {
                **entry,
                "hits": normalized_hits,
                "missed": normalized_missed,
                "counts": {
                    prof: {
                        "items": sum(1 for g in gold if g.get("category") in allowed),
                        "hits": sum(1 for h in normalized_hits if prof in h["profiles"]),
                        "false_alarms": fp_count,
                        "misses": sum(1 for m in normalized_missed if prof in m["profiles"]),
                    }
                    for prof, allowed in PROFILES.items()
                },
            }
            tool_name = tool_name or entry.get("tool")
            judge_name = judge_name or entry.get("judge")

        agg = aggregate_judgements(rebuilt, prs)
        stored_summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else payload
        stored_totals = stored_summary.get("totals") if isinstance(stored_summary, dict) else None
        matches_stored = stored_totals == agg["totals"] if stored_totals is not None else None
        return {
            "tool": tool_name or (stored_summary.get("tool") if isinstance(stored_summary, dict) else "unknown"),
            "judge": judge_name or (stored_summary.get("judge") if isinstance(stored_summary, dict) else "unknown"),
            "verified_against_golden_key": True,
            "matches_stored_totals": matches_stored,
            **agg,
        }

    discovered_tools: set[str] = set()
    for entry in payload.values():
        if isinstance(entry, dict):
            discovered_tools.update(entry.keys())
    tool_name = tool_override
    if tool_name is None:
        if len(discovered_tools) == 1:
            tool_name = next(iter(discovered_tools))
        else:
            raise ValueError(f"Multiple tools found in evaluations file; pass --tool to select one: {', '.join(sorted(discovered_tools))}")

    rebuilt_eval: dict[str, dict[str, Any]] = {}
    for raw_url, tools_map in payload.items():
        if not isinstance(tools_map, dict) or tool_name not in tools_map:
            continue
        ev = tools_map[tool_name]
        if ev.get("skipped"):
            continue
        pr = lookup.get(raw_url) or lookup.get(normalize_url(raw_url))
        if pr is None:
            raise ValueError(f"Unknown pull request in evaluations file: {raw_url}")
        gold_meta = {g["comment"]: g for g in pr["comments"]}
        hits = [
            {
                "answer_key_item": t["golden_comment"],
                "category": t.get("category") or gold_meta.get(t["golden_comment"], {}).get("category"),
                "severity": t.get("severity") or gold_meta.get(t["golden_comment"], {}).get("severity"),
                "profiles": profiles_of(t.get("category") or gold_meta.get(t["golden_comment"], {}).get("category")),
            }
            for t in ev.get("true_positives", [])
        ]
        missed = [
            {
                "answer_key_item": f["golden_comment"],
                "category": f.get("category") or gold_meta.get(f["golden_comment"], {}).get("category"),
                "severity": f.get("severity") or gold_meta.get(f["golden_comment"], {}).get("severity"),
                "profiles": profiles_of(f.get("category") or gold_meta.get(f["golden_comment"], {}).get("category")),
            }
            for f in ev.get("false_negatives", [])
        ]
        fp_count = ev.get("fp", 0)
        rebuilt_eval[pr["key"]] = {
            "pull_request": pr["url"],
            "project": pr["project_name"],
            "candidates": [{} for _ in range(ev.get("total_candidates", 0))],
            "hits": hits,
            "missed": missed,
            "counts": {
                prof: {
                    "items": sum(1 for g in pr["comments"] if g.get("category") in allowed),
                    "hits": sum(1 for h in hits if prof in h["profiles"]),
                    "false_alarms": fp_count,
                    "misses": sum(1 for m in missed if prof in m["profiles"]),
                }
                for prof, allowed in PROFILES.items()
            },
        }
    agg = aggregate_judgements(rebuilt_eval, prs)
    return {
        "tool": tool_name,
        "judge": "from-evaluations",
        "verified_against_golden_key": True,
        "matches_stored_totals": None,
        **agg,
    }


def format_score_table(summary: dict[str, Any]) -> str:
    lines: list[str] = []
    tool = summary.get("tool", "unknown")
    judge = summary.get("judge", "unknown")
    prs_count = summary.get("pull_requests", 0)
    lines.append(f"Tool: {tool} | Judge: {judge} | PRs: {prs_count}")
    lines.append("")
    lines.append(f"{'Profile':<10} {'Items':>6} {'Found':>6} {'False':>6} {'Missed':>7} {'Prec':>7} {'Recall':>7} {'F1':>7} {'F2':>7}")
    lines.append("-" * 70)
    for prof in ("strict", "core", "all"):
        m = summary["totals"][prof]
        label = "Core *" if prof == "core" else prof.capitalize()
        lines.append(
            f"{label:<10} {m['items']:>6} {m['hits']:>6} {m['false_alarms']:>6} {m['misses']:>7} "
            f"{m['precision']:>6.2f}% {m['recall']:>6.2f}% {m['f1']:>7.2f} {m['f2']:>7.2f}"
        )

    if isinstance(summary.get("public_totals"), dict) and isinstance(summary.get("private_totals"), dict):
        pub_core = summary["public_totals"].get("core")
        priv_core = summary["private_totals"].get("core")
        if isinstance(pub_core, dict) and isinstance(priv_core, dict):
            lines.append("")
            lines.append("Split breakdown (Core):")
            lines.append(
                f"  Public key:   {pub_core['hits']}/{pub_core['items']} found, "
                f"{pub_core['false_alarms']} FA, P {pub_core['precision']:.2f}%, "
                f"R {pub_core['recall']:.2f}%, F1 {pub_core['f1']:.2f}"
            )
            lines.append(
                f"  Private key:  {priv_core['hits']}/{priv_core['items']} found, "
                f"{priv_core['false_alarms']} FA, P {priv_core['precision']:.2f}%, "
                f"R {priv_core['recall']:.2f}%, F1 {priv_core['f1']:.2f}"
            )

    if summary.get("core_by_project"):
        lines.append("")
        lines.append("Core by project:")
        lines.append(f"  {'Project':<14} {'PRs':>4} {'Found':>6} {'False':>6} {'Missed':>7} {'Prec':>7} {'Recall':>7} {'F1':>7}")
        for _, m in sorted(summary["core_by_project"].items(), key=lambda kv: -kv[1]["f1"]):
            lines.append(
                f"  {m['name']:<14} {m['pull_requests']:>4} {m['hits']:>6} {m['false_alarms']:>6} {m['misses']:>7} "
                f"{m['precision']:>6.2f}% {m['recall']:>6.2f}% {m['f1']:>7.2f}"
            )

    if summary.get("core_by_severity"):
        lines.append("")
        sev_parts = []
        for sev in SEVERITIES:
            s = summary["core_by_severity"].get(sev)
            if s and s["items"]:
                sev_parts.append(f"{sev} {s['hits']}/{s['items']} ({s['recall']:.1f}%)")
        if sev_parts:
            lines.append("Core recall by severity: " + ", ".join(sev_parts))

    metering = summary.get("metering")
    if isinstance(metering, dict) and metering.get("calls"):
        lines.append("")
        lines.append(
            f"Judge API calls: {metering['calls']} | "
            f"Tokens: {metering['prompt_tokens']:,} in ({metering['cached_tokens']:,} cached) / "
            f"{metering['completion_tokens']:,} out | "
            f"Estimated cost: ${metering['estimated_usd']:.4f}"
        )
    return "\n".join(lines)
