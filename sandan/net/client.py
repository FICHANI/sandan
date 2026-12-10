"""
Owner: net/client.py. Axioms: A10, A13, A16.

- SECOND scope boundary (spec §6.5): check literal host, then check resolved
  IP before any HTTP. A stage cannot bypass the gate by constructing its own
  request; this is the client it would have to use.
- WAL is the caller's job (net/baseline.py opens the request act).
- Retries: cfg["retries"] with exponential backoff.
  Timeout → retriable; connect error → conclusive (reachable=False);
  request error → retriable. Exhausted → reachable=None (inconclusive).
- Redirects: never followed here. `result.redirect_target` is set for the
  caller to check with scope.check_url before deciding to re-request.
- Safe request: GET only, `/` by default, no cookies, no auth, no body,
  Accept-Encoding: identity, body read up to cfg["max_input_bytes"].
"""

from __future__ import annotations

import hashlib
import socket
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

from sandan.net.governor import Governor


USER_AGENT = "SANDAN3.2 (authorized probe)"
_TEXTUAL_CT = ("text/", "application/json", "application/xml",
               "application/xhtml", "application/javascript",
               "application/x-www-form-urlencoded")

@dataclass
class ProbeResult:
    host: str
    port: int
    path: str
    method: str = "GET"          # "GET" | "OPTIONS"
    url: str = ""
    ip: str | None = None
    reachable: bool | None = None       # True / False / None (inconclusive)
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    body_sha256: str | None = None
    body_text: str | None = None          # bounded prefix, text content only
    body_bytes: int = 0
    timing_ms: int = 0
    attempts: int = 0
    error: str | None = None
    refused_at: str | None = None       # "scope-host" | "scope-ip" | None
    redirect_target: str | None = None
    truncated: bool = False


class _RetriableFailure(Exception):
    pass


class _ConclusiveFailure(Exception):
    pass


def _build_url(host: str, port: int, path: str, scheme: str | None) -> str:
    if scheme is None:
        scheme = "https" if port == 443 else "http"
    if not path:
        path = "/"
    if not path.startswith("/"):
        path = "/" + path
    if scheme == "https" and port == 443:
        return f"https://{host}{path}"
    if scheme == "http" and port == 80:
        return f"http://{host}{path}"
    return f"{scheme}://{host}:{port}{path}"

build_url = _build_url  # public alias for downstream consumers

def _resolve(host: str, port: int) -> str:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise OSError(f"no addresses for {host}")
    return infos[0][4][0]

def _decode_prefix(raw: bytes, headers: dict[str, str]) -> str | None:
    if not raw:
        return None
    ct = headers.get("content-type", "").lower()
    if ct and not any(ct.startswith(p) for p in _TEXTUAL_CT):
        return None
    # Declared charset (best-effort; no chardet dep).
    charset = None
    for part in ct.split(";"):
        part = part.strip()
        if part.lower().startswith("charset="):
            charset = part.split("=", 1)[1].strip().strip('"').lower()
            break
    if charset:
        try:
            return raw.decode(charset)
        except (LookupError, UnicodeDecodeError):
            pass
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")
    
