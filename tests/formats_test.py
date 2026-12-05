import unittest

from stormeval_bench.formats import build_martian_benchmark_data, parse_reviews_input
from stormeval_bench.martian import load_golden_prs


class FormatsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.prs = load_golden_prs()

    def test_simple_list_format_preserves_inline_then_body_order(self) -> None:
        pr = self.prs[0]
        payload = {
            "tool": "demo-bot",
            "reviews": [
                {
                    "pull_request": pr["url"],
                    "review_body": "Summary body",
                    "inline_comments": [
                        {"path": "a.ts", "line": 10, "body": "First inline"},
                        {"path": "b.ts", "line": 20, "body": "Second inline"},
                    ],
                }
            ],
        }
        tool, normalized, missing = parse_reviews_input(payload, self.prs, allow_partial=False)
        self.assertEqual(tool, "demo-bot")
        self.assertEqual(len(normalized), 50)
        self.assertEqual(len(missing), 49)
        bodies = [c["body"] for c in normalized[pr["key"]]["review_comments"]]
        self.assertEqual(bodies, ["First inline", "Second inline", "Summary body"])

    def test_dataset_dict_format_and_martian_benchmark_data(self) -> None:
        pr = self.prs[0]
        payload = {
            "summary": {"tool": "example-reviewer"},
            "reviews": {
                pr["key"]: {
                    "pull_request": pr["url"],
                    "project": pr["project_name"],
                    "review_body": "PR body",
                    "inline_comments": [{"path": "x.py", "line": 3, "body": "Null bug"}],
                }
            },
        }
        tool, normalized, missing = parse_reviews_input(payload, self.prs, allow_partial=True)
        self.assertEqual(tool, "example-reviewer")
        self.assertEqual(len(normalized), 1)
        self.assertEqual(len(missing), 49)
        bdata = build_martian_benchmark_data(tool, normalized, self.prs)
        self.assertEqual(list(bdata.keys()), [pr["url"]])
        self.assertEqual(len(bdata[pr["url"]]["golden_comments"]), len(pr["comments"]))
        self.assertEqual(bdata[pr["url"]]["reviews"][0]["tool"], "example-reviewer")

    def test_martian_native_format(self) -> None:
        pr = self.prs[1]
        payload = {
            pr["url"]: {
                "golden_comments": pr["comments"],
                "reviews": [
                    {
                        "tool": "native-tool",
                        "review_comments": [{"path": "foo.go", "line": 5, "body": "Race condition"}],
                    }
                ],
            }
        }
        tool, normalized, _ = parse_reviews_input(payload, self.prs, allow_partial=True)
        self.assertEqual(tool, "native-tool")
        self.assertEqual(normalized[pr["key"]]["review_comments"][0]["body"], "Race condition")

    def test_unknown_pr_raises(self) -> None:
        payload = {
            "tool": "demo",
            "reviews": [{"pull_request": "https://github.com/example/nope/pull/999", "review_body": "hi"}],
        }
        with self.assertRaises(ValueError):
            parse_reviews_input(payload, self.prs)


if __name__ == "__main__":
    unittest.main()
