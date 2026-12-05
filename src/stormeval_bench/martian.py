from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlparse

MARTIAN_REPO_URL = "https://github.com/withmartian/code-review-benchmark"
MARTIAN_COMMIT = "e616e849755441da38f18bf3adba2c9583b03803"

PROJECT_NAMES: dict[str, str] = {
    "cal_dot_com": "Cal.com",
    "discourse": "Discourse",
    "grafana": "Grafana",
    "keycloak": "Keycloak",
    "sentry": "Sentry",
}

PROFILES: dict[str, tuple[str, ...]] = {
    "strict": ("bug", "security", "concurrency", "data", "api"),
    "core": ("bug", "security", "concurrency", "data", "api", "perf", "test_gap", "doc_defect"),
    "all": (
        "bug",
        "security",
        "concurrency",
        "data",
        "api",
        "perf",
        "test_gap",
        "doc_defect",
        "style",
        "speculative",
    ),
}

SEVERITIES: tuple[str, ...] = ("Critical", "High", "Medium", "Low")

_PR_URL_PATTERN = re.compile(r"^/([^/]+)/([^/]+)/pull/(\d+)$")


def vendor_dir() -> Path:
    return Path(__file__).resolve().parent / "vendor" / "martian"


def normalize_url(raw: str) -> str:
    cleaned = raw.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path}"
    return cleaned


def derive_pr_key(project: str, url: str) -> str:
    parsed = urlparse(normalize_url(url))
    match = _PR_URL_PATTERN.match(parsed.path)
    if not match:
        raise ValueError(f"Cannot derive pull request key from URL: {url}")
    _, repo_name, number = match.groups()
    return f"{project}__{repo_name}__PR{number}"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_vendor_checksums() -> list[tuple[str, bool, str, str]]:
    root = vendor_dir()
    sums_path = root / "SHA256SUMS"
    if not sums_path.exists():
        raise FileNotFoundError(f"Vendor checksum manifest missing: {sums_path}")
    results: list[tuple[str, bool, str, str]] = []
    for raw_line in sums_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        expected, rel_path = line.split(None, 1)
        target = root / rel_path
        if not target.exists():
            results.append((rel_path, False, expected, "MISSING"))
            continue
        actual = sha256_file(target)
        results.append((rel_path, actual == expected, expected, actual))
    return results


def assert_vendor_integrity() -> None:
    failures = [item for item in verify_vendor_checksums() if not item[1]]
    if failures:
        details = ", ".join(f"{path} (expected {exp[:12]}, got {act[:12]})" for path, _, exp, act in failures)
        raise RuntimeError(f"Vendored Martian files failed SHA-256 verification: {details}")


def load_golden_prs() -> list[dict]:
    golden_dir = vendor_dir() / "golden_comments"
    prs: list[dict] = []
    for project in sorted(PROJECT_NAMES):
        file_path = golden_dir / f"{project}.json"
        entries = json.loads(file_path.read_text(encoding="utf-8"))
        for entry in entries:
            url = entry["url"]
            key = derive_pr_key(project, url)
            prs.append(
                {
                    "key": key,
                    "project": project,
                    "project_name": PROJECT_NAMES[project],
                    "url": url,
                    "original_url": entry.get("original_url"),
                    "pr_title": entry.get("pr_title", ""),
                    "comments": entry.get("comments", []),
                }
            )
    prs.sort(key=lambda item: item["key"])
    return prs


def build_pr_lookup(prs: list[dict]) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for pr in prs:
        index[normalize_url(pr["url"])] = pr
        index[pr["key"]] = pr
        if pr.get("original_url"):
            index[normalize_url(pr["original_url"])] = pr
    return index
