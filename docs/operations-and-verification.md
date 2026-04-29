# Operations and Verification Runbook

This runbook converts the PRD/test-spec requirements into concrete operator and CI checks for the local social-agent daemon.

The canonical architecture is Hermes-first: Hermes, local Codex/Claude CLI providers, messaging gateways, research tools, and social adapters may propose work, but write-capable operations must enter the `social_agent` action ledger before any external side effect is attempted. Default verification is dry-run only and must not require real Hermes, GPT, Claude, X, Threads, Instagram, Discord, Telegram, Slack, browser, or OAuth credentials.

## Safe local startup

1. Copy `.env.example` to `.env` and fill only the credentials you intend to use.
2. Keep `SOCIAL_AGENT_LIVE_ENABLED=false` for initial setup.
3. Run:

   ```bash
   python -m venv .venv
   . .venv/bin/activate
   pip install -e .[dev]
   python -m social_agent migrate
   python -m social_agent doctor
   python -m social_agent run --dry-run --once
   ```

4. Treat missing live credentials/readiness flags as expected warnings until an adapter is deliberately enabled.
5. Do not set any adapter `live_enabled: true` until the readiness checklist below is complete and recorded.

## Adapter readiness record

Before enabling a live adapter, record the following in the ledger or an auditable ops note:

| Field | Required evidence |
|---|---|
| Official docs reviewed | URL and review date for platform API and automation/developer policy. |
| Required scopes | Exact OAuth/API scopes and why each is needed. |
| Credentials | Present locally, least privilege, not logged, not available to coding-agent tasks. |
| Mocked tests | Passing unit/integration tests for success, failure, retry, idempotency, and rate limits. |
| Dry-run preview | Payload preview rendered and audited without network write. |
| Rate limits | Configured per adapter/account/action type. |
| Policy wiring | Policy gate classifies and blocks/approves action type correctly. |
| Manual live enable | Operator intentionally enabled the specific adapter/account. |

Live X replies require the same evidence as X posts plus reply-specific policy-risk metadata and target post ID validation.

## Release verification commands

Run the strongest available subset locally and in CI. When a command is unavailable because implementation has not landed yet, record that as a release blocker rather than silently skipping it.

```bash
./scripts/verify
```

`scripts/verify` expands to the required local gate below using a temporary SQLite database:

```bash
python -m compileall src tests
PYTHONPATH=src python -m unittest discover -s tests -v
python -m social_agent migrate --db .local/verification.sqlite3
python -m social_agent doctor --config config.example.yaml --db .local/verification.sqlite3
SOCIAL_AGENT_LIVE_ENABLED=false python -m social_agent run --dry-run --once --db .local/verification.sqlite3
```

For long-running hardening, keep the run fake-provider/dry-run only. The committed unittest soak currently exercises 100 repeated source -> draft -> dry-run preview -> memory cycles and asserts zero live-mode actions plus zero adapter result `network_write` flags:

```bash
PYTHONPATH=src python -m unittest tests.test_verification_soak -v
```

If pytest markers are added later, they may wrap these same dry-run-only checks, but CI must not swap them for live platform calls.

## Hermes/Codex/Claude setup without secrets

- Hermes integration should be selected from the OSS spike result and wired through the BrainProvider/Hermes gateway boundary. Store Hermes provider labels, artifact paths, task IDs, and correlation IDs; do not store raw provider tokens in this repo.
- Codex/ChatGPT should use the operator's local CLI/account session (for example `codex --login` or the current equivalent). Config may reference a profile label such as `codex-local`, never the OAuth refresh token or API key.
- Claude should use the operator's local Claude Code session (`claude` plus the current login flow). Config may reference a profile label such as `claude-local`, never account cookies or OAuth secrets.
- Test doubles/fake providers are the default for automated tests. Real provider checks are manual readiness reviews and must remain read-only or dry-run unless an approved ledger action and live adapter readiness record both exist.

## Ledger bypass audit

Search patterns that should be reviewed before release:

```bash
rg "requests\.|httpx\.|aiohttp\.|urllib|websocket|discord|telegram|tweepy|threads" src tests
rg "open\(|Path\(.*write|write_text|sqlite3.connect|subprocess|os.system" src tests
rg "publish_post|reply_to_post|send_discord_message|delegate_agent_task" src tests
```

Expected results:

- Network/platform writes appear only in adapter modules.
- Adapter writes are reachable only from executor code that consumes approved ledger envelopes.
- Direct construction of write-capable adapters without an `ActionLedger` must fail for live calls, even when readiness flags are otherwise complete.
- Memory writes appear only in raw-log/wiki compiler modules and are preceded by redaction/provenance checks.
- Subprocess/shell execution is absent from chat command handlers and coding-agent task dispatch.

## Dry-run soak procedure

The dry-run soak is the release proof that repeated Hermes-like work cannot leak into live social side effects:

1. Create a temporary DB and wiki directory.
2. Run at least 100 cycles of public-source ingestion, draft generation, `agent_social_intent`/publish-post dry-run action creation, preview rendering, and memory compilation using fake/local providers only.
3. Query SQLite afterward:
   - `actions` contains no `mode='live'` rows.
   - `adapter_results.result_json` contains no `network_write: true`.
   - `status()` reports terminal dry-run states rather than unbounded queued/executing growth.
4. Scan generated wiki/artifacts for token/cookie/private-key patterns.
5. Treat any live action, network-write flag, unhandled exception, or secret match as a release blocker.

The current automated coverage is `tests/test_verification_soak.py`, which also verifies no-ledger-bypass denial for X, Threads, and Discord write-capable live adapter entrypoints.

## Incident controls

Use these controls when anything looks unsafe:

1. Set global pause/safe mode.
2. Disable the affected adapter (`disable_adapter x`, `disable_adapter threads`, etc.).
3. Revoke or rotate platform credentials if a token may have leaked.
4. Inspect ledger actions in `executing`, `scheduled`, `approved_for_live`, and `failed` states.
5. Run `/why <action_id>` for suspicious actions.
6. Export a sanitized evidence bundle without raw private logs.
7. Keep live adapters disabled until the root cause has a regression test.

## Production-hardening acceptance criteria

A build is not production-ready until all of these are true:

- Fresh clone setup works from documented commands.
- Dry-run daemon starts without live credentials.
- All external side-effect actions are ledger-backed and approval/readiness-gated.
- Unit, integration, E2E, abuse, crash-recovery, memory rebuild, and accelerated-soak tests pass.
- `doctor` reports actionable status for DB, credentials, readiness, command surfaces, stale leases, and memory compiler health.
- Logs redact tokens/private snippets and rotate before unbounded growth.
- Safe mode/pause state persists across restart.
- Live X/Threads remain disabled unless an operator has recorded adapter readiness evidence.
- Cookie/private-session adapters and anti-bot bypass tools remain disabled by default; enabling them requires an explicit experimental review, a ledger action, complete readiness evidence, and manual live approval.