class SafeClient:
    def __init__(self, cfg, scope, governor: Governor, *, on_event=None):
        self._cfg = cfg
        self._scope = scope
        self._governor = governor
        self._on_event = on_event
        self._timeout = float(cfg.get("timeout", 10))
        self._retries = max(0, int(cfg.get("retries", 3)))
        self._max_bytes = max(1, int(cfg.get("max_input_bytes", 1048576)))
        # Bounded body prefix for text classification (net/oracles.py).
        self._keep_body_prefix = min(
            int(cfg.get("keep_body_prefix", 65536)), self._max_bytes
        )

    def get(self, host: str, port: int, *, path: str = "/",
            scheme: str | None = None) -> ProbeResult:
        return self._request("GET", host, port, path=path, scheme=scheme)

    def options(self, host: str, port: int, *, path: str = "/",
                scheme: str | None = None) -> ProbeResult:
        return self._request("OPTIONS", host, port, path=path, scheme=scheme)

    def _request(self, method: str, host: str, port: int, *,
                 path: str = "/", scheme: str | None = None) -> ProbeResult:
        result = ProbeResult(
            host=host, port=port, path=path, method=method,
            url=_build_url(host, port, path, scheme),
        )

        # 1. Scope — literal host + port (second boundary)
        ok, reason = self._scope.check(host, port, context="client")
        if not ok:
            result.refused_at = "scope-host"
            result.error = reason
            return result

        # 2. DNS resolution (needed for IP-scope rules)
        try:
            result.ip = _resolve(host, port)
        except Exception as e:  # noqa: BLE001
            result.reachable = False
            result.error = f"dns:{type(e).__name__}: {e}"
            return result

        # 3. Scope — resolved IP + port
        ok, reason = self._scope.check_resolved(
            host, result.ip, port, context="client",
        )
        if not ok:
            result.refused_at = "scope-ip"
            result.error = reason
            return result

        # 4. Rate + host concurrency, then attempt with retries
        with self._governor.host_slot(host):
            return self._attempt_with_retries(result)

    # -- retries ---------------------------------------------------------
    def _attempt_with_retries(self, result: ProbeResult) -> ProbeResult:
        backoff = 0.5
        last_err: str | None = None
        for attempt in range(self._retries + 1):
            result.attempts = attempt + 1
            self._governor.wait_rate()
            t0 = time.monotonic()
            try:
                self._do_request(result, t0)
                return result
            except _ConclusiveFailure as e:
                result.reachable = False
                result.error = str(e)
                result.timing_ms = int((time.monotonic() - t0) * 1000)
                return result
            except _RetriableFailure as e:
                last_err = str(e)
                result.timing_ms = int((time.monotonic() - t0) * 1000)
                if attempt >= self._retries:
                    break
                self._emit("retry", url=result.url, attempt=attempt + 1,
                           error=last_err, backoff_s=round(backoff, 3))
                time.sleep(backoff)
                backoff *= 2

        result.reachable = None  # inconclusive after exhaustion
        result.error = last_err or "unknown"
        return result

    def _do_request(self, result: ProbeResult, t0: float) -> None:
        try:
            with httpx.Client(
                timeout=self._timeout,
                follow_redirects=False,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "*/*",
                    "Accept-Encoding": "identity",
                },
            ) as client:
                with client.stream(result.method, result.url) as resp:
                    result.status = resp.status_code
                    result.headers = {
                        k.lower(): v for k, v in resp.headers.items()
                    }

                    if 300 <= resp.status_code < 400:
                        result.redirect_target = resp.headers.get("location")
                        result.reachable = True
                        result.timing_ms = int((time.monotonic() - t0) * 1000)
                        return

                    h = hashlib.sha256()
                    n = 0
                    prefix = bytearray()
                    for chunk in resp.iter_bytes():
                        if n + len(chunk) > self._max_bytes:
                            kept = chunk[: self._max_bytes - n]
                            h.update(kept)
                            n += len(kept)
                            if len(prefix) < self._keep_body_prefix:
                                room = self._keep_body_prefix - len(prefix)
                                prefix.extend(kept[:room])
                            result.truncated = True
                            break
                        h.update(chunk)
                        n += len(chunk)
                        if len(prefix) < self._keep_body_prefix:
                            room = self._keep_body_prefix - len(prefix)
                            prefix.extend(chunk[:room])
                    result.body_sha256 = h.hexdigest()
                    result.body_bytes = n
                    result.body_text = _decode_prefix(bytes(prefix),
                                                     result.headers)
                    result.reachable = True
                    result.timing_ms = int((time.monotonic() - t0) * 1000)

        except httpx.TimeoutException as e:
            raise _RetriableFailure(f"timeout:{type(e).__name__}") from e
        except httpx.ConnectError as e:
            raise _ConclusiveFailure(f"connect:{type(e).__name__}") from e
        except httpx.RequestError as e:
            raise _RetriableFailure(
                f"request:{type(e).__name__}: {e}"
            ) from e

    def _emit(self, event: str, **kwargs) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(event, **kwargs)
        except Exception:
            pass

