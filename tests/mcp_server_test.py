import io
import json
import unittest

from stormeval_bench.client import StormevalClient
from stormeval_bench.mcp_server import TOOL_DEFINITIONS, serve_stdio


class _StubClient(StormevalClient):
    def __init__(self) -> None:
        super().__init__(api_base="http://127.0.0.1:9/api/v1/stormeval", token="stub")

    def list_tracks(self) -> dict:
        return {"tracks": [{"id": "martian-offline-50"}]}

    def get_leaderboard(self, track_id: str = "martian-offline-50", profile: str = "core") -> dict:
        return {"track_id": track_id, "profile": profile, "rows": [{"tool_slug": "mergestorm-vortex-swarm"}]}

    def submit_run(self, **kwargs: object) -> dict:
        return {"submission_id": "sub-999", "status": "queued", "tool_name": kwargs["tool_name"]}


class McpServerTest(unittest.TestCase):
    def test_stdio_initialize_list_and_call_tools(self) -> None:
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "stormeval_get_leaderboard", "arguments": {"track_id": "martian-offline-50", "profile": "core"}},
            },
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "stormeval_submit_run",
                    "arguments": {"tool_name": "Acme", "tool_version": "2.0", "reviews": []},
                },
            },
        ]
        stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
        stdout = io.StringIO()
        code = serve_stdio(_StubClient(), stdin=stdin, stdout=stdout)
        self.assertEqual(code, 0)

        responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(responses), 4)
        self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "stormeval-bench")
        self.assertEqual(len(responses[1]["result"]["tools"]), len(TOOL_DEFINITIONS))
        lb_text = responses[2]["result"]["content"][0]["text"]
        self.assertIn("mergestorm-vortex-swarm", lb_text)
        sub_text = responses[3]["result"]["content"][0]["text"]
        self.assertIn("sub-999", sub_text)


if __name__ == "__main__":
    unittest.main()
