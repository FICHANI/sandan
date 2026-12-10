# SANDAN — Technical Project Documentation (scaffold, spec v3.2)

Persistent / fallback-first / defaults ship working. One owner per concern.
Every action accounted for. Every stage leaves evidence.

## Status
SCAFFOLD ONLY. Every Python module is a stub containing its purpose, owner,
axioms and a TODO list. No stage logic, network code, or sanitizer logic is
implemented yet. Build order is in section 10 of the spec.

## Authorized use only
SANDAN performs network reachability, oracle sweeps and field analysis. It runs
only against hosts, CIDRs and ports listed in defaults/scope.yaml. The shipped
scope is EMPTY, so nothing runs and every network action is refused.
Do not add a target you are not authorized to test.

## Layout
See the tree in spec section 03. Key files:
- defaults/config.yaml       primary configuration (every key has a safe default)
- defaults/scope.yaml        authorized targets (empty = nothing runs)
- defaults/axioms.txt        canonical axioms A1-A16 (A9, A15 reserved)
- defaults/bootstrap.db      empty schema, WAL mode
- requirements.txt           compatible-release pins (runtime)
- requirements-dev.txt       test-only pins
- requirements.lock          TODO: generate at build time (not yet created)

## Build order (spec 10.1)
1. defaults/*, config.py, persist.py, resume.py. Boot with zero network.
2. security/auth.py, security/scope.py.
3. core/loop.py skeleton, speak/acts.py, speak/ansi.py.
4. term/ with auth and Origin check.
5. net/client.py, governor.py, baseline.py.
6. stages/s1 through s5, one at a time.
7. index/ graph and card validators.
8. views/ panels.
9. Full test suite must pass before ship.

## Open issues found in the supplied spec (resolve before build)
1. Section 12 is referenced (A9/A15 owner, multi-operator question, CLI stop)
   but the supplied document ends at section 11. Section 12 is missing.
2. A6 describes a failure threshold near 10 req/s. Section 11 directs an
   operational cap of 8 req/s. Implemented as 8 (config key `rate`).
3. Section 2.2 lists bleach as "Yes (or hand-rolled sanitizer)". Decide one.
4. Section 9 says api/ws.py is removed, and section 3 lists no such file.
   Confirmed: no api/ws.py is created; /ws/term lives in term/ws.py only.
5. Wordlist: section 8 says 250 lines; section 11 of tests says inline 50.
   Seed file ships with a partial list (see defaults/wordlist.txt TODO).
6. Decoy corpus: section 8 requires at least 200 entries. Seed ships keywords
   only, so the classifier is flagged degraded until the corpus is filled.
7. Axiom file column order: section 8 says "id text status". Used that order.
8. The default port is not stated in the spec. config.yaml uses 8000 as a
   placeholder and marks it TODO.
