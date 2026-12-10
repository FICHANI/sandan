"""sandan/net — client, governor, baseline, oracles.

Public-surface re-exports only. Each submodule is a sole owner.

    from sandan.net import governor, client, baseline, oracles
    gov = governor.Governor(cfg["rate"], per_host_concurrency=cfg["per_host_concurrency"])
    cli = client.SafeClient(cfg, scope, gov)
    out = baseline.probe(cli, persist, state, host, port)
    swp = oracles.sweep(cli, persist, state, host, port)
"""

from __future__ import annotations

from sandan.net import baseline, client, governor, oracles
from sandan.net.baseline import probe as probe_baseline
from sandan.net.client import ProbeResult, SafeClient
from sandan.net.governor import Governor, GovernorTrip
from sandan.net.oracles import (
    OracleHit,
    SignalRule,
    SweepResult,
    classify as classify_oracle,
    load_signal_table,
    load_wordlist,
    sweep as oracle_sweep,
)

__all__ = [
    "baseline", "client", "governor", "oracles",
    "ProbeResult", "SafeClient",
    "Governor", "GovernorTrip",
    "probe_baseline",
    "OracleHit", "SignalRule", "SweepResult",
    "classify_oracle", "load_signal_table", "load_wordlist", "oracle_sweep",
]