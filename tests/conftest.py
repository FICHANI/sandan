"""
No production behaviour is mocked beyond persist/state stubs used only where
the module under test does not touch storage. All real-module fixtures use
temporary paths (tmp_path) so tests do not collide with data/ or defaults/.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# ---------------------------------------------------------------------------
# Paths / persistence
# ---------------------------------------------------------------------------
@pytest.fixture
def data_dir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    return d


@pytest.fixture
def persist(data_dir):
    from sandan.core.persist import Persist
    p = Persist.open(
        data_dir / "sandan.db",
        data_dir / "logs" / "acts.log",
        data_dir / "sandan.snapshot.json",
        bootstrap_path=None,
    )
    try:
        yield p
    finally:
        try:
            p.close()
        except Exception:
            pass


@pytest.fixture
def cfg(data_dir):
    return {
        "bind": "127.0.0.1",
        "port": 8000,
        "allow_remote_bind": False,
        "tls_cert_path": None,
        "tls_key_path": None,
        "token_file": str(data_dir / "token"),
        "config_path": str(data_dir / "config.yaml"),
        "scope_file": str(data_dir / "scope.yaml"),
        "log_level": "INFO",
        "rate": 8,
        "timeout": 10,
        "retries": 3,
        "per_host_concurrency": 1,
        "redirects_followed": False,
        "snapshot_s": 30,
        "stage1_required": True,
        "max_input_bytes": 1048576,
        "allowed_origins": ["http://127.0.0.1:8000"],
        "operator_roles": ["operator"],
    }


@pytest.fixture
def state(persist):
    from sandan.core.state import State
    return State.from_persist(persist)


# ---------------------------------------------------------------------------
# Security stubs
# ---------------------------------------------------------------------------
@pytest.fixture
def scope_empty():
    from sandan.security.scope import Scope
    return Scope([], persist=None)


@pytest.fixture
def scope_simple():
    from sandan.security.scope import Scope, Rule
    rules = [Rule(host="target.internal", cidr=None, ports=[8080])]
    return Scope(rules, persist=None)


@pytest.fixture
def auth_basic():
    from sandan.security.auth import Auth
    return Auth("test-token-12345", ["http://127.0.0.1:8000"])


# ---------------------------------------------------------------------------
# Mock helpers (not DB-backed) — for tests that only need act recording
# ---------------------------------------------------------------------------
class MockPersist:
    def __init__(self):
        self.acts: list[dict] = []
        self.cards: list[dict] = []
        self.nodes: list[dict] = []
        self.edges: list[dict] = []
        self.spends: list[tuple] = []
        self.conn = None
        self.degraded = False

    def insert_act(self, **kw):
        self.acts.append(kw)
        return len(self.acts)

    def insert_card(self, card, **kw):
        self.cards.append(card)
        return len(self.cards)

    def record_response(self, *a, **kw):
        return (0, [])

    def spend(self, action, cost, balance=None):
        self.spends.append((action, cost))
        return 0.0

    def checkpoint(self, *a, **kw):
        return None


class MockState:
    def __init__(self):
        self.stage = 0
        self.entry = None
        self.paused = False
        self.stopped = False
        self.degraded: dict[str, str] = {}

    def degrade(self, key, reason):
        self.degraded[key] = reason


@pytest.fixture
def fake_persist():
    return MockPersist()


@pytest.fixture
def fake_state():
    return MockState()


# ---------------------------------------------------------------------------
# Helpers (importable by tests as `from tests.conftest import ...`)
# ---------------------------------------------------------------------------
def make_bulletproof_defaults(base: Path, *, with_axioms: bool = True) -> Path:
    """Write a minimal valid defaults/ tree under `base`. Returns the dir."""
    defaults = base / "defaults"
    defaults.mkdir(exist_ok=True)
    (defaults / "scope.yaml").write_text("authorized: []\n", encoding="utf-8")
    if with_axioms:
        lines = []
        for i in range(1, 17):
            status = "reserved" if i in (9, 15) else "active"
            lines.append(f"A{i} | Test axiom {i} | {status}")
        (defaults / "axioms.txt").write_text("\n".join(lines) + "\n",
                                              encoding="utf-8")
    return defaults