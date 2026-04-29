# Hermes-first Social Agent Runbook

This project treats Hermes Agent as the orchestration brain and `social_agent` as the ledger/policy execution gateway.

## Safe default setup

1. Install Hermes separately if you want the real brain path; tests use `FakeHermesGateway` and do not require it.
2. Sign in to Codex/ChatGPT and Claude through their local CLIs. Store only profile labels (`codex-local`, `claude-local`) in config.
3. Run dry-run verification only:

```bash
python3 -m compileall src tests
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m social_agent migrate --db /tmp/social-agent-test.sqlite3
PYTHONPATH=src python3 -m social_agent doctor --config config.example.yaml
PYTHONPATH=src python3 -m social_agent run --dry-run --once --db /tmp/social-agent-test.sqlite3
```

## Ledger invariant

No external write may happen unless a ledger action exists and is in an executable state. Hermes tools, messaging clients, memory writes from agents, research ingestion, and official social adapters must route through the gateway.

## Live adapter readiness

X, Threads, and Instagram official adapters require every readiness flag plus `live_enabled`. Cookie/private-session and anti-bot bypass paths are disabled in `experimental` config and are not part of normal CI.

## Inspecting actions

Use the ledger `why(action_id)` method to view provider name/version, prompt/result digests, artifact paths, allowed tools, credential profile ID, and correlation ID.
