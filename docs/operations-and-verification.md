# Operations and Verification Runbook

This runbook converts the PRD/test-spec requirements into concrete operator and CI checks for the local social-agent daemon.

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
python -m compileall src tests
python -m pytest
python -m social_agent migrate --db .local/verification.sqlite3
python -m social_agent doctor
python -m social_agent run --dry-run --once
```

For long-running hardening:

```bash
python -m pytest tests -m soak
python -m pytest tests -m crash_recovery
python -m pytest tests -m abuse
```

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
- Memory writes appear only in raw-log/wiki compiler modules and are preceded by redaction/provenance checks.
- Subprocess/shell execution is absent from chat command handlers and coding-agent task dispatch.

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
