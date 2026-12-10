"""sandan/core/persist.py — SOLE OWNER of SQLite, snapshot, checkpoint, act log.

Owner: core/persist.py. Axioms: A16 (WAL + checkpoint), A14 (cards in same
transaction), A7 (spend ledger).

Only this module writes storage. Others call its public interface.

Thread safety: FastAPI runs sync endpoints on a worker-thread pool. The
connection is therefore thread-local — each thread lazily opens its own
connection on first use. SQLite WAL mode permits one writer at a time (with
busy_timeout retries); reads see a consistent snapshot.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS acts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    stage INTEGER,
    act_type TEXT NOT NULL,
    entry TEXT,
    evidence_json TEXT,
    request_id INTEGER,
    status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    stage INTEGER,
    entry TEXT,
    link TEXT,
    reachable INTEGER,
    verdict TEXT,
    evidence_json TEXT,
    next TEXT
);
CREATE TABLE IF NOT EXISTS nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    host TEXT NOT NULL,
    port INTEGER,
    banner TEXT,
    fingerprint TEXT,
    confidence REAL,
    provenance TEXT
);
CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_node INTEGER,
    to_node INTEGER,
    kind TEXT,
    provenance TEXT
);
CREATE TABLE IF NOT EXISTS coverage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry TEXT,
    checked INTEGER,
    verdict TEXT,
    ts TEXT
);
CREATE TABLE IF NOT EXISTS spend (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT,
    action TEXT,
    cost REAL,
    balance REAL
);
CREATE TABLE IF NOT EXISTS checkpoint (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT,
    state_json TEXT,
    last_act_id INTEGER
);
"""

