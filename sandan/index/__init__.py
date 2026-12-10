"""sandan/index — Evidence Cards, artifact indexing, graph.

Public-surface re-exports only. Each submodule is a sole owner.

    from sandan.index import cards, artifacts
    card = cards.build(...)                # validates or raises
    persist.insert_card(card)              # sole writer is still persist
"""

from __future__ import annotations

from sandan.index import artifacts, cards, graph
from sandan.index.artifacts import (
    Artifact, ArtifactError, DEFAULT_INPUT_DIR,
    list_dir, locate_input_dir, read_artifact,
)
from sandan.index.cards import (
    CardValidationError, VALID_VERDICTS,
    build as build_card,
    validate as validate_card,
    validate_soft as soft_check_card,
)
from sandan.index.graph import (
    ALLOWED_KINDS, GraphViolation,
    build_graph, coverage_for, insert_evidence_edge,
    list_edges, list_nodes, node_for, topology, validate as validate_graph,
)

__all__ = [
    "artifacts", "cards", "graph",
    # artifacts
    "Artifact", "ArtifactError", "DEFAULT_INPUT_DIR",
    "list_dir", "locate_input_dir", "read_artifact",
    # cards
    "CardValidationError", "VALID_VERDICTS",
    "build_card", "validate_card", "soft_check_card",
    # graph
    "ALLOWED_KINDS", "GraphViolation",
    "build_graph", "coverage_for", "insert_evidence_edge",
    "list_edges", "list_nodes", "node_for", "topology", "validate_graph",
]