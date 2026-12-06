import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from stormeval_bench.cli import main


class CliTest(unittest.TestCase):
    def test_check_vendor_succeeds(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["check-vendor"])
        self.assertEqual(code, 0)
        self.assertIn("All 10 vendored Martian files match", buf.getvalue())

    def test_prs_json_returns_50_entries(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(["prs", "--json"])
        self.assertEqual(code, 0)
        rows = json.loads(buf.getvalue())
        self.assertEqual(len(rows), 50)
        self.assertEqual(sum(r["answer_key_items"] for r in rows), 173)

    def test_tracks_and_remote_fresh_prs(self) -> None:
        fake_tracks = {
            "tracks": [
                {
                    "id": "fresh-2026-12",
                    "name": "Fresh 2026-12",
                    "kind": "fresh",
                    "pr_count": 40,
                    "public_items_count": 20,
                    "private_items_count": 20,
                    "default_judge": "gpt-5.2",
                }
            ]
        }
        fake_prs = {
            "track": fake_tracks["tracks"][0],
            "prs": [
                {
                    "key": "fresh-2026-12:org/ts-repo#42",
                    "project": "typescript",
                    "project_name": "TypeScript",
                    "pull_request": "https://github.com/org/ts-repo/pull/42",
                    "pr_title": "Fix race condition",
                }
            ],
        }
        with patch("stormeval_bench.cli.StormevalClient.list_tracks", return_value=fake_tracks), patch(
            "stormeval_bench.cli.StormevalClient.get_track_prs", return_value=fake_prs
        ):
            t_buf = io.StringIO()
            with redirect_stdout(t_buf):
                self.assertEqual(main(["tracks"]), 0)
            self.assertIn("fresh-2026-12", t_buf.getvalue())

            p_buf = io.StringIO()
            with redirect_stdout(p_buf):
                self.assertEqual(main(["prs", "--track", "fresh-2026-12"]), 0)
            self.assertIn("https://github.com/org/ts-repo/pull/42", p_buf.getvalue())
            self.assertIn("20 public items, 20 private held-out items", p_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
