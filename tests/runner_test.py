import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from stormeval_bench.martian import load_golden_prs
from stormeval_bench.runner import BudgetExceededError, run_martian_pipeline
from stormeval_bench.scoring import verify_judged_payload


class _FakeJudgeServer:
    def __init__(self, target_golden_snippet: str, high_cost: bool = False) -> None:
        self.target_golden_snippet = target_golden_snippet
        self.high_cost = high_cost
        self.call_count = 0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> "_FakeJudgeServer":
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                parent.call_count += 1
                system_msg = body["messages"][0]["content"]
                user_msg = body["messages"][1]["content"]

                if "extract code review issues" in system_msg:
                    content = json.dumps({"issues": ["Matches target bug", "Extra false alarm"]})
                elif "group duplicate" in system_msg:
                    content = json.dumps({"groups": [[0], [1]]})
                else:
                    matched = (
                        parent.target_golden_snippet in user_msg
                        and "Matches target bug" in user_msg
                    )
                    content = json.dumps(
                        {
                            "reasoning": "Mock verdict",
                            "match": matched,
                            "confidence": 0.9 if matched else 0.1,
                        }
                    )

                ptok = 500000 if parent.high_cost else 200
                ctok = 100000 if parent.high_cost else 50
                payload = json.dumps(
                    {
                        "id": f"chatcmpl-{parent.call_count}",
                        "object": "chat.completion",
                        "model": body.get("model", "gpt-5.2"),
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": content},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": ptok,
                            "completion_tokens": ctok,
                            "total_tokens": ptok + ctok,
                            "prompt_tokens_details": {"cached_tokens": 0},
                        },
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)


class RunnerEndToEndTest(unittest.TestCase):
    def test_end_to_end_pipeline_runs_unchanged_martian_code(self) -> None:
        prs = load_golden_prs()
        pr = prs[0]
        target_comment = pr["comments"][0]["comment"]
        payload = {
            "tool": "mock-reviewer",
            "reviews": [
                {
                    "pull_request": pr["url"],
                    "review_body": "Found two issues in this pull request that need attention.",
                    "inline_comments": [
                        {"path": "file.ts", "line": 12, "body": "Matches target bug clearly here."}
                    ],
                }
            ],
        }
        with _FakeJudgeServer(target_comment[:40]) as server:
            with tempfile.TemporaryDirectory() as tmp:
                result = run_martian_pipeline(
                    payload,
                    judge="gpt-5.2",
                    base_url=server.base_url,
                    api_key="mock-key",
                    work_dir=Path(tmp),
                    max_usd=3.0,
                    allow_partial=True,
                    quiet=True,
                )
        summary = result["summary"]
        self.assertEqual(summary["tool"], "mock-reviewer")
        self.assertEqual(summary["pull_requests"], 1)
        self.assertEqual(summary["totals"]["all"]["hits"], 1)
        self.assertEqual(summary["totals"]["all"]["false_alarms"], 1)
        self.assertEqual(summary["totals"]["all"]["misses"], len(pr["comments"]) - 1)
        self.assertGreater(summary["metering"]["calls"], 0)

        verified = verify_judged_payload(result, prs)
        self.assertTrue(verified["matches_stored_totals"])

    def test_budget_cap_aborts_pipeline(self) -> None:
        prs = load_golden_prs()
        pr = prs[0]
        payload = {
            "tool": "mock-reviewer",
            "reviews": [
                {
                    "pull_request": pr["url"],
                    "review_body": "This comment is long enough to trigger extraction in Martian step2.",
                    "inline_comments": [],
                }
            ],
        }
        with _FakeJudgeServer("never", high_cost=True) as server:
            with self.assertRaises(BudgetExceededError):
                run_martian_pipeline(
                    payload,
                    judge="gpt-5.2",
                    base_url=server.base_url,
                    api_key="mock-key",
                    max_usd=0.0001,
                    allow_partial=True,
                    quiet=True,
                )


if __name__ == "__main__":
    unittest.main()
