from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import __version__

DEFAULT_API_BASE = "https://api.mergestorm.ai/api/v1/stormeval"


class StormevalApiError(RuntimeError):
    def __init__(self, status: int, error: str, message: str, payload: Any = None) -> None:
        super().__init__(f"HTTP {status} ({error}): {message}")
        self.status = status
        self.error = error
        self.message = message
        self.payload = payload


def resolve_auth_token(explicit: str | None = None) -> str | None:
    if explicit and explicit.strip():
        return explicit.strip()
    for name in ("STORMEVAL_TOKEN", "MERGESTORM_API_KEY", "GITHUB_TOKEN", "GH_TOKEN"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


class StormevalClient:
    def __init__(
        self,
        api_base: str | None = None,
        token: str | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        resolved_base = (api_base or os.environ.get("STORMEVAL_API_BASE") or DEFAULT_API_BASE).rstrip("/")
        self.api_base = resolved_base
        self.token = resolve_auth_token(token)
        self.timeout_seconds = timeout_seconds

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: dict[str, str] | None = None,
        body: Any = None,
        require_auth: bool = False,
    ) -> Any:
        url = f"{self.api_base}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        headers = {
            "Accept": "application/json",
            "User-Agent": f"stormeval-bench/{__version__}",
        }
        if require_auth:
            if not self.token:
                raise StormevalApiError(
                    401,
                    "missing_token",
                    "Set STORMEVAL_TOKEN, MERGESTORM_API_KEY, or GITHUB_TOKEN (e.g. GITHUB_TOKEN=$(gh auth token)).",
                )
            headers["Authorization"] = f"Bearer {self.token}"
        elif self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        data: bytes | None = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as err:
            raw = err.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
                code = str(parsed.get("error") or "http_error")
                msg = str(parsed.get("message") or raw)
                raise StormevalApiError(err.code, code, msg, parsed) from err
            except json.JSONDecodeError:
                raise StormevalApiError(err.code, "http_error", raw or err.reason) from err

    def list_tracks(self) -> dict[str, Any]:
        return self._request("GET", "/tracks")

    def get_track_prs(self, track_id: str = "martian-offline-50") -> dict[str, Any]:
        return self._request("GET", f"/tracks/{urllib.parse.quote(track_id, safe='')}/prs")

    def get_leaderboard(self, track_id: str = "martian-offline-50", profile: str = "core") -> dict[str, Any]:
        return self._request("GET", "/leaderboard", query={"track": track_id, "profile": profile})

    def get_submission(self, submission_id: str) -> dict[str, Any]:
        return self._request("GET", f"/submissions/{urllib.parse.quote(submission_id, safe='')}")

    def get_submission_raw(self, submission_id: str) -> dict[str, Any]:
        return self._request("GET", f"/submissions/{urllib.parse.quote(submission_id, safe='')}/raw")

    def get_quota(self) -> dict[str, Any]:
        return self._request("GET", "/quota", require_auth=True)

    def submit_run(
        self,
        *,
        tool_name: str,
        tool_version: str,
        reviews: Any,
        track_id: str = "martian-offline-50",
        runner_type: str = "vendor",
        is_development_set: bool = False,
        caveats: list[str] | None = None,
        source_url: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "track_id": track_id,
            "tool_name": tool_name,
            "tool_version": tool_version,
            "runner_type": runner_type,
            "is_development_set": is_development_set,
            "caveats": caveats or [],
            "reviews": reviews,
        }
        if source_url:
            payload["source_url"] = source_url
        return self._request("POST", "/submissions", body=payload, require_auth=True)

    def wait_for_submission(
        self,
        submission_id: str,
        *,
        poll_interval_seconds: float = 5.0,
        timeout_seconds: float = 900.0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_seconds
        while True:
            state = self.get_submission(submission_id)
            if state.get("status") in ("completed", "failed", "budget_exceeded"):
                return state
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for submission {submission_id} (last status: {state.get('status')})")
            time.sleep(poll_interval_seconds)
