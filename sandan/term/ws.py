"""
Owner: term/ws.py. Axioms: A10, A12, A16.

Mounted exactly once (routing invariant; api/ws.py is removed).
Handshake gate: security/auth.verify_ws_handshake — Origin allowlist first,
then bearer or Sec-WebSocket-Protocol token. On failure: REFUSE act, close 1008.

Wire protocol (JSON both directions):
  client → server:  plain text line  OR  {"type":"command","text":"..."}
  server → client:  {"kind":"act|card|system|error", "class":"sgr-*",
                     "html":"...", "plain":"...", "drawer":null|<html>,
                     "id":[int|null], "ts":"[iso]"}

On connect, replays the last HISTORY_SIZE acts from the acts table so the
operator has context. The `demo` command streams a hardcoded card sequence
without writing fake acts to the acts table.
"""

from __future__ import annotations

import json
import asyncio
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from sandan.speak import render as render_mod
from sandan.speak.acts import ActType, emit as emit_act
from sandan.term import commands, htmlsafe, linkify
from sandan.term.decoy_classifier import DecoyClassifier

HISTORY_SIZE = 50


'''def mount(app: FastAPI, *, auth, scope, persist, state, loop, cfg) -> FastAPI:
    """Mount /ws/term exactly once. Caller supplies the boot-time singletons."""
    classifier = DecoyClassifier.from_file()

    @app.websocket("/ws/term")
    async def _ws_term(websocket: WebSocket):
        await _handle(websocket, auth=auth, scope=scope, persist=persist,
                      state=state, loop=loop, cfg=cfg, classifier=classifier)

    return app'''

def mount(app: FastAPI, *, auth, scope, persist, state, loop, cfg,
          client=None) -> FastAPI:
    """Mount /ws/term exactly once. `client` is net/client.SafeClient or None."""
    classifier = DecoyClassifier.from_file()

    @app.websocket("/ws/term")
    async def _ws_term(websocket: WebSocket):
        await _handle(websocket, auth=auth, scope=scope, persist=persist,
                      state=state, loop=loop, cfg=cfg, classifier=classifier,
                      client=client)

    return app

