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
## Threaded and campaign posting model

Multi-post social output is represented as an `action_group`, never as one opaque adapter call. Use `SocialThreadPlanner` to create X/Threads chains or multi-platform campaigns:

- the first item is a `publish_post` action;
- later items are `reply_to_post` actions whose `predecessor_action_id` points at the previous ledger action;
- dry-run previews can be rendered for the whole group with `Executor.execute_group(group_id)` and record `network_write: false` for every child action;
- group live approval is rejected until every child has a completed dry-run preview;
- live child replies resolve their predecessor's recorded adapter `remote_id` at execution time, so a second/third post cannot publish as an orphan if the previous post failed or never returned a remote id;
- failure policy is `block_dependents_keep_completed_posts`: already completed external posts are not rolled back, and dependent unpublished children are blocked in the ledger.

This means X/Threads thread bursts and multi-platform campaign drops are prepared together, audited together, and approval-gated together, while actual live execution remains ledger-serial for dependent replies because social platforms do not provide cross-post atomic transactions.
## Persona and supervised self-improvement

Persona is now explicit config, not hidden prompt text. `config.example.yaml` contains a `persona` section with name, language, voice, humor/sarcasm levels, and a `voice_guide_path`. `python -m social_agent persona --platform x` renders the prompt context and digest that can be attached to Hermes/Codex/Claude tasks and stored in ledger action metadata.

Self-improvement is supervised by design:

1. Outcomes are recorded against existing ledger actions with `record-outcome` or `OutcomeCollector`.
2. `propose-improvement` creates a staged Markdown proposal under `memory/wiki/proposed-learnings/` and a row in `improvement_proposals`.
3. Promotion to `voice-guide.md` requires an `agent_memory_write` ledger action that has been reviewed/completed. No source or engagement metric can rewrite the active voice guide directly.

## Real HTTP adapter boundary

The default test/runtime transport is still fake and produces no network writes. A real official-API boundary exists as `UrllibSocialHttpTransport`, but it must be explicitly injected/configured for manual live readiness work. It resolves bearer tokens from environment variables named from profile labels, for example `SOCIAL_AGENT_CREDENTIAL_X_LOCAL` for profile `x-local`, and records only the profile label in local audit data.

