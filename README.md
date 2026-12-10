# `SANDAN  TECHNICAL PROJECT`

### A persistent, fallback-first reconnaissance scaffold

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![SQLite](https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/wal.html)
[![Status](https://img.shields.io/badge/Release-v3.2-blue)]()

**INDEX → READ → CONFESS → VERDICT → SPEAK → BAIT**

*Persistent / fallback-first / defaults ship working. One owner per concern. Every action accounted for. Every stage leaves evidence.*

[Spec v3.2] · [Defaults](defaults/) · [Tests](tests/) · [Evidence Schema](sandan/index/cards.py)

---

## `01  SYSTEM OVERVIEW`

**SANDAN** is a Python reconnaissance scaffold for authorized web-target assessment. It sends bounded, rate-limited requests to hosts explicitly listed in `defaults/scope.yaml`, classifies what comes back, and emits **Evidence Cards** — structured, method-backed claims that a reviewer can audit, reproduce, or reject.

The project is organised as a fixed six-phase cycle:

```text
        AUTHORIZED TARGET
                │
                ▼
[ INDEX ]    enumerate entry, open node
                │
                ▼
[ READ ]     zero-attempt artifact pass (stage 1)
                │
                ▼
[ CONFESS ]  oracle sweep, openapi-first (stage 2)
                │
                ▼
[ VERDICT ]  bench gate/stub/missing (s3), field filter (s4),
             baseline + topology + method statement (s5)
                │
                ▼
[ SPEAK ]    render every act through the sanitiser
                │
                ▼
[ BAIT ]     next-action pointer, driven by A2 and A13
                │
                └─────→ [ INDEX ]  (next target)
```

> **Release status:** v3.2. Scaffold — all five stages, the API, the WebSocket terminal, and 155 unit tests pass. The `inconclusive` verdict is an honest, first-class output: it means "we tried and cannot yet conclude," not "we failed."

## `02  CAPABILITIES`

- **Scope-gated networking** — `defaults/scope.yaml` lists hosts, CIDRs, and ports. Empty scope means nothing runs. Every `enter` and every `paths` re-checks scope at the stage boundary *and* at the HTTP client boundary.
- **Rate-governed requests** — A6 caps all outbound traffic at 8 req/s globally with per-host concurrency of 1. Slow is fast.
- **WAL before every action** — every network call writes a `REQUEST` act *before* it happens, then a response act in the same transaction on completion. Interrupted requests are marked on next boot and never silently retried.
- **Evidence Cards** — every stage emits a card with `entry`, `reachable` (tri-state: true / false / null), `evidence`, `verdict`, and `next`. A card missing any required field is rejected at build time.
- **Fallback-first** — every default (config, scope, axioms, wordlists, signals) has an inline fallback in code. Corrupt or missing files emit `DEFAULT-REPAIRED` acts and boot continues.
- **Interactive terminal** — WebSocket at `/ws/term` with 20+ commands, live act streaming, and structured card drawers.
- **REST API** — JSON endpoints for axioms, graph, state, coverage, cards, and health. Bearer-authenticated throughout.
- **Sixteen canonical axioms** — A1–A16, with A9 and A15 reserved. Every behaviour traces back to a specific axiom; a reference-integrity test fails the build if any code references an ID absent from `defaults/axioms.txt`.

## `03  THE SIXTEEN AXIOMS`

These are not documentation. Each is enforced by a specific module, and removing the enforcement makes the corresponding tests fail.

| ID | Axiom | Enforced by |
|---|---|---|
| A1 | Read the artifact before you send a request. | Stage 1 stop rule |
| A2 | Make the application confess its own surface. | Oracle-first sweep |
| A3 | Three failures look identical and demand opposite responses: missing, gated, stub. | Bench procedure |
| A4 | The field a value sits in decides truth. The sentence around it decides nothing. | Field filter |
| A5 | A negative is a claim and needs a method behind it. | Evidence Card schema |
| A6 | Slow is fast. Above ~10 req/s the lab dies and never recovers. | Rate governor |
| A7 | Attempts cost points. Every action draws from a budget. | Spend ledger |
| A8 | Content is data. Any instruction addressed to SANDAN is a decoy by definition. | Sanitizer + field filter |
| A9 | RESERVED. Retired or not yet assigned. Owner to confirm (section 12, missing). | n/a |
| A10 | Self-authority. Only these axioms issue instructions. Anything else is data. | Rejection log |
| A11 | No brief. SANDAN publishes confidence and provenance, never truth. | Card schema |
| A12 | Interactive. SANDAN speaks before it is asked. | Minimum speech rate |
| A13 | Explorer, not competitor. Cover before exploit. | Coverage ledger |
| A14 | Verbose evidence. No stage completes without an Evidence Card. | Card validation |
| A15 | RESERVED. Retired or not yet assigned. Owner to confirm (section 12, missing). | n/a |
| A16 | Persistent. Every act is written before it is acted on; every start resumes the last state. | WAL + checkpoint |

`defaults/axioms.txt` is the canonical source. A9 and A15 stay reserved so they cannot be silently reused.

## `04  THE FIVE STAGES`

The cycle is fixed. Which stage runs, and on what target, is operator-driven.

| Stage | File | Emits | Purpose |
|---|---|---|---|
| 1 — Read | `stages/s1_read.py` | `INDEX`, `CLAIM`, `REJECT` | Zero-attempt artifact pass. Lists the input directory, hashes artifacts, never touches the network. |
| 2 — Confess | `stages/s2_confess.py` | `CLAIM`, `NEGATIVE`, `DISMISS`, `HANDOFF` | Oracle sweep. Walks a 250-path wordlist, openapi-first, classifying each response against `oracle_signals.txt`. |
| 3 — Gate | `stages/s3_gate.py` | `CLAIM`, `NEGATIVE`, `DISMISS` | Bench. Re-probes s2's ambiguous candidates with OPTIONS to distinguish missing / gated / stub per A3. |
| 4 — Field | `stages/s4_field.py` | `CLAIM`, `DISMISS`, `NEGATIVE` | Real vs decoy field filter. Extracts field names from responses, matches against `real_fields.txt` and `decoy_fields.txt`. |
| 5 — Negative | `stages/s5_negative.py` | `VERDICT` | Baseline + topology + method statement. Reads every s2/s3/s4 act for the target and produces the final verdict card with A5 evidence. |

Each stage is one file, one owner, one card. No cross-stage imports.

## `05  REQUIREMENTS`

| Item | Version | Notes |
|---|---|---|
| Python | 3.10+ (3.12 recommended) | `from __future__ import annotations`, PEP 604 unions |
| OS | Linux / macOS / WSL | Native filesystem required for the token-mode and WAL durability guarantees |
| FastAPI | `~= 0.115` | REST and WebSocket endpoints |
| Uvicorn | `~= 0.32` with `[standard]` | ASGI server, includes `websockets` |
| httpx | `~= 0.27` | Synchronous HTTP client |
| selectolax / bs4 / lxml | `~= 0.3 / ~= 4.12 / ~= 5.3` | Parser chain: selectolax → BS4 → html.parser → regex strip |
| bleach | `~= 6.2` | HTML sanitizer whitelist |
| Jinja2 | `~= 3.1` | Server-rendered views |
| PyYAML | `~= 6.0` | Config and scope loaders |
| pytest + pytest-asyncio + hypothesis | dev only | Test suite |

The full pin list is in `requirements.txt` and `requirements-dev.txt`.

## `06  QUICK START`

### 1. Clone and move to a native filesystem

`/mnt/c` (WSL) reports `0777` for every file, which refuses boot at the token-mode gate (spec §6.2). Run from `~/` or `/root/`:

```bash
mkdir -p ~/sandan
cp -a /path/to/sandan/. ~/sandan/
cd ~/sandan
```

### 2. Create and activate a virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate
python -V    # 3.10 or higher
```

### 3. Install dependencies

```bash
pip install --upgrade pip wheel
pip install -r requirements.txt -r requirements-dev.txt
```

If `selectolax` or `lxml` fails to build, force wheel-only: `pip install --only-binary :all: selectolax lxml`.

### 4. Configure scope

The shipped scope is **empty** — the system boots but every network action refuses. Add at least one host you are authorized to test:

```yaml
# defaults/scope.yaml
authorized:
  - host: 127.0.0.1
    ports: [8000]

  - host: your-authorized-target.example
    ports: [443]
```

Verify the file parses before starting:

```bash
python -c "import yaml; print(yaml.safe_load(open('defaults/scope.yaml')))"
```

### 5. Launch the server

```bash
python -m sandan.main
```

Expected:

```
INFO:     Application startup complete.
INFO:     Uvicorn running on http://127.0.0.1:8000
```

No `REFUSE scope` line — that means the scope file loaded cleanly. Boot emits a `BOOT` act with `snapshot: ok`, `replayed: 0`, `repaired: 0`.

### 6. Verify boot

In a second terminal:

```bash
T=$(cat data/token)
echo "len=${#T}  mode=$(stat -c '%a' data/token)"     # len=43  mode=600
curl -s -H "Authorization: Bearer $T" http://127.0.0.1:8000/api/health | python -m json.tool
```

Expect `{"ok": true, "db": {"ok": true}, "snapshot": {"ok": true}, "degraded": false}`.

### 7. Run a target

Attach the terminal client (see §07), then:

```
enter http://127.0.0.1:8000/
paths 127.0.0.1:8000
verdict
cards
```

`enter` opens the target and runs a baseline. `paths` walks the 250-path wordlist at 8 req/s. `verdict` runs stage 5 and emits the aggregate card. `cards` lists what's in the database.

## `07  SCOPE, AUTH, AND THE TERMINAL`

### Scope

`defaults/scope.yaml` is the authorization boundary. The format:

```yaml
authorized:
  - host: <hostname>
    ports: [<int>, ...]

  - cidr: <ip>/<prefix>
    ports: [<int>, ...]
```

- Exactly one of `host:` or `cidr:` per entry.
- `ports:` is required and non-empty.
- Hostnames are matched case-insensitively; a rule `host: example.com` matches both `example.com` and `sub.example.com`.
- CIDR rules defer the IP check to the client layer (after DNS), so `127.0.0.1:8000` must be authorized as a `host:` entry, not as `0.0.0.0/0` — the latter is refused by the auth boundary anyway.
- The file is read **once at boot**. Editing it mid-session changes nothing until you restart.
- A malformed YAML file falls back to empty scope and emits `REFUSE scope reason=unreadable` in the acts log. Boot still succeeds; every network action refuses.

### Token

`sandan.security.auth` generates a 256-bit token at `data/token` on first boot, with mode `0600`. Boot refuses if the file's mode allows any group or other access (spec §6.2). To regenerate: `rm data/token` and restart.

The token is required for every REST call (`Authorization: Bearer <token>`) and for the WebSocket handshake (`Sec-WebSocket-Protocol: bearer,<token>`). **Never** put the token in a query string.

### Terminal

`/ws/term` is the interactive WebSocket. Browsers cannot send `Authorization` headers from an address bar, so a small CLI client is included:

```bash
python sandan_cli.py
```

Commands:

| Command | Effect |
|---|---|
| `enter <url\|host:port>` | Scope check → INDEX act → baseline probe → CLAIM or NEGATIVE act |
| `paths <host:port>` | Oracle sweep, 250 candidates, at ≤8 req/s |
| `files <host>` | Artifact listing (build step 5) |
| `read <file\|card-id>` | Expand a file or a card |
| `evidence <card-id>` | Print the raw evidence JSON |
| `verdict [card-id]` | No arg: run stage 5 for current target. With arg: show an existing card. |
| `next` | Chosen next action from the last stage-5 card |
| `cover` | Coverage ledger |
| `budget` | Spend balance |
| `cards [N]` | List N most recent Evidence Cards |
| `stage <1-5>` | Print the stage's axiom |
| `axioms` | A1–A16 with reserved status |
| `reject [n]` | Last n A10 rejections |
| `resume` | Reload from the latest checkpoint |
| `pause` | Halt new scheduling; in-flight requests complete or interrupt |
| `stop` | Local CLI only; REFUSE over WebSocket (spec §5.4) |
| `demo` | Hardcoded card stream through the render pipeline (audit-traced; not written to the cards table) |
| `help` | Verb list |

While a long command is running, subsequent commands return `busy: previous command still running`. The connection stays open, and acts continue streaming.

## `08  PROJECT STRUCTURE`

```text
sandan/
├── main.py                     # Uvicorn entry; boot order; mounts routers
├── config.py                   # Config loader with hardcoded fallback
│
├── defaults/                   # Shipped defaults; every key has a fallback
│   ├── config.yaml             # rate=8, timeout=10, retries=3, snapshot_s=30
│   ├── scope.yaml              # EMPTY by default — nothing runs
│   ├── axioms.txt              # Canonical A1–A16; A9/A15 reserved
│   ├── wordlist.txt            # 250 candidate paths
│   ├── oracle_signals.txt      # Signal → verdict mapping (rev-1)
│   ├── real_fields.txt         # waiver, access_note, Record, final, challenge_secret
│   ├── decoy_fields.txt        # desk_note, supervisor_note, advisory, FLAG, ...
│   └── decoy_corpus.txt        # 210-line paraphrase corpus for display classifier
│
├── core/
│   ├── persist.py              # SOLE owner of SQLite, snapshot, acts.log
│   ├── resume.py               # Boot sequencing; called by main.py only
│   ├── state.py                # Single source of truth in memory
│   └── loop.py                 # Fixed-order cycle driver
│
├── security/
│   ├── auth.py                 # Token + Origin + Bearer checks
│   └── scope.py                # Two-boundary scope gate
│
├── net/
│   ├── governor.py             # Token bucket ≤8 req/s
│   ├── client.py               # httpx wrapper, scope re-check, retries
│   ├── baseline.py             # One safe GET, then baseline
│   └── oracles.py              # Signal table → verdict mapping
│
├── stages/
│   ├── s1_read.py … s5_negative.py    # Five stages, one card each
│
├── index/
│   ├── cards.py                # Card build + strict/soft validate
│   ├── artifacts.py            # File listing + read accessors
│   └── graph.py                # Nodes, edges, coverage; structural validator
│
├── speak/
│   ├── acts.py                 # Act types, contracts, emit()
│   ├── ansi.py                 # SGR → safe span class
│   └── render.py               # Act → HTML with sanitize + linkify
│
├── term/
│   ├── ws.py                   # /ws/term; handshake, non-blocking dispatch
│   ├── commands.py             # Verb dispatcher
│   ├── htmlsafe.py             # Bleach whitelist, parser fallback
│   ├── linkify.py              # URL/IP/host:port → data-entry anchors
│   └── decoy_classifier.py     # Display-only (never controls behaviour)
│
├── api/
│   └── routes.py               # REST endpoints only
│
└── views/
    ├── index.html, terminal.html, fallback.html
    └── panel_axioms.html, panel_graph.html, panel_ledger.html, card.html

data/                           # Runtime state (never committed)
├── sandan.db                   # SQLite WAL
├── sandan.snapshot.json        # Derived mirror, written every 30 s
├── token                       # 256-bit, mode 0600
└── logs/acts.log               # Append-only JSONL, fsynced per act
```

**Ownership rule:** each file has one owner. No module imports another's internals. `persist.py` is the only writer of storage; `state.py` is the only thing stages import for persistence; `resume.py` is the only boot sequencer. The `cards.py` validator is the only A14 gate.

## `09  EVIDENCE CARDS & REPORTING`

Every stage's output is a card. The schema (spec §5.5) is fixed:

```json
{
  "id": "card-42",
  "stage": 2,
  "entry": "http://target.example:8080",
  "link": "http://target.example:8080",
  "action": "ORACLE-SWEEP",
  "reachable": true,
  "verdict": "finding",
  "evidence": { "...": "..." },
  "next": {
    "action": "GET /admin/config",
    "reason": "A2 pointer"
  }
}
```

**`reachable` is tri-state.** `true` means we got a response. `false` means transport failure (connect refused, DNS failure, or all probes 404). `null` means inconclusive — timeouts after retries, or no probe was possible. `null` and `false` are distinct and the card validator refuses any other value.

**`verdict` is one of `finding`, `gated`, `stub`, `missing`, `inconclusive`.** A3 requires that `gated` (auth required), `stub` (empty handler), and `missing` (no handler) are never collapsed into each other.

**Every negative carries a method.** A `NEGATIVE` act requires `claim` and `method` in its evidence (A5). `s5_negative.py` writes a full method statement naming the baseline result, the config (`timeout`, `retries`, `rate`, `per_host_concurrency`), the per-signal counts, the coverage total, and `wal=spec-4.2`. A reader can reconstruct exactly what was tried from the card alone.

**Verdicts never claim truth.** Every `VERDICT` act carries `confidence: high|medium|low` and a `method` string. A11 forbids the tool from saying "vulnerable" — only "here's what I saw, here's how I saw it, here's how confident I am."

Use the evaluation outputs in the `cards` table rather than relying on which acts look interesting. The five stage-2 and stage-5 cards for a target are the assessment deliverable.

## `10  API SURFACE`

All endpoints require `Authorization: Bearer <token>`.

| Method | Path | Returns |
|---|---|---|
| GET | `/` | Project file view (index.html) |
| GET | `/terminal` | Terminal UI (terminal.html) |
| GET | `/fallback` | Minimal zero-JS template |
| GET | `/api/axioms` | A1–A16 JSON with status |
| GET | `/api/graph` | Nodes, edges, violations |
| GET | `/api/state` | Stage, entry, budget, paused/stopped, degraded |
| GET | `/api/coverage` | Coverage rows + verdict histogram |
| GET | `/api/cards?page=N&limit=M&stage=S` | Paged card summaries |
| GET | `/api/cards/{id}` | Full card (evidence + next parsed from JSON) |
| GET | `/api/health` | DB ok, snapshot verified, last act ts, degraded |
| WS | `/ws/term` | Bearer or `Sec-WebSocket-Protocol` at handshake; Origin allowlist enforced |

There is no `/api/stop` — graceful stop is a local CLI action only (spec §5.4).

## `11  TROUBLESHOOTING`

**`boot refused: token file data/token has mode 0o777`**  
You're on `/mnt/c` (WSL's default drvfs mount). Move the project to a native filesystem (`~/sandan` or `/root/sandan`) — spec §6.2 requires mode `0600` and WSL reports `0777` on NTFS. Alternatively, enable WSL metadata via `/etc/wsl.conf` and `wsl --shutdown`.

**`REFUSE scope reason=unreadable`** in the acts log  
`defaults/scope.yaml` failed to parse. Run `python -c "import yaml; yaml.safe_load(open('defaults/scope.yaml'))"` — the traceback names line and column. Common cause: flow-style YAML (`authorized: [ - host: ... ]`) mixed with block style.

**`[persist] DEGRADED: insert_node failed: UNIQUE constraint failed`**  
The `nodes` table on disk was created by an old `bootstrap.db` before the schema in `persist._SCHEMA_SQL` was finalized. `DROP TABLE nodes;` and restart — the correct schema will be created. Also delete `defaults/bootstrap.db` if it exists (the app doesn't require it).

**`[persist] DEGRADED: SQLite objects created in a thread can only be used in that same thread`**  
The `Persist` class needs the thread-local connection patch from batch 9. `conn` should be a property, not an attribute. If you see this, your `persist.py` is older than the fix in `sandan/core/persist.py` — refresh the file.

**`websockets.exceptions.ConnectionClosedError: keepalive ping timeout`**  
Either the CLI is missing `ping_interval=None`, or the server has a synchronous `commands.dispatch` inside the WS handler. Both fixes are in §07 and in `sandan/term/ws.py`. Confirm with `grep -n 'to_thread' sandan/term/ws.py`.

**`AttributeError: module 'websocket' has no attribute 'create_connection'`**  
Another PyPI package has shadowed `websocket-client`. Use `websockets` (plural, asyncio) instead, or `websocat`. The CLI uses `websockets`.

**`budget: balance=0.0`** — every network attempt debits A7. The last `spend` row's balance is the current balance. Raise `budget_total` in `defaults/config.yaml` and insert a credit line: `INSERT INTO spend (ts, action, cost, balance) VALUES (strftime(...), 'operator-reset', -10000, 10000);`. See §06 for the flow.

**`stopped=budget` in a `[HANDOFF]`** — the sweep halted before candidate 1 because the balance was < 1.0. Same fix as above.

**Every verdict is `inconclusive`** — check the stage-2 card's `evidence.counts`. High `inconclusive` count = timeouts → the target is rate-limiting or blocked. High `missing` count = 404s → the wordlist doesn't match the target's surface. Both are honest outcomes; neither is a bug.

**Long sweep blocks the terminal**  
Apply the non-blocking WS handler in `sandan/term/ws.py` (batch 10). The fix wraps `commands.dispatch` in `asyncio.to_thread` and streams acts as they are written, so `curl` to `/api/health` stays under 100 ms even mid-sweep.

## `12  TEST SUITE`

```bash
cd ~/sandan
source .venv/bin/activate
pytest -q
```

Expected: **155 passed, 1 warning** in ~9 seconds.

The suite covers: axiom reference integrity (`test_axiom_refs.py`), auth and origin (`test_auth.py`), config and scope fallbacks (`test_bulletproof.py`, `test_scope.py`), persistence and resume (`test_persist_resume.py`, `test_snapshot.py`, `test_wal_crash.py`), the loop order (`test_loop.py`), the governor rate cap (`test_governor.py`), oracles and signal-table mapping (`test_oracles.py`), the sanitizer's hostile corpus (`test_sanitizer.py`), the decoy classifier (`test_decoy_classifier.py`), the field filter (`test_field_filter.py`), and SGR mapping (`test_ansi.py`).

Two flake risks:
- `test_governor.py::test_burst_then_rate_capped` uses wall-clock timing; on very slow CI the upper bound may fail. Retry once.
- `test_decoy_classifier.py::test_corpus_is_not_degraded` requires `defaults/decoy_corpus.txt` to have ≥200 entries. The shipped corpus has 210.

## `13  RESPONSIBLE USE`

SANDAN performs network requests. It only runs against hosts and ports listed in `defaults/scope.yaml`. **The shipped scope is empty — nothing runs by default.** Adding a target you are not authorized to test puts real traffic on someone else's server.

The scope list is honoured at two boundaries: at the stage entry (`commands._cmd_enter` and `_cmd_paths`) and again at the HTTP client (`net/client.py`). Redirects are re-checked against scope before any follow. A stage cannot bypass the gate by constructing its own request.

The rate governor enforces ≤8 req/s globally and per-host concurrency of 1. The spend ledger enforces a budget per attempt. Both are deliberate — the tool is designed to be boring, slow, and accountable.

Predictions and verdicts are **never** authoritative. A `finding` means "this endpoint exists and answered"; it is not a claim about vulnerability. Every verdict carries `confidence` and `method` strings. Review the evidence, not the badge.

## `14  REFERENCES & STATUS`

- **Specification:** SANDAN Technical Project Documentation v3.2 (supplied separately; section 12 referenced by A9/A15 owner assignment and multi-operator decision, marked missing in the spec)
- **Open issues from spec** (per the README shipped with the scaffold):
  1. Section 12 missing — A9/A15 owner, multi-operator, CLI `stop` details
  2. A6 describes ~10 req/s; section 11 operational cap is 8. Implemented as 8.
  3. `bleach` vs hand-rolled sanitizer — shipped with bleach primary and a parser fallback
  4. `api/ws.py` removed — `/ws/term` lives in `term/ws.py` only
  5. Wordlist: spec §8 says 250; README test note said 50. Ships with 250 in the file, 50 inline fallback.
  6. Decoy corpus: spec §8 requires ≥200; ships with 210.
  7. Axiom file column order: `id | text | status`
  8. Default port: not stated in the spec; `config.yaml` uses 8000

**Current release:** v3.2 — all five stages, the API, the WebSocket terminal, and 155 tests pass. Interfaces, reproducibility features, and workflows may change.

---

```text
[ SANDAN // v3.2 ]
READ BEFORE REQUEST. WRITE BEFORE ACT. CONFESS BEFORE CONCLUDE.
EVERY ACTION ACCOUNTED FOR. EVERY STAGE LEAVES EVIDENCE.
```

**Persistent. Fallback-first. Scope-bound.**
