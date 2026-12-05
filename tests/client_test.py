import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from stormeval_bench.client import StormevalApiError, StormevalClient


class _MockStormevalServer:
    def __init__(self) -> None:
        self.last_auth: str | None = None
        self.last_body: dict | None = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/api/v1/stormeval"

    def __enter__(self) -> "_MockStormevalServer":
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return

            def _send(self, status: int, data: dict) -> None:
                body = json.dumps(data).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                parent.last_auth = self.headers.get("Authorization")
                if self.path.startswith("/api/v1/stormeval/tracks"):
                    self._send(200, {"tracks": [{"id": "martian-offline-50"}]})
                elif self.path.startswith("/api/v1/stormeval/leaderboard"):
                    self._send(200, {"track_id": "martian-offline-50", "profile": "core", "rows": []})
                elif self.path.startswith("/api/v1/stormeval/quota"):
                    if not parent.last_auth:
                        self._send(401, {"error": "unauthorized", "message": "Missing token"})
                    else:
                        self._send(200, {"team_remaining_usd": 7.0, "team_cap_usd": 10.0})
                elif self.path.startswith("/api/v1/stormeval/submissions/"):
                    self._send(200, {"id": "abc", "status": "completed"})
                else:
                    self._send(404, {"error": "not_found", "message": "not found"})

            def do_POST(self) -> None:
                parent.last_auth = self.headers.get("Authorization")
                length = int(self.headers.get("Content-Length", "0"))
                parent.last_body = json.loads(self.rfile.read(length).decode("utf-8"))
                if parent.last_auth != "Bearer ok-token":
                    self._send(401, {"error": "unauthorized", "message": "Bad token"})
                    return
                self._send(202, {"submission_id": "sub-123", "status": "queued"})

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


class ClientTest(unittest.TestCase):
    def test_client_reads_and_submits(self) -> None:
        with _MockStormevalServer() as server:
            client = StormevalClient(api_base=server.base_url, token="ok-token")
            self.assertEqual(client.list_tracks()["tracks"][0]["id"], "martian-offline-50")
            self.assertEqual(client.get_quota()["team_remaining_usd"], 7.0)
            submitted = client.submit_run(tool_name="Acme", tool_version="1.0", reviews=[])
            self.assertEqual(submitted["submission_id"], "sub-123")
            self.assertEqual(server.last_auth, "Bearer ok-token")
            self.assertEqual(client.wait_for_submission("abc")["status"], "completed")

    def test_client_raises_api_error_on_missing_token(self) -> None:
        with _MockStormevalServer() as server:
            client = StormevalClient(api_base=server.base_url, token=None)
            client.token = None
            with self.assertRaises(StormevalApiError) as ctx:
                client.get_quota()
            self.assertEqual(ctx.exception.status, 401)


if __name__ == "__main__":
    unittest.main()
