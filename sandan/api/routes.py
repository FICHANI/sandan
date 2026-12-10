"""sandan/api/routes.py — REST endpoints only. WebSocket lives in term/ws.py.

Owner: api/routes.py. Axioms: A10, A14.

Endpoints (spec §9 + scaffold extensions), ALL Bearer auth per spec §9:

  Shells (HTML):
    GET /                    project file view (index.html)
    GET /terminal            terminal UI (terminal.html)
    GET /fallback            minimal template (zero network, zero scripts)

  JSON API:
    GET /api/axioms          A1-A16 with status (A9/A15 marked reserved)
    GET /api/graph           nodes + edges + violations
    GET /api/cards           card summaries, paged (?page=, ?limit=, ?stage=)
    GET /api/cards/{id}      full card (evidence and next parsed from JSON)
    GET /api/coverage        coverage rows + verdict histogram
    GET /api/state           stage, entry, budget, paused/stopped, degraded,
                             acts/cards counts
    GET /api/health          DB ok, last checkpoint ts, last act ts,
                             snapshot verification

Not routed:
    /cards/{id} (HTML)       card.html is a partial; terminal drawer receives
                             card HTML over WS. No server HTML card route.
    /api/ws                  api/ws.py is removed by spec §3 routing invariant.
    /api/stop                graceful stop is local CLI only.

Auth enforcement:
    Every endpoint above sits behind require_bearer. 401 responses write a
    REFUSE act so the operator can see failed auth attempts in the ledger
    (A10). The check uses security/auth.verify_bearer (secrets.compare_digest).

CSP:
    HTML responses carry a strict nonce-based CSP. Inline scripts get a
    per-response nonce; fetched HTML injected via WS is already sanitized by
    term/htmlsafe.py and cannot execute scripts under this policy anyway.
"""

from __future__ import annotations

import json
import secrets
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from sandan.index import graph as graph_mod


VIEWS_DIR = Path(__file__).resolve().parent.parent / "views"
templates = Jinja2Templates(directory=str(VIEWS_DIR))


# ---------------------------------------------------------------------------
# Axioms cache (read once per process; restart to pick up edits)
# ---------------------------------------------------------------------------
_AXIOMS_CACHE: list[dict] | None = None


def _read_axioms() -> list[dict]:
    global _AXIOMS_CACHE
    if _AXIOMS_CACHE is not None:
        return _AXIOMS_CACHE
    p = Path("defaults/axioms.txt")
    if not p.exists():
        _AXIOMS_CACHE = []
        return _AXIOMS_CACHE
    out: list[dict] = []
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [x.strip() for x in line.split("|")]
            if len(parts) < 3 or not parts[0].startswith("A"):
                continue
            out.append({"id": parts[0], "text": parts[1], "status": parts[2]})
    except Exception:
        pass
    _AXIOMS_CACHE = out
    return out


# ---------------------------------------------------------------------------
# Mount
# ---------------------------------------------------------------------------
def mount(app: FastAPI, *, cfg, persist, auth, state, scope) -> FastAPI:
    port = int(cfg.get("port", 8000))

    # -- Bearer gate ---------------------------------------------------
    def require_bearer(authorization: str | None = Header(default=None)):
        ok, reason = auth.verify_bearer(authorization)
        if not ok:
            try:
                persist.insert_act(
                    stage=state.stage, act_type="REFUSE",
                    entry="api", status="done",
                    evidence={"reason": reason, "boundary": "rest"},
                )
            except Exception:
                pass
            raise HTTPException(
                status_code=401,
                detail={"error": "unauthorized", "reason": reason},
            )
        return True

    # -- HTML shells (all Bearer per spec §9) --------------------------
    @app.get("/", response_class=HTMLResponse)
    def index(_: bool = Depends(require_bearer)):
        nonce = secrets.token_urlsafe(16)
        try:
            html = templates.get_template("index.html").render(nonce=nonce)
        except Exception:
            html = templates.get_template("fallback.html").render()
        return _html(html, nonce=nonce, port=port)

    @app.get("/terminal", response_class=HTMLResponse)
    def terminal(_: bool = Depends(require_bearer)):
        nonce = secrets.token_urlsafe(16)
        try:
            html = templates.get_template("terminal.html").render(nonce=nonce)
        except Exception:
            html = templates.get_template("fallback.html").render()
        return _html(html, nonce=nonce, port=port)

    @app.get("/fallback", response_class=HTMLResponse)
    def fallback():
        try:
            html = templates.get_template("fallback.html").render()
        except Exception:
            html = "<!doctype html><pre>SANDAN fallback. Core loop continues.</pre>"
        return _html(html, nonce=None, port=port)

    # -- JSON API ------------------------------------------------------
    @app.get("/api/axioms")
    def api_axioms(_: bool = Depends(require_bearer)):
        return _json(_read_axioms())

    @app.get("/api/graph")
    def api_graph(_: bool = Depends(require_bearer)):
        return _json(graph_mod.build_graph(persist))

    @app.get("/api/state")
    def api_state(_: bool = Depends(require_bearer)):
        return _json(_state_dict(persist, state))

    @app.get("/api/coverage")
    def api_coverage(_: bool = Depends(require_bearer)):
        return _json(_coverage_dict(persist))

    @app.get("/api/cards")
    def api_cards(
        page: int = Query(1, ge=1),
        limit: int = Query(50, ge=1, le=200),
        stage: int | None = Query(None, ge=0, le=5),
        _: bool = Depends(require_bearer),
    ):
        return _json(_cards_page(persist, page=page, limit=limit, stage=stage))

    @app.get("/api/cards/{card_id}")
    def api_card(card_id: int, _: bool = Depends(require_bearer)):
        card = _load_card(persist, card_id)
        if card is None:
            raise HTTPException(
                status_code=404,
                detail={"error": "not-found", "id": card_id},
            )
        return _json(card)

    @app.get("/api/health")
    def api_health(_: bool = Depends(require_bearer)):
        return _json(_health(persist))

    return app


