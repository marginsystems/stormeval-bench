import unittest

from stormeval_bench.martian import (
    PROFILES,
    assert_vendor_integrity,
    build_pr_lookup,
    derive_pr_key,
    load_golden_prs,
    normalize_url,
    verify_vendor_checksums,
)


class MartianVendorTest(unittest.TestCase):
    def test_vendor_checksums_match(self) -> None:
        results = verify_vendor_checksums()
        self.assertEqual(len(results), 10)
        for rel_path, ok, expected, actual in results:
            self.assertTrue(ok, f"{rel_path}: expected {expected}, got {actual}")
        assert_vendor_integrity()

    def test_golden_pr_and_profile_counts(self) -> None:
        prs = load_golden_prs()
        self.assertEqual(len(prs), 50)
        all_comments = [c for pr in prs for c in pr["comments"]]
        self.assertEqual(len(all_comments), 173)
        self.assertEqual(sum(1 for c in all_comments if c.get("category") in PROFILES["strict"]), 139)
        self.assertEqual(sum(1 for c in all_comments if c.get("category") in PROFILES["core"]), 158)
        self.assertEqual(sum(1 for c in all_comments if c.get("category") in PROFILES["all"]), 173)

    def test_pr_lookup_supports_original_urls_and_keys(self) -> None:
        prs = load_golden_prs()
        lookup = build_pr_lookup(prs)
        pr = lookup[normalize_url("https://github.com/keycloak/keycloak/pull/41249/")]
        self.assertEqual(pr["key"], "keycloak__keycloak-greptile__PR1")
        self.assertEqual(lookup["keycloak__keycloak-greptile__PR1"]["url"], pr["url"])

    def test_derive_pr_key(self) -> None:
        self.assertEqual(
            derive_pr_key("cal_dot_com", "https://github.com/calcom/cal.com/pull/10600"),
            "cal_dot_com__cal.com__PR10600",
        )


if __name__ == "__main__":
    unittest.main()
