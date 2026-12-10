"""
Owner: main.py. Only file that calls core/resume.py (boot sequencing).
Mounts /ws/term exactly once. Axioms: A16, A10.

Boot order:
  1. config.load_config()      — env overrides validated; ConfigRefusal on
                                 non-loopback bind without TLS (spec §6.1).
                                 If refused before persist exists, try to open
                                 a minimal DB and write a REFUSE act anyway.
  2. core.resume.boot(cfg)     — open DB, verify snapshot, replay acts,
                                 mark interrupted, drain config repair buffer,
                                 emit BOOT act. Zero network.
  3. security.auth.load(...)   — token (regenerate if missing, refuse if mode
                                 looser than 0600). REFUSE act on failure.
  4. security.scope.load(...)  — scope rules (empty = every action refuses).
  5. State / Loop / Governor / SafeClient.
  6. Loop.register("INDEX", s1_read.make_handler(...)).
     CONFESS, VERDICT, SPEAK, BAIT remain operator-driven (commands.py)
     so the loop cannot burn budget without an explicit `paths`/`verdict`.
  7. api.routes.mount + term.ws.mount (each exactly once).
  8. uvicorn.run(...).

Shutdown: lifespan saves a snapshot then closes persist. A `finally` block in
main repeats the same after uvicorn returns, so an early uvicorn failure
(port in use, TLS error) still checkpoints and closes cleanly.

The loop is NOT auto-started. Auto-run would contend with the WS handler for
persist writes; operator runs `paths`/`verdict` on demand. To run cycles
continuously, use Loop.run_forever() from a future `cycle` command or a
separate supervisor.
"""

from __future__ import annotations

import sys
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from sandan import config as config_mod
from sandan.api import routes as api_routes
from sandan.core import loop as loop_mod
from sandan.core import resume
from sandan.core import state as state_mod
from sandan.net import client as client_mod
from sandan.net import governor as governor_mod
from sandan.security import auth as auth_mod
from sandan.security import scope as scope_mod
from sandan.stages import s1_read
from sandan.term import ws as term_ws


# ---------------------------------------------------------------------------
# Boot-refusal helpers
# ---------------------------------------------------------------------------
def _refuse_before_persist(reason: str) -> None:
    """Config refusal happened before persist opened; try to log it anyway."""
    try:
        from sandan.core.persist import Persist
        p = Persist.open(
            "data/sandan.db",
            "data/logs/acts.log",
            "data/sandan.snapshot.json",
            bootstrap_path="defaults/bootstrap.db",
        )
        try:
            p.insert_act(
                stage=0, act_type="REFUSE", entry="config", status="done",
                evidence={"reason": "config-refusal", "error": reason},
            )
        finally:
            p.close()
    except Exception:
        pass
    print(f"boot refused: {reason}", file=sys.stderr)


def _close_persist(persist) -> None:
    if persist is None:
        return
    # snapshot only if still open (lifespan may have closed first)
    try:
        if persist.conn is not None:
            persist.snapshot()
    except Exception:
        pass
    try:
        persist.close()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# App construction
# ---------------------------------------------------------------------------
def _build_app(*, cfg, persist, auth, scope, state, loop, client) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        _close_persist(persist)

    app = FastAPI(
        title="SANDAN",
        version="3.2",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    api_routes.mount(
        app, cfg=cfg, persist=persist, auth=auth, state=state, scope=scope,
    )
    term_ws.mount(
        app, auth=auth, scope=scope, persist=persist,
        state=state, loop=loop, cfg=cfg, client=client,
    )
    return app


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> int:
    # 1. Config (may refuse before persist exists).
    try:
        cfg = config_mod.load_config()
    except config_mod.ConfigRefusal as e:
        _refuse_before_persist(str(e))
        return 1

    # 2. Resume boot (opens DB, verifies snapshot, replays log, marks
    #    interrupted, drains config buffer, emits BOOT).
    try:
        persist, report = resume.boot(cfg)
    except Exception as e:  # noqa: BLE001 — boot cannot proceed
        print(f"boot refused: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    if persist is None:
        print("boot refused: persist unavailable", file=sys.stderr)
        for r in getattr(report, "rejections", []) or []:
            print(f"  {r}", file=sys.stderr)
        return 1

    # 3. Auth (token + origin allowlist). REFUSE act on failure.
    try:
        auth = auth_mod.load(cfg, persist)
    except auth_mod.AuthBootError as e:
        try:
            persist.insert_act(
                stage=0, act_type="REFUSE", entry="auth", status="done",
                evidence={"reason": "boot", "error": str(e)},
            )
        except Exception:
            pass
        _close_persist(persist)
        print(f"boot refused: {e}", file=sys.stderr)
        return 1

    # 4. Scope (empty scope = nothing runs, per spec §6.5).
    scope = scope_mod.load(cfg, persist)

    # 5. Runtime singletons.
    #state = state_mod.State.from_persist(persist)
    state = state_mod.State.from_persist(
        persist, budget_total=float(cfg.get("budget_total", 10000000.0))
    )
    loop = loop_mod.Loop(cfg, persist, state)
    gov = governor_mod.Governor(
        rate=cfg["rate"],
        per_host_concurrency=cfg["per_host_concurrency"],
        on_event=None,                 # silence rate-wait noise at scaffold
    )
    client = client_mod.SafeClient(cfg, scope, gov)

    # 6. Register handlers. Only INDEX is auto-runnable; the rest are
    #    operator-driven via term/commands.py so budget is not spent
    #    without an explicit command.
    try:
        loop.register("INDEX", s1_read.make_handler(cfg, persist, state))
    except Exception as e:  # noqa: BLE001 — never block boot on stage wiring
        try:
            persist.insert_act(
                stage=0, act_type="DEGRADED", entry="loop:INDEX",
                status="done",
                evidence={"reason": "stage-wiring-failed",
                          "error": f"{type(e).__name__}: {e}"},
            )
        except Exception:
            pass

    # 7-8. Build + serve.
    app = _build_app(
        cfg=cfg, persist=persist, auth=auth, scope=scope,
        state=state, loop=loop, client=client,
    )
    try:
        uvicorn.run(
            app,
            host=str(cfg["bind"]),
            port=int(cfg["port"]),
            log_level=str(cfg["log_level"]).lower(),
        )
    except Exception as e:  # noqa: BLE001 — port in use, TLS error, etc.
        print(f"uvicorn: {type(e).__name__}: {e}", file=sys.stderr)
        _close_persist(persist)
        return 1
    finally:
        # Belt-and-suspenders: lifespan handles the normal path; this covers
        # the case uvicorn exits before or without firing lifespan shutdown.
        _close_persist(persist)
    return 0


if __name__ == "__main__":
    sys.exit(main())