async def _handle(websocket: WebSocket, *, auth, scope, persist, state,
                  loop, cfg, classifier, client=None) -> None:
    origin = websocket.headers.get("origin")
    authorization = websocket.headers.get("authorization")
    subprotocol = websocket.headers.get("sec-websocket-protocol")

    ok, reason = auth.verify_ws_handshake(
        authorization=authorization, origin=origin, subprotocol=subprotocol,
    )
    if not ok:
        try:
            emit_act(persist, ActType.REFUSE, stage=state.stage,
                     entry="ws-handshake",
                     evidence={"reason": reason, "origin": origin,
                               "has_bearer": bool(authorization),
                               "has_subprotocol": bool(subprotocol)})
        except Exception:
            pass
        try:
            await websocket.close(code=1008, reason=f"auth:{reason}")
        except Exception:
            pass
        return

    accept_sub = None
    for p in (subprotocol or "").split(","):
        p = p.strip()
        if p.lower() == "bearer":
            accept_sub = "bearer"
            break
    await websocket.accept(subprotocol=accept_sub)

    # Replay recent history for operator context.
    try:
        rows = persist.replay_db_since(0)[-HISTORY_SIZE:]
        for row in rows:
            await websocket.send_json(_render_history(row, cfg, classifier))
    except Exception as e:  # noqa: BLE001
        await _safe_send_error(websocket, f"history: {type(e).__name__}: {e}")

    # Main loop: receive with a short timeout, poll for new acts, respond to
    # busy commands immediately, send completed dispatch's non-act events.
    POLL = 0.2
    current_dispatch: asyncio.Task | None = None
    last_seen_id = persist.get_max_act_id()

    async def _stream_new_acts():
        nonlocal last_seen_id
        try:
            rows = persist.conn.execute(
                "SELECT id, ts, stage, act_type, entry, evidence_json, "
                "request_id, status FROM acts WHERE id > ? ORDER BY id ASC",
                (last_seen_id,),
            ).fetchall()
        except Exception:
            return
        for row in rows:
            if websocket.client_state != WebSocketState.CONNECTED:
                return
            try:
                await websocket.send_json(
                    _render_history(dict(row), cfg, classifier)
                )
                last_seen_id = row["id"]
            except Exception:
                return

    while True:
        # 1. Receive, with a poll timeout so we can stream acts in between.
        try:
            msg = await asyncio.wait_for(
                websocket.receive_text(), timeout=POLL
            )
            text = _extract_command_text(msg)
            if text is None:
                await _safe_send_error(
                    websocket, "malformed message (want text or {type,text})"
                )
            elif current_dispatch is not None and not current_dispatch.done():
                # Busy — refuse the new command without blocking.
                await websocket.send_json({
                    "kind": "error", "class": "sgr-err",
                    "html": '<div class="sgr-err">busy: previous command '
                            'still running</div>',
                    "plain": "busy: previous command still running",
                    "drawer": None,
                })
            else:
                ctx = commands.CommandContext(
                    persist=persist, state=state, scope=scope, loop=loop,
                    cfg=cfg, auth=auth, client=client, classifier=classifier,
                )
                current_dispatch = asyncio.create_task(
                    asyncio.to_thread(commands.dispatch, text, ctx)
                )
        except asyncio.TimeoutError:
            pass  # no message this tick — fine, fall through to streaming
        except WebSocketDisconnect:
            if current_dispatch is not None and not current_dispatch.done():
                current_dispatch.cancel()
            return
        except Exception as e:  # noqa: BLE001
            await _safe_send_error(websocket, f"recv: {type(e).__name__}: {e}")
            return

        # 2. Stream any acts written since last tick (this is the sweep progress).
        await _stream_new_acts()

        # 3. If dispatch finished, drain remaining acts and send its summary
        #    events (cards, systems, errors — NOT act events, those are already
        #    streamed via the acts poll above).
        if current_dispatch is not None and current_dispatch.done():
            try:
                events = current_dispatch.result()
            except asyncio.CancelledError:
                return
            except Exception as e:  # noqa: BLE001
                events = [{
                    "kind": "error", "class": "sgr-err",
                    "html": f'<div class="sgr-err">command: {type(e).__name__}: '
                            f'{htmlsafe.sanitize(str(e))}</div>',
                    "plain": f"command: {type(e).__name__}: {e}",
                    "drawer": None,
                }]
            finally:
                current_dispatch = None

            # Final poll before sending non-act events.
            await _stream_new_acts()

            for ev in events:
                if ev.get("kind") == "act":
                    continue  # already streamed via acts poll
                if websocket.client_state != WebSocketState.CONNECTED:
                    return
                try:
                    await websocket.send_json(ev)
                except Exception:
                    return


def _extract_command_text(msg: str) -> str | None:
    s = (msg or "").strip()
    if not s:
        return None
    if s.startswith("{"):
        try:
            data = json.loads(s)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        if data.get("type", "command") != "command":
            return None
        text = data.get("text")
        return str(text) if isinstance(text, str) else None
    return s


def _render_history(row: dict, cfg: dict, classifier) -> dict[str, Any]:
    act: dict[str, Any] = {
        "act_type": row.get("act_type"),
        "entry": row.get("entry"),
        "ts": row.get("ts"),
        "stage": row.get("stage"),
    }
    raw = row.get("evidence_json")
    if raw:
        try:
            act["evidence"] = json.loads(raw)
        except Exception:
            act["evidence"] = {"raw": raw}
    rendered = render_mod.render_act(
        act, htmlsafe=htmlsafe, linkify=linkify, classifier=classifier,
        max_bytes=int(cfg.get("max_input_bytes", 65536)),
    )
    return {
        "id": row.get("id"),
        "ts": row.get("ts"),
        "kind": "act",
        "class": rendered.get("class", ""),
        "html": rendered["html"],
        "plain": rendered["plain"],
        "drawer": rendered.get("drawer"),
    }


async def _safe_send_error(websocket: WebSocket, text: str) -> None:
    try:
        await websocket.send_json({
            "kind": "error", "class": "sgr-err",
            "html": f'<div class="sgr-err">{htmlsafe.sanitize(text)}</div>',
            "plain": text, "drawer": None,
        })
    except Exception:
        pass