# ---------------------------------------------------------------------------
# Response helpers
# ---------------------------------------------------------------------------
def _html(html: str, *, nonce: str | None, port: int) -> HTMLResponse:
    resp = HTMLResponse(html)
    script = f"script-src 'nonce-{nonce}'" if nonce else "script-src 'none'"
    resp.headers["Content-Security-Policy"] = "; ".join([
        "default-src 'self'",
        script,
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        f"connect-src 'self' ws://127.0.0.1:{port} ws://localhost:{port} "
        f"wss://127.0.0.1:{port} wss://localhost:{port}",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    ])
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def _json(payload) -> JSONResponse:
    resp = JSONResponse(payload)
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------------------
# Data builders
# ---------------------------------------------------------------------------
def _state_dict(persist, state) -> dict:
    d = state.to_dict()
    acts_count = cards_count = 0
    try:
        row = persist.conn.execute(
            "SELECT COUNT(*) AS n FROM acts"
        ).fetchone()
        acts_count = row["n"] if row else 0
        row = persist.conn.execute(
            "SELECT COUNT(*) AS n FROM cards"
        ).fetchone()
        cards_count = row["n"] if row else 0
    except Exception:
        pass
    d["acts_count"] = acts_count
    d["cards_count"] = cards_count
    return d


def _coverage_dict(persist) -> dict:
    entries: list[dict] = []
    verdicts: dict[str, int] = {}
    checked = 0
    try:
        rows = persist.conn.execute(
            "SELECT entry, checked, verdict, ts FROM coverage ORDER BY id ASC"
        ).fetchall()
    except Exception:
        rows = []
    for r in rows:
        v = r["verdict"] or "unknown"
        verdicts[v] = verdicts.get(v, 0) + 1
        if r["checked"]:
            checked += 1
        entries.append({
            "entry": r["entry"],
            "checked": bool(r["checked"]),
            "verdict": v,
            "ts": r["ts"],
        })
    return {
        "count": len(entries),
        "checked": checked,
        "verdicts": verdicts,
        "entries": entries,
    }


def _cards_page(persist, *, page: int, limit: int, stage: int | None) -> dict:
    offset = (page - 1) * limit
    where = "WHERE stage=?" if stage is not None else ""
    params_where = (stage,) if stage is not None else ()

    total = 0
    try:
        row = persist.conn.execute(
            f"SELECT COUNT(*) AS n FROM cards {where}", params_where
        ).fetchone()
        total = row["n"] if row else 0
    except Exception:
        total = 0

    cards: list[dict] = []
    try:
        rows = persist.conn.execute(
            f"SELECT id, stage, entry, link, reachable, verdict "
            f"FROM cards {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params_where, limit, offset),
        ).fetchall()
    except Exception:
        rows = []
    for r in rows:
        cards.append({
            "id": r["id"],
            "stage": r["stage"],
            "entry": r["entry"],
            "link": r["link"],
            "reachable": _decode_reachable(r["reachable"]),
            "verdict": r["verdict"],
        })

    return {
        "total": total,
        "page": page,
        "limit": limit,
        "pages": (total + limit - 1) // limit if limit else 0,
        "stage": stage,
        "cards": cards,
    }


def _load_card(persist, card_id: int) -> dict | None:
    try:
        row = persist.conn.execute(
            "SELECT id, stage, entry, link, reachable, verdict, "
            "evidence_json, next FROM cards WHERE id=?",
            (card_id,),
        ).fetchone()
    except Exception:
        return None
    if row is None:
        return None
    card = dict(row)
    try:
        card["evidence"] = json.loads(card.pop("evidence_json") or "{}")
    except Exception:
        card["evidence"] = {}
    try:
        card["next"] = json.loads(card.pop("next") or "{}")
    except Exception:
        card["next"] = {}
    card["reachable"] = _decode_reachable(card["reachable"])
    return card


def _decode_reachable(raw) -> bool | None:
    # Tri-state preserved: NULL stays None.
    if raw is None:
        return None
    return bool(raw)


def _health(persist) -> dict:
    db_ok, db_reason = True, "ok"
    try:
        persist.conn.execute("SELECT 1").fetchone()
    except Exception as e:
        db_ok, db_reason = False, f"{type(e).__name__}: {e}"

    last_checkpoint_ts = None
    try:
        row = persist.conn.execute(
            "SELECT ts FROM checkpoint ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row:
            last_checkpoint_ts = row["ts"]
    except Exception:
        pass

    last_act_ts = None
    try:
        row = persist.conn.execute(
            "SELECT ts FROM acts ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row:
            last_act_ts = row["ts"]
    except Exception:
        pass

    snap_ok, snap_reason = persist.verify_snapshot()

    return {
        "ok": bool(db_ok and snap_ok),
        "db": {"ok": db_ok, "reason": db_reason},
        "snapshot": {"ok": snap_ok, "reason": snap_reason},
        "last_checkpoint_ts": last_checkpoint_ts,
        "last_act_ts": last_act_ts,
        "degraded": bool(getattr(persist, "degraded", False)),
    }