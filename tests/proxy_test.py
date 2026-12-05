import gzip
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from openai import OpenAI

from stormeval_bench.proxy import MeteringProxy


class _MockOpenAI:
    def __init__(self, prompt_tokens: int = 1000, completion_tokens: int = 200, gzip_body: bool = False) -> None:
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.gzip_body = gzip_body
        self.requests: list[dict] = []
        self.accept_encodings: list[str] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> "_MockOpenAI":
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                parent.requests.append(body)
                parent.accept_encodings.append(self.headers.get("Accept-Encoding", ""))
                payload = json.dumps(
                    {
                        "id": "chatcmpl-test",
                        "object": "chat.completion",
                        "model": body.get("model", "gpt-5.2"),
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": '{"issues": ["bug"]}'},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": parent.prompt_tokens,
                            "completion_tokens": parent.completion_tokens,
                            "total_tokens": parent.prompt_tokens + parent.completion_tokens,
                            "prompt_tokens_details": {"cached_tokens": 0},
                        },
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                if parent.gzip_body:
                    payload = gzip.compress(payload)
                    self.send_header("Content-Encoding", "gzip")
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


class ProxyTest(unittest.TestCase):
    def test_proxy_forwards_untouched_and_meters_usage(self) -> None:
        with _MockOpenAI(prompt_tokens=1000, completion_tokens=500) as upstream:
            with MeteringProxy(upstream.base_url, model="gpt-5.2", max_usd=1.0) as proxy:
                client = OpenAI(api_key="test-key", base_url=proxy.base_url)
                res = client.chat.completions.create(
                    model="gpt-5.2",
                    messages=[{"role": "user", "content": "hello"}],
                    temperature=0.0,
                )
                self.assertEqual(res.choices[0].message.content, '{"issues": ["bug"]}')
            snap = proxy.state.snapshot()
            self.assertEqual(snap["calls"], 1)
            self.assertEqual(snap["prompt_tokens"], 1000)
            self.assertEqual(snap["completion_tokens"], 500)
            self.assertGreater(snap["estimated_usd"], 0.0)
            self.assertFalse(snap["budget_exceeded"])
            self.assertEqual(upstream.requests[0]["temperature"], 0.0)

    def test_proxy_enforces_budget_cap(self) -> None:
        triggered = []
        with _MockOpenAI(prompt_tokens=1000, completion_tokens=500) as upstream:
            with MeteringProxy(
                upstream.base_url,
                model="gpt-5.2",
                max_usd=0.0001,
                on_budget_exceeded=lambda: triggered.append(True),
            ) as proxy:
                client = OpenAI(api_key="test-key", base_url=proxy.base_url, max_retries=0)
                with self.assertRaises(Exception):
                    client.chat.completions.create(
                        model="gpt-5.2",
                        messages=[{"role": "user", "content": "hello"}],
                    )
            self.assertTrue(proxy.state.budget_exceeded)
            self.assertEqual(len(triggered), 1)
            self.assertEqual(len(upstream.requests), 0)

    def test_proxy_meters_gzipped_upstream_responses(self) -> None:
        with _MockOpenAI(prompt_tokens=2000, completion_tokens=400, gzip_body=True) as upstream:
            with MeteringProxy(upstream.base_url, model="gpt-5.2", max_usd=1.0) as proxy:
                client = OpenAI(api_key="test-key", base_url=proxy.base_url)
                res = client.chat.completions.create(
                    model="gpt-5.2",
                    messages=[{"role": "user", "content": "hello"}],
                )
                self.assertEqual(res.choices[0].message.content, '{"issues": ["bug"]}')
            snap = proxy.state.snapshot()
            self.assertEqual(snap["calls"], 1)
            self.assertEqual(snap["prompt_tokens"], 2000)
            self.assertEqual(snap["completion_tokens"], 400)
            self.assertGreater(snap["estimated_usd"], 0.008)
            self.assertEqual(upstream.accept_encodings, ["identity"])


if __name__ == "__main__":
    unittest.main()
