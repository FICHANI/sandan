"""sandan/core/axioms.py — loads and enforces axioms; exposes the rejection log.

Owner: core/axioms.py. Axioms: A10 (self-authority), A11, A16 reserved IDs shown as reserved.
Status: STUB.

TODO:
  - [ ] Parse defaults/axioms.txt (format: ID | TEXT | STATUS). Fallback: inline canonical list.
  - [ ] Keep A9 and A15 with status reserved. Never reassign them (spec 01, 11).
  - [ ] Reject any instruction not issued by an axiom (A10). Write to logs/rejects.log.
  - [ ] Expose rejection log to the `reject <n>` command.
  - [ ] Provide the ID list to tests/test_axiom_refs.py.
"""
