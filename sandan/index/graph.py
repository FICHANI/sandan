"""
Owner: index/graph.py. Axioms: A5, A13, A14, A16.

Reads were shipped in batch 6f. This module adds:
  - insert_evidence_edge  — validated write-through (the ONLY caller of
                            persist.insert_edge)
  - validate              — structural checks; returns violation strings
  - build_graph           — {nodes, edges, violations} for GET /api/graph

Writers (all in persist, sole storage owner):
  - persist.insert_node      — called by net/baseline.py
  - persist.insert_edge      — called ONLY by graph.insert_evidence_edge
  - persist.insert_coverage  — called by net/baseline.py and stages

The validator is used by tests (test_graph.py, batch 9), by the graph panel
(GET /api/graph, batch 8), and SHOULD be called by any stage that writes an
edge before its card emit. It never raises — callers get a list of strings.
"""

from __future__ import annotations


MAX_VIOLATIONS = 500
ALLOWED_KINDS = frozenset({
    "redirect", "reference", "cname", "api-pointer", "evidence",
})


class GraphViolation(Exception):
    """Raised by insert_evidence_edge on bad input."""


# ---------------------------------------------------------------------------
# Reads (batch 6f, unchanged)
# ---------------------------------------------------------------------------
def node_for(persist, host: str, port: int) -> dict | None:
    try:
        row = persist.conn.execute(
            "SELECT id, host, port, banner, fingerprint, confidence, provenance "
            "FROM nodes WHERE host=? AND port=? ORDER BY id DESC LIMIT 1",
            (host, port),
        ).fetchone()
    except Exception:
        return None
    return dict(row) if row else None


def list_nodes(persist, *, host: str | None = None) -> list[dict]:
    try:
        if host is not None:
            rows = persist.conn.execute(
                "SELECT id, host, port, banner, fingerprint, confidence, "
                "provenance FROM nodes WHERE host=? ORDER BY id ASC",
                (host,),
            ).fetchall()
        else:
            rows = persist.conn.execute(
                "SELECT id, host, port, banner, fingerprint, confidence, "
                "provenance FROM nodes ORDER BY id ASC"
            ).fetchall()
    except Exception:
        return []
    return [dict(r) for r in rows]


def list_edges(persist, *, host: str | None = None) -> list[dict]:
    try:
        if host is None:
            rows = persist.conn.execute(
                "SELECT id, from_node, to_node, kind, provenance "
                "FROM edges ORDER BY id ASC"
            ).fetchall()
        else:
            rows = persist.conn.execute(
                "SELECT e.id, e.from_node, e.to_node, e.kind, e.provenance "
                "FROM edges e "
                "LEFT JOIN nodes nf ON nf.id=e.from_node "
                "LEFT JOIN nodes nt ON nt.id=e.to_node "
                "WHERE nf.host=? OR nt.host=? ORDER BY e.id ASC",
                (host, host),
            ).fetchall()
    except Exception:
        return []
    return [dict(r) for r in rows]


def coverage_for(persist, host: str, port: int) -> list[dict]:
    try:
        rows = persist.conn.execute(
            "SELECT entry, checked, verdict, ts FROM coverage "
            "WHERE entry LIKE ? ORDER BY id ASC",
            (f"%{host}:{port}%",),
        ).fetchall()
    except Exception:
        return []
    return [dict(r) for r in rows]


def topology(persist, host: str, port: int) -> dict:
    node = node_for(persist, host, port)
    cov = coverage_for(persist, host, port)
    edges = list_edges(persist, host=host)
    verdicts: dict[str, int] = {}
    for r in cov:
        v = r.get("verdict") or "unknown"
        verdicts[v] = verdicts.get(v, 0) + 1
    return {
        "node": node,
        "nodes_count": 1 if node else 0,
        "coverage_count": len(cov),
        "coverage_verdicts": verdicts,
        "edges_count": len(edges),
        "edges": edges,
    }


# ---------------------------------------------------------------------------
# Write-through (validated)
# ---------------------------------------------------------------------------
def insert_evidence_edge(persist, *, from_node: int, to_node: int,
                         kind: str, provenance: str) -> int:
    """Validate then insert one edge. Raises GraphViolation.

    A5: an edge is a claim and carries a method — provenance is that method.
    A14: edges carry evidence; empty provenance is refused.

    Checks, in order (fail fast):
      1. endpoint ids are positive ints
      2. not a self-loop
      3. kind in ALLOWED_KINDS
      4. provenance is non-empty string
      5. both endpoints exist in nodes
      6. not a duplicate (from, to, kind, provenance)
    """
    if not isinstance(from_node, int) or not isinstance(to_node, int):
        raise GraphViolation("from_node and to_node must be int node ids")
    if from_node <= 0 or to_node <= 0:
        raise GraphViolation("node ids must be positive")
    if from_node == to_node:
        raise GraphViolation(f"self-loop refused (node {from_node})")
    if kind not in ALLOWED_KINDS:
        raise GraphViolation(
            f"kind {kind!r} not in {sorted(ALLOWED_KINDS)}"
        )
    if not isinstance(provenance, str) or not provenance.strip():
        raise GraphViolation("provenance must be a non-empty string (A5)")

    try:
        for nid in (from_node, to_node):
            row = persist.conn.execute(
                "SELECT 1 FROM nodes WHERE id=?", (nid,)
            ).fetchone()
            if row is None:
                raise GraphViolation(f"node {nid} does not exist")
    except GraphViolation:
        raise
    except Exception as e:
        raise GraphViolation(f"node existence check failed: {e}") from e

    try:
        row = persist.conn.execute(
            "SELECT provenance FROM edges "
            "WHERE from_node=? AND to_node=? AND kind=? LIMIT 1",
            (from_node, to_node, kind),
        ).fetchone()
    except Exception as e:
        raise GraphViolation(f"duplicate check failed: {e}") from e
    if row is not None and (row["provenance"] or "") == provenance.strip():
        raise GraphViolation(
            f"duplicate edge {from_node}->{to_node} kind={kind} "
            f"with identical provenance"
        )

    edge_id = persist.insert_edge(
        from_node=from_node, to_node=to_node,
        kind=kind, provenance=provenance.strip(),
    )
    if edge_id is None:
        raise GraphViolation("persist refused edge insert (degraded mode)")
    return edge_id


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------
def validate(persist, *, host: str | None = None) -> list[str]:
    """Return structural violation strings. Empty = clean.

    An empty graph is valid. Isolated nodes are valid (a fresh `enter`
    writes a node before any edges exist). Bounded at MAX_VIOLATIONS.
    """
    out: list[str] = []
    nodes = list_nodes(persist, host=host)
    edges = list_edges(persist, host=host)

    node_ids: set[int] = set()
    for n in nodes:
        if len(out) >= MAX_VIOLATIONS:
            return out
        nid = n.get("id")
        if not isinstance(nid, int) or nid <= 0:
            out.append(f"node id invalid: {nid!r}")
            continue
        node_ids.add(nid)

    seen_edges: dict[tuple[int, int, str, str], int] = {}
    for e in edges:
        if len(out) >= MAX_VIOLATIONS:
            return out
        eid = e.get("id")
        f, t, k = e.get("from_node"), e.get("to_node"), e.get("kind")
        prov = e.get("provenance") or ""

        if not isinstance(f, int) or not isinstance(t, int):
            out.append(f"edge {eid}: endpoint ids not int ({f!r}, {t!r})")
            continue
        if f <= 0 or t <= 0:
            out.append(f"edge {eid}: endpoint id non-positive ({f}, {t})")
        if f == t:
            out.append(f"edge {eid}: self-loop on node {f}")
        if f not in node_ids:
            out.append(f"edge {eid}: from_node {f} does not exist")
        if t not in node_ids:
            out.append(f"edge {eid}: to_node {t} does not exist")
        if k not in ALLOWED_KINDS:
            out.append(f"edge {eid}: kind {k!r} not in {sorted(ALLOWED_KINDS)}")

        key = (f, t, str(k), prov)
        if key in seen_edges:
            out.append(
                f"edge {eid}: duplicate of edge {seen_edges[key]} "
                f"({f}->{t} kind={k} prov={prov[:40]!r})"
            )
        else:
            seen_edges[key] = eid
    return out


# ---------------------------------------------------------------------------
# Read surface for GET /api/graph (batch 8)
# ---------------------------------------------------------------------------
def build_graph(persist, *, host: str | None = None) -> dict:
    """Return {nodes, edges, violations, clean, counts}."""
    nodes = list_nodes(persist, host=host)
    edges = list_edges(persist, host=host)
    violations = validate(persist, host=host)
    return {
        "nodes": nodes,
        "edges": edges,
        "violations": violations,
        "clean": not violations,
        "counts": {"nodes": len(nodes), "edges": len(edges)},
    }