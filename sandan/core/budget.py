"""sandan/core/budget.py — spend and rate governor accounting.

Owner: core/budget.py. Axioms: A7 (attempts cost points), A6 (slow is fast).
Status: STUB.

TODO:
  - [ ] Starting balance and per-action cost table (values TBD: spec does not state them).
  - [ ] Every network action debits the spend ledger via persist.py.
  - [ ] Expose remaining balance to the `budget` command.
  - [ ] Refuse actions when balance is insufficient; emit REFUSE act.
"""
