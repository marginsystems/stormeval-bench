import io
import json
import unittest
from contextlib import redirect_stdout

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


if __name__ == "__main__":
    unittest.main()
