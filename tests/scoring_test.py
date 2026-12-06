import unittest

from stormeval_bench.martian import load_golden_prs
from stormeval_bench.scoring import (
    aggregate_judgements,
    build_pr_judgement,
    compute_metrics,
    format_score_table,
    verify_judged_payload,
)


class ScoringTest(unittest.TestCase):
    def test_compute_metrics_matches_published_core_numbers(self) -> None:
        m = compute_metrics(103, 56, 55)
        self.assertEqual(m["items"], 158)
        self.assertEqual(m["precision"], 64.78)
        self.assertEqual(m["recall"], 65.19)
        self.assertEqual(m["f1"], 64.98)
        self.assertEqual(m["f2"], 65.11)

    def test_build_and_verify_pr_judgement(self) -> None:
        prs = load_golden_prs()
        pr = prs[0]
        first_gold = pr["comments"][0]
        rest_gold = pr["comments"][1:]
        cands = [
            {"text": "Issue matching golden 0"},
            {"text": "Duplicate of golden 0"},
            {"text": "Unrelated concern"},
        ]
        groups = [[0, 1], [2]]
        ev = {
            "skipped": False,
            "errors": [],
            "errors_count": 0,
            "total_candidates": 3,
            "total_golden": len(pr["comments"]),
            "tp": 1,
            "fp": 1,
            "fn": len(rest_gold),
            "true_positives": [
                {
                    "golden_comment": first_gold["comment"],
                    "severity": first_gold.get("severity"),
                    "category": first_gold.get("category"),
                    "matched_candidate": "Issue matching golden 0",
                    "confidence": 0.95,
                    "reasoning": "Same bug",
                }
            ],
            "false_positives": [{"candidate": "Unrelated concern"}],
            "false_negatives": [
                {
                    "golden_comment": g["comment"],
                    "severity": g.get("severity"),
                    "category": g.get("category"),
                }
                for g in rest_gold
            ],
        }
        j = build_pr_judgement(pr, "test-tool", "gpt-5.2", cands, groups, ev)
        self.assertEqual(j["candidates"][0]["verdict"], "hit")
        self.assertEqual(j["candidates"][1]["verdict"], "hit")
        self.assertEqual(j["candidates"][2]["verdict"], "false alarm")

        agg = aggregate_judgements({pr["key"]: j}, [pr])
        verified = verify_judged_payload({"summary": {"tool": "test-tool", "totals": agg["totals"]}, "judgements": {pr["key"]: j}}, prs)
        self.assertTrue(verified["verified_against_golden_key"])
        self.assertTrue(verified["matches_stored_totals"])
        self.assertEqual(verified["totals"]["all"]["hits"], 1)
        self.assertEqual(verified["totals"]["all"]["false_alarms"], 1)

    def test_format_score_table_renders_public_and_private_split(self) -> None:
        overall = compute_metrics(28, 7, 12)
        pub = compute_metrics(15, 3, 5)
        priv = compute_metrics(13, 4, 7)
        text = format_score_table(
            {
                "tool": "acme-reviewer",
                "judge": "gpt-5.2",
                "pull_requests": 40,
                "totals": {"strict": overall, "core": overall, "all": overall},
                "public_totals": {"strict": pub, "core": pub, "all": pub},
                "private_totals": {"strict": priv, "core": priv, "all": priv},
            }
        )
        self.assertIn("Split breakdown (Core):", text)
        self.assertIn("Public key:", text)
        self.assertIn("Private key:", text)


if __name__ == "__main__":
    unittest.main()