_TABLES = ("acts", "cards", "nodes", "edges", "coverage", "spend", "checkpoint")


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _reachable_int(v: Any) -> int | None:
    if v is None:
        return None
    return 1 if v else 0


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class Persist:
    """SQLite + snapshot + checkpoint + act-log owner (spec §4).

    `conn` is a property that returns a thread-local connection. Every thread
    that touches the DB gets its own connection on first access; schema is
    created idempotently (CREATE TABLE IF NOT EXISTS).
    """

    def __init__(self, db_path, log_path, snapshot_path):
        self.db_path = Path(db_path)
        self.log_path = Path(log_path)
        self.snapshot_path = Path(snapshot_path)
        self._local = threading.local()
        self._conns: list[sqlite3.Connection] = []
        self._conns_lock = threading.Lock()
        self.degraded = False

    # -- lifecycle ---------------------------------------------------------

    @classmethod
    def open(cls, db_path, log_path, snapshot_path, bootstrap_path=None) -> "Persist":
        inst = cls(db_path, log_path, snapshot_path)
        inst._open(bootstrap_path)
        return inst

    def _open(self, bootstrap_path) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        if (not self.db_path.exists()) and bootstrap_path and Path(bootstrap_path).exists():
            shutil.copy2(bootstrap_path, self.db_path)
        # Touch the connection on the main thread to create the schema.
        _ = self.conn

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is not None:
            return c
        return self._new_conn()

    def _new_conn(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(
            str(self.db_path),
            isolation_level=None,
            timeout=10.0,
            check_same_thread=False,
        )
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=FULL")
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA busy_timeout=10000")
        c.executescript(_SCHEMA_SQL)
        with self._conns_lock:
            self._conns.append(c)
        self._local.conn = c
        return c

    def close(self) -> None:
        with self._conns_lock:
            for c in self._conns:
                try:
                    c.close()
                except Exception:
                    pass
            self._conns.clear()
        self._local = threading.local()

    # -- transactions / degraded handling ---------------------------------

    @contextmanager
    def _tx(self):
        cur = self.conn.cursor()
        try:
            cur.execute("BEGIN IMMEDIATE")
            yield cur
            cur.execute("COMMIT")
        except Exception:
            try:
                cur.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            cur.close()

    def _write(self, fn, *, what: str):
        """Primary + retry x2, then degraded mode. Never claims durable on failure."""
        last = None
        for attempt in range(3):
            try:
                return fn()
            except Exception as e:  # noqa: BLE001 - degraded path is intentional
                last = e
                if attempt < 2:
                    continue
        self.degraded = True
        print(f"[persist] DEGRADED: {what} failed: {last}", file=sys.stderr)
        return None

    # -- act log -----------------------------------------------------------

    def _append_log(self, record: dict) -> None:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            line = _canonical_json(record) + "\n"
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
        except Exception as e:  # noqa: BLE001
            self.degraded = True
            print(f"[persist] acts.log append failed: {e}", file=sys.stderr)

    # -- acts --------------------------------------------------------------

    def insert_act(self, *, stage, act_type, entry, status,
                   evidence=None, request_id=None, ts=None) -> int | None:
        ts = ts or utcnow()
        evidence_json = _canonical_json(evidence) if evidence is not None else None

        def op():
            with self._tx() as cur:
                cur.execute(
                    "INSERT INTO acts (ts, stage, act_type, entry, evidence_json, "
                    "request_id, status) VALUES (?,?,?,?,?,?,?)",
                    (ts, stage, act_type, entry, evidence_json, request_id, status),
                )
                return cur.lastrowid

        act_id = self._write(op, what=f"insert_act:{act_type}")
        self._append_log({
            "id": act_id, "ts": ts, "stage": stage, "act_type": act_type,
            "entry": entry, "evidence": evidence, "request_id": request_id,
            "status": status,
        })
        return act_id

    def record_response(self, request_act_id, *, stage, act_type, entry,
                        status="done", evidence=None, request_status="done",
                        cards=None, ts=None):
        ts = ts or utcnow()
        evidence_json = _canonical_json(evidence) if evidence is not None else None
        cards = cards or []

        def op():
            with self._tx() as cur:
                cur.execute(
                    "UPDATE acts SET status=? WHERE id=?",
                    (request_status, request_act_id),
                )
                cur.execute(
                    "INSERT INTO acts (ts, stage, act_type, entry, evidence_json, "
                    "request_id, status) VALUES (?,?,?,?,?,?,?)",
                    (ts, stage, act_type, entry, evidence_json, request_act_id, status),
                )
                resp_id = cur.lastrowid
                card_ids = []
                for c in cards:
                    ev = c.get("evidence")
                    nx = c.get("next")
                    cur.execute(
                        "INSERT INTO cards (stage, entry, link, reachable, verdict, "
                        "evidence_json, next) VALUES (?,?,?,?,?,?,?)",
                        (c.get("stage", stage), c.get("entry"), c.get("link"),
                         _reachable_int(c.get("reachable")), c.get("verdict"),
                         _canonical_json(ev) if ev is not None else None,
                         _canonical_json(nx) if nx is not None else None),
                    )
                    card_ids.append(cur.lastrowid)
                return resp_id, card_ids

        result = self._write(op, what=f"record_response:{act_type}")
        if result is None:
            resp_id, card_ids = None, []
        else:
            resp_id, card_ids = result
        self._append_log({
            "id": resp_id, "ts": ts, "stage": stage, "act_type": act_type,
            "entry": entry, "evidence": evidence, "request_id": request_act_id,
            "status": status,
        })
        return resp_id, card_ids

    def mark_interrupted(self) -> int:
        def op():
            with self._tx() as cur:
                cur.execute("UPDATE acts SET status='interrupted' WHERE status='pending'")
                return cur.rowcount

        return self._write(op, what="mark_interrupted") or 0

    def get_max_act_id(self) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(MAX(id),0) AS m FROM acts"
        ).fetchone()
        return int(row["m"])

    def replay_db_since(self, last_id: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM acts WHERE id > ? ORDER BY id ASC", (last_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    # -- act-log replay / rebuild -----------------------------------------

    def _read_log_records(self) -> list[dict]:
        records: list[dict] = []
        if not self.log_path.exists():
            return records
        with self.log_path.open("r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    print(f"[persist] acts.log malformed at line {lineno}", file=sys.stderr)
                    continue
                if not isinstance(rec, dict) or "act_type" not in rec or "status" not in rec:
                    print(f"[persist] acts.log invalid record at line {lineno}", file=sys.stderr)
                    continue
                records.append(rec)
        return records

    def rebuild_from_log(self) -> int:
        inserted = 0
        for rec in self._read_log_records():
            rid = rec.get("id")
            ev = rec.get("evidence")

            def op(r=rec, rid=rid, ev=ev):
                with self._tx() as cur:
                    cur.execute(
                        "INSERT OR IGNORE INTO acts (id, ts, stage, act_type, entry, "
                        "evidence_json, request_id, status) VALUES (?,?,?,?,?,?,?,?)",
                        (rid, r.get("ts"), r.get("stage"), r.get("act_type"),
                         r.get("entry"),
                         _canonical_json(ev) if ev is not None else None,
                         r.get("request_id"), r.get("status")),
                    )
                    return cur.rowcount

            n = self._write(op, what="rebuild_from_log")
            if n:
                inserted += n
        return inserted

    # -- snapshot ----------------------------------------------------------

    def _build_snapshot(self) -> dict:
        payload: dict[str, list] = {}
        counts: dict[str, int] = {}
        for t in _TABLES:
            rows = [dict(r) for r in self.conn.execute(f"SELECT * FROM {t} ORDER BY id ASC")]
            payload[t] = rows
            counts[t] = len(rows)
        return {
            "schema_version": SCHEMA_VERSION,
            "last_act_id": self.get_max_act_id(),
            "row_counts": counts,
            "payload": payload,
            "payload_sha256": _sha256(_canonical_json(payload)),
        }

    def snapshot(self) -> bool:
        doc = self._write(self._build_snapshot, what="snapshot-build")
        if doc is None:
            return False
        tmp = self.snapshot_path.with_suffix(self.snapshot_path.suffix + ".tmp")
        try:
            self.snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            with tmp.open("w", encoding="utf-8") as f:
                f.write(_canonical_json(doc))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.snapshot_path)
            _fsync_dir(self.snapshot_path.parent)
            return True
        except Exception as e:  # noqa: BLE001
            self.degraded = True
            print(f"[persist] snapshot failed: {e}", file=sys.stderr)
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            return False

    def verify_snapshot(self, max_act_id: int | None = None) -> tuple[bool, str]:
        if not self.snapshot_path.exists():
            return False, "absent"
        try:
            with self.snapshot_path.open("r", encoding="utf-8") as f:
                doc = json.load(f)
        except Exception as e:  # noqa: BLE001
            return False, f"unreadable:{type(e).__name__}"
        if not isinstance(doc, dict):
            return False, "not-a-mapping"
        if doc.get("schema_version") != SCHEMA_VERSION:
            return False, f"schema_version:{doc.get('schema_version')}"
        for key in ("last_act_id", "row_counts", "payload", "payload_sha256"):
            if key not in doc:
                return False, f"missing-key:{key}"
        if _sha256(_canonical_json(doc["payload"])) != doc["payload_sha256"]:
            return False, "payload_sha256-mismatch"
        if max_act_id is None:
            max_act_id = self.get_max_act_id()
        if int(doc["last_act_id"]) > int(max_act_id):
            return False, f"last_act_id:{doc['last_act_id']}>max:{max_act_id}"
        return True, "ok"

    # -- checkpoint / spend ------------------------------------------------

    def checkpoint(self, state: Any) -> int | None:
        ts = utcnow()
        state_json = _canonical_json(state)
        last_id = self.get_max_act_id()

        def op():
            with self._tx() as cur:
                cur.execute(
                    "INSERT INTO checkpoint (ts, state_json, last_act_id) VALUES (?,?,?)",
                    (ts, state_json, last_id),
                )
                return cur.lastrowid

        return self._write(op, what="checkpoint")

    def spend(self, action: str, cost: float, balance: float | None = None):
        ts = utcnow()

        def op():
            with self._tx() as cur:
                if balance is None:
                    row = cur.execute(
                        "SELECT balance FROM spend ORDER BY id DESC LIMIT 1"
                    ).fetchone()
                    bal = (row["balance"] if row else 0.0) - float(cost)
                else:
                    bal = float(balance)
                cur.execute(
                    "INSERT INTO spend (ts, action, cost, balance) VALUES (?,?,?,?)",
                    (ts, action, float(cost), bal),
                )
                return bal

        return self._write(op, what="spend")

    # -- nodes / coverage / edges / cards ----------------------------------

    def insert_node(self, *, host, port, banner=None, fingerprint=None,
                    confidence=None, provenance=None) -> int | None:
        def op():
            with self._tx() as cur:
                cur.execute(
                    "INSERT INTO nodes (host, port, banner, fingerprint, "
                    "confidence, provenance) VALUES (?,?,?,?,?,?)",
                    (host, port, banner, fingerprint, confidence, provenance),
                )
                return cur.lastrowid

        return self._write(op, what="insert_node")

    def insert_coverage(self, *, entry, checked, verdict, ts=None) -> int | None:
        ts = ts or utcnow()

        def op():
            with self._tx() as cur:
                cur.execute(
                    "INSERT INTO coverage (entry, checked, verdict, ts) "
                    "VALUES (?,?,?,?)",
                    (entry, 1 if checked else 0, verdict, ts),
                )
                return cur.lastrowid

        return self._write(op, what="insert_coverage")

    def insert_edge(self, *, from_node: int, to_node: int, kind: str,
                    provenance: str | None = None) -> int | None:
        def op():
            with self._tx() as cur:
                cur.execute(
                    "INSERT INTO edges (from_node, to_node, kind, provenance) "
                    "VALUES (?,?,?,?)",
                    (from_node, to_node, kind, provenance),
                )
                return cur.lastrowid

        return self._write(op, what="insert_edge")

    def insert_card(self, card: dict, *, stage: int | None = None) -> int | None:
        if not isinstance(card, dict):
            return None
        evidence = card.get("evidence")
        nxt = card.get("next")

        def op():
            with self._tx() as cur:
                cur.execute(
                    "INSERT INTO cards (stage, entry, link, reachable, verdict, "
                    "evidence_json, next) VALUES (?,?,?,?,?,?,?)",
                    (
                        card.get("stage", stage),
                        card.get("entry"),
                        card.get("link"),
                        _reachable_int(card.get("reachable")),
                        card.get("verdict"),
                        _canonical_json(evidence) if evidence is not None else None,
                        _canonical_json(nxt) if nxt is not None else None,
                    ),
                )
                return cur.lastrowid

        return self._write(op, what="insert_card")