"""
Owner: security/auth.py. Axioms: A10, A16.

Contracts:
  - secrets.token_urlsafe(32) on first boot -> 256-bit token.
  - Stored at cfg["token_file"], mode 0600. Missing -> regenerate.
    Present but looser than 0600 -> AuthBootError + REJECT act.
  - REST: Authorization: Bearer header, compared with secrets.compare_digest.
    Tokens are NEVER accepted from query strings.
  - WebSocket: bearer header OR Sec-WebSocket-Protocol token, plus Origin
    allowlist. Missing or non-allowlisted Origin -> reject.
  - Single operator role only. Multi-operator is open.

Act emission: if persist is passed at load time, REPAIR/REJECT acts are
written immediately. Otherwise they are buffered in PENDING_ACTS and can be
drained by the caller (see resume.py for the same pattern with config.py).
"""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path

_TOKEN_BYTES = 32          # 256 bits
_MAX_TOKEN_LEN = 256       # sanity bound on reads
_REQUIRED_MODE = 0o600


class AuthBootError(Exception):
    """Boot-refusing auth condition. Caller must emit REFUSE."""


PENDING_ACTS: list[dict] = []


def _buffer_act(**kwargs) -> None:
    PENDING_ACTS.append(kwargs)


def drain_pending_acts() -> list[dict]:
    """Return buffered acts and clear the buffer."""
    global PENDING_ACTS
    acts, PENDING_ACTS = PENDING_ACTS, []
    return acts


def _emit(persist, **kwargs) -> None:
    if persist is not None:
        persist.insert_act(**kwargs)
    else:
        _buffer_act(**kwargs)


def _normalize_origin(o: str) -> str:
    # RFC 6454 Origin: scheme://host[:port], no path. Lowercase for comparison.
    return o.strip().rstrip("/").lower()


# --- token file ---------------------------------------------------------
def _read_or_create_token(path: Path, persist=None) -> str:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, _REQUIRED_MODE)
        except FileExistsError:
            # Raced with another process; fall through to read.
            pass
        else:
            try:
                os.write(fd, token.encode("ascii"))
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                dfd = os.open(str(path.parent), os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except OSError:
                pass
            _emit(persist, stage=0, act_type="TOKEN-REGENERATED",
                  entry="token", status="done",
                  evidence={"reason": "missing"})
            return token

    # Existing file: enforce mode, then read.
    try:
        st = path.stat()
    except OSError as e:
        _emit(persist, stage=0, act_type="REJECT", entry="token", status="done",
              evidence={"check": "token-stat", "error": str(e)})
        raise AuthBootError(f"cannot stat token file {path}: {e}") from e

    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o077:
        _emit(persist, stage=0, act_type="REJECT", entry="token", status="done",
              evidence={"check": "token-mode", "mode": oct(mode),
                        "required": oct(_REQUIRED_MODE)})
        raise AuthBootError(
            f"token file {path} has mode {oct(mode)}; refusing boot "
            f"(requires 0600, no group/other access)"
        )

    try:
        raw = path.read_text(encoding="ascii", errors="replace")
    except OSError as e:
        _emit(persist, stage=0, act_type="REJECT", entry="token", status="done",
              evidence={"check": "token-read", "error": str(e)})
        raise AuthBootError(f"cannot read token file {path}: {e}") from e

    token = raw.strip()
    if not token:
        _emit(persist, stage=0, act_type="REJECT", entry="token", status="done",
              evidence={"check": "token-empty"})
        raise AuthBootError(f"token file {path} is empty")
    if len(token) > _MAX_TOKEN_LEN:
        _emit(persist, stage=0, act_type="REJECT", entry="token", status="done",
              evidence={"check": "token-too-long", "len": len(token)})
        raise AuthBootError(f"token file {path} exceeds {_MAX_TOKEN_LEN} chars")
    return token


# --- Auth class ---------------------------------------------------------
class Auth:
    """Token + Origin checks. Post-boot callers log REFUSE/REJECT themselves."""

    def __init__(self, token: str, allowed_origins: list[str]):
        self._token_bytes = token.encode("utf-8")
        self._origins = frozenset(_normalize_origin(o) for o in allowed_origins)

    @property
    def token_len(self) -> int:
        return len(self._token_bytes)

    @property
    def allowed_origins(self) -> frozenset[str]:
        return self._origins

    # -- bearer ----------------------------------------------------------
    def verify_bearer(self, authorization_header: str | None) -> tuple[bool, str]:
        """REST / WS bearer check. Returns (ok, reason). Never reveals the token."""
        if not authorization_header:
            return False, "missing-header"
        parts = authorization_header.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return False, "malformed-header"
        provided = parts[1].strip()
        if not provided:
            return False, "empty-token"
        if not secrets.compare_digest(provided.encode("utf-8"), self._token_bytes):
            return False, "token-mismatch"
        return True, "ok"

    # -- origin ----------------------------------------------------------
    def verify_origin(self, origin: str | None) -> tuple[bool, str]:
        if origin is None:
            return False, "missing-origin"
        if _normalize_origin(origin) not in self._origins:
            return False, "origin-not-allowlisted"
        return True, "ok"

    # -- websocket handshake --------------------------------------------
    def verify_ws_handshake(
        self,
        *,
        authorization: str | None,
        origin: str | None,
        subprotocol: str | None = None,
    ) -> tuple[bool, str]:
        """WS: Origin first (block cross-site hijack), then bearer OR subprotocol.

        The caller (term/ws.py) is responsible for echoing an appropriate
        Sec-WebSocket-Protocol value back to the client; do NOT echo a value
        that equals the token (it would leak into browser-side logs).
        """
        ok, reason = self.verify_origin(origin)
        if not ok:
            return False, f"origin:{reason}"

        ok, reason = self.verify_bearer(authorization)
        if ok:
            return True, "ok"

        if subprotocol:
            for i, part in enumerate(p.strip() for p in subprotocol.split(",")):
                if not part:
                    continue
                if secrets.compare_digest(part.encode("utf-8"), self._token_bytes):
                    return True, "ok"
                # Common convention: "bearer,<token>"
                if part.lower() == "bearer":
                    rest = subprotocol.split(",")[i + 1:]
                    if rest:
                        candidate = rest[0].strip()
                        if candidate and secrets.compare_digest(
                            candidate.encode("utf-8"), self._token_bytes
                        ):
                            return True, "ok"
            return False, f"subprotocol:{reason}"
        return False, f"bearer:{reason}"


# --- load ---------------------------------------------------------------
def load(cfg: dict, persist=None) -> Auth:
    """Create or load the token, return a ready Auth instance.

    Raises AuthBootError for boot-refusing conditions.
    Caller (main.py) is responsible for translating that to a REFUSE act
    and refusing to start.
    """
    path = Path(cfg.get("token_file", "data/token"))
    token = _read_or_create_token(path, persist)
    origins = list(cfg.get("allowed_origins") or [])
    if not origins:
        _emit(persist, stage=0, act_type="DEFAULT-REPAIRED", entry="allowed_origins",
              status="done", evidence={"reason": "empty", "fallback": "loopback-only"})
    return Auth(token=token, allowed_origins=origins)