from __future__ import annotations

import gzip
import json
import threading
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

MODEL_PRICING_PER_MILLION: dict[str, tuple[float, float, float]] = {
    "gpt-5.2": (1.75, 0.175, 14.00),
    "openai/gpt-5.2": (1.75, 0.175, 14.00),
    "gpt-4o-mini": (0.15, 0.075, 0.60),
    "openai/gpt-4o-mini": (0.15, 0.075, 0.60),
}

DEFAULT_PRICING_PER_MILLION = (1.75, 0.175, 14.00)

_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
        "accept-encoding",
    }
)


def pricing_for_model(model: str) -> tuple[float, float, float]:
    normalized = model.strip().lower()
    if normalized in MODEL_PRICING_PER_MILLION:
        return MODEL_PRICING_PER_MILLION[normalized]
    for key, rates in MODEL_PRICING_PER_MILLION.items():
        if normalized.startswith(key):
            return rates
    return DEFAULT_PRICING_PER_MILLION


@dataclass
class MeterState:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    estimated_usd: float = 0.0
    budget_exceeded: bool = False

    def snapshot(self) -> dict[str, int | float | bool]:
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cached_tokens": self.cached_tokens,
            "estimated_usd": round(self.estimated_usd, 4),
            "budget_exceeded": self.budget_exceeded,
        }


class MeteringProxy:
    def __init__(
        self,
        upstream_base_url: str,
        model: str,
        max_usd: float | None = None,
        on_budget_exceeded: Callable[[], None] | None = None,
        timeout_seconds: float = 60.0,
    ) -> None:
        self.upstream_base_url = upstream_base_url.rstrip("/")
        self.model = model
        self.max_usd = max_usd
        self.on_budget_exceeded = on_budget_exceeded
        self.timeout_seconds = timeout_seconds
        self.rates = pricing_for_model(model)
        self.lock = threading.Lock()
        self.state = MeterState()
        self._in_flight_reserved = 0.0
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("Proxy is not running")
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def _estimate_reserve(self, body_len: int) -> float:
        in_price, _, out_price = self.rates
        est_in_tokens = (body_len / 3.0) + 256.0
        est_out_tokens = 256.0
        return (est_in_tokens * in_price + est_out_tokens * out_price) / 1_000_000.0

    def _try_reserve(self, reserve: float) -> bool:
        with self.lock:
            if self.state.budget_exceeded:
                return False
            if self.max_usd is not None and (self.state.estimated_usd + self._in_flight_reserved + reserve) > self.max_usd:
                self.state.budget_exceeded = True
                return False
            self._in_flight_reserved += reserve
            return True

    def _decode_body(self, response_bytes: bytes, content_encoding: str) -> bytes:
        enc = content_encoding.lower()
        if "gzip" in enc:
            return gzip.decompress(response_bytes)
        if "deflate" in enc:
            return zlib.decompress(response_bytes)
        return response_bytes

    def _settle(self, reserve: float, response_bytes: bytes | None, content_encoding: str = "") -> bool:
        exceeded_now = False
        prompt_tokens = 0
        completion_tokens = 0
        cached_tokens = 0
        usd = 0.0
        if response_bytes:
            try:
                decoded = self._decode_body(response_bytes, content_encoding)
                parsed = json.loads(decoded.decode("utf-8"))
                usage = parsed.get("usage")
                if isinstance(usage, dict):
                    prompt_tokens = int(usage.get("prompt_tokens") or 0)
                    completion_tokens = int(usage.get("completion_tokens") or 0)
                    details = usage.get("prompt_tokens_details")
                    if isinstance(details, dict):
                        cached_tokens = int(details.get("cached_tokens") or 0)
                    in_price, cached_price, out_price = self.rates
                    uncached = max(0, prompt_tokens - cached_tokens)
                    usd = (uncached * in_price + cached_tokens * cached_price + completion_tokens * out_price) / 1_000_000.0
            except Exception:
                pass
        with self.lock:
            self._in_flight_reserved = max(0.0, self._in_flight_reserved - reserve)
            if response_bytes is not None:
                self.state.calls += 1
                self.state.prompt_tokens += prompt_tokens
                self.state.completion_tokens += completion_tokens
                self.state.cached_tokens += cached_tokens
                self.state.estimated_usd += usd
            if self.max_usd is not None and self.state.estimated_usd >= self.max_usd and not self.state.budget_exceeded:
                self.state.budget_exceeded = True
                exceeded_now = True
        return exceeded_now

    def _build_upstream_url(self, request_path: str) -> str:
        path = request_path
        if self.upstream_base_url.endswith("/v1") and path.startswith("/v1/"):
            path = path[3:]
        elif self.upstream_base_url.endswith("/v1") and path == "/v1":
            path = ""
        if not path.startswith("/"):
            path = "/" + path
        return self.upstream_base_url + path

    def start(self) -> MeteringProxy:
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: object) -> None:
                return

            def _forward(self) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = self.rfile.read(length) if length > 0 else b""
                reserve = proxy._estimate_reserve(len(body))
                if not proxy._try_reserve(reserve):
                    if proxy.on_budget_exceeded is not None:
                        proxy.on_budget_exceeded()
                    payload = json.dumps(
                        {
                            "error": {
                                "message": f"StormEval budget cap (${proxy.max_usd:.2f}) exceeded",
                                "type": "budget_exceeded",
                            }
                        }
                    ).encode("utf-8")
                    self.send_response(402)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                target_url = proxy._build_upstream_url(self.path)
                headers = {
                    k: v
                    for k, v in self.headers.items()
                    if k.lower() not in _HOP_BY_HOP
                }
                headers["Accept-Encoding"] = "identity"
                req = urllib.request.Request(target_url, data=body if body else None, headers=headers, method=self.command)
                status = 502
                resp_headers: list[tuple[str, str]] = []
                resp_body = b""
                resp_encoding = ""
                ok = False
                try:
                    with urllib.request.urlopen(req, timeout=proxy.timeout_seconds) as resp:
                        status = resp.status
                        resp_headers = [(k, v) for k, v in resp.getheaders() if k.lower() not in _HOP_BY_HOP]
                        resp_encoding = resp.headers.get("Content-Encoding", "")
                        resp_body = resp.read()
                        ok = 200 <= status < 300
                except urllib.error.HTTPError as err:
                    status = err.code
                    resp_headers = [(k, v) for k, v in err.headers.items() if k.lower() not in _HOP_BY_HOP] if err.headers else []
                    resp_encoding = err.headers.get("Content-Encoding", "") if err.headers else ""
                    resp_body = err.read()
                except Exception as exc:
                    resp_body = json.dumps({"error": {"message": str(exc)}}).encode("utf-8")
                    resp_headers = [("Content-Type", "application/json")]

                exceeded_now = proxy._settle(reserve, resp_body if ok else None, resp_encoding)
                if exceeded_now and proxy.on_budget_exceeded is not None:
                    proxy.on_budget_exceeded()

                self.send_response(status)
                for k, v in resp_headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(resp_body)

            def do_POST(self) -> None:
                self._forward()

            def do_GET(self) -> None:
                self._forward()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> dict[str, int | float | bool]:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        with self.lock:
            return self.state.snapshot()

    def __enter__(self) -> MeteringProxy:
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.stop()
