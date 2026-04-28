# Implementation Review Notes

Review date: 2026-04-28
Scope: phases 0-8 from `.omx/plans/prd-social-agent.md` and `.omx/plans/test-spec-social-agent.md`.

## Review status

This document records the quality gates the implementation must satisfy before live social or command-plane side effects are enabled. At the time of this review pass, the repository contains the portability scaffold (`README.md`, `config.example.yaml`, `.env.example`, `scripts/`) plus an initial partial Python implementation in `src/social_agent/` and tests under `tests/`. Treat any unchecked item below as a release blocker until a later worker verifies it against the completed code.


## Current code review findings

These findings are based on the files present during worker-3's pass and should be rechecked after implementation workers finish their lanes.

### Release-blocking gaps

- The CLI/command/pipeline compatibility modules are now present, but the implementation has split action/ledger surfaces (`actions.py` and `ledger.py`) with different envelope shapes. Final integration should choose one canonical action model or clearly isolate compatibility shims.
- `pyproject.toml` declares an empty `dev` extra, so `pip install -e .[dev]` does not install `pytest`; a fresh clone cannot run the documented test suite without extra manual setup.
- Two schema/action surfaces currently appear to diverge: `src/social_agent/storage.py`/`actions.py` create/use `memory_items`, `actions(payload)`, and `agent_tasks(status, transcript, ...)`, while `src/social_agent/ledger.py`/`coding_agents.py` expect typed envelopes and `agent_tasks(target_channel, repo, timeout_seconds, ...)`. Pick one migration path before declaring portability or fresh-clone readiness.
- The current workspace has no `.git/` metadata, so team workers cannot produce the required integration commits until git metadata is provided or initialized by the lead.

### Safety issues to verify in code

- `PolicyGate.decide()` should not downgrade hard blockers to `needs_human_approval` for X replies. If political, hate, sexual, rumor, secret, private-source, or other blocking reasons exist, the decision should remain `blocked` even when the action type is `reply_to_post`.
- Tests and model hashing need one consistent contract. `Content` validates `content_hash` against the text, while some tests provide hashes for different strings; the action-construction helper should either compute hashes centrally or tests should pass matching hashes.
- `SourceProvenance` and other dataclasses should normalize string inputs or public helpers/tests should construct them through `from_dict`; string-backed fields can otherwise reach `.to_dict()` paths that expect enum `.value` attributes.
- The no-dependency YAML parser is acceptable for the current example file only if future config shapes stay simple. If nested lists of objects become operationally important, add explicit validation rather than silently ignoring unsupported YAML.
- Live adapter methods are gated, but the final release review should confirm every adapter call is reachable only through `Executor` consuming a persisted ledger action and not through direct imports from command/research code.

### Positive observations

- The current model layer centralizes platform/action/state/provenance constants and validates action envelopes, though integration still needs one canonical enum/string contract.
- `config.example.yaml`, `.env.example`, `.gitignore`, and scripts already align with the fresh-clone and private-state portability goals.
- Policy code contains first-pass checks for forbidden content/actions, private-source public posting, X AI reply metadata, Discord allowlists, and arbitrary shell patterns.


### Latest verification snapshot

A temporary pytest environment was created outside the repo at `/tmp/social-agent-worker3-venv` to avoid changing project dependencies. `PYTHONPATH=src /tmp/social-agent-worker3-venv/bin/python -m pytest -q` failed during collection/import. Subsequent CLI smoke checks also failed after concurrent implementation edits. Current observed failures:

- `python -m social_agent migrate/doctor/run/propose` fails while importing `social_agent.adapters`: a second appended `MockXAdapter(MockSocialAdapter)` class references undefined `MockSocialAdapter`.
- `social_agent.adapters.py` appears to contain two incompatible adapter implementations in one file: one ledger-bound string/dataclass model and one older enum/dataclass compatibility model appended below it.
- Tests and source disagree on model contracts: some tests/imports expect enum names such as `ApprovalState`/`ActionType`; the current `models.py` exposes string constants and dataclasses.
- Because collection/import stops early, integration, abuse, soak, and CLI test coverage is not yet trustworthy.

## Non-negotiable invariants

1. **Ledger-first side effects**: every external write must be represented as a typed action envelope and appended to SQLite before an adapter is called.
2. **Executor-only adapter calls**: Telegram, Discord, X, Threads, filesystem memory writes, and coding-agent delegation must not be invoked directly from chat command handlers, research code, draft generation, or LLM output.
3. **Dry-run by default**: fresh clone setup and daemon startup must default to dry-run, paused-safe behavior when credentials/readiness flags are missing.
4. **Readiness-gated live adapters**: X and Threads live calls, including `reply_to_post`, require adapter `live_enabled`, manual live enable, policy wiring, idempotency tests, rate-limit configuration, and mocked tests.
5. **Official APIs only**: X/Threads use official API paths; Discord uses bot/application APIs; Telegram uses Bot API. Browser automation, selfbots, unofficial/private APIs, and user-token automation are forbidden.
6. **Private-to-public boundary**: private Discord/DM/local-note sources cannot target public posts unless explicitly approved and provenance/allowed sinks say the target is legal.
7. **No arbitrary shell from chat**: Discord/Telegram commands may create typed `delegate_agent_task` envelopes only for allowlisted repos/channels/agents and bounded runtimes.
8. **Idempotency and leases**: retries, crash recovery, and live simulation must not duplicate completed actions with the same idempotency key.
9. **Sanitized memory**: LLMWiki writes are compiled from raw evidence with provenance, retention class, confidence, allowed sinks, and secret/PII redaction.
10. **Auditable decisions**: `/why <action_id>` or equivalent diagnostics must reconstruct source IDs, policy verdict, approval state, adapter result, and errors.

## Code-quality checklist by phase

### Phase 0: runtime, scaffold, and config

- [ ] Config loader reads defaults from `config.example.yaml` and environment overrides without requiring secrets for dry-run.
- [ ] `doctor` reports missing credentials/readiness gates as warnings, not crashes, on a fresh clone.
- [ ] `migrate` creates the full SQLite schema from scratch and is idempotent.
- [ ] `.gitignore` excludes private credentials, DB/WAL files, raw logs, live wiki memory, OAuth/session caches, temp files, screenshots, and artifacts.
- [ ] CLI commands exit non-zero only for true failures; safe missing live credentials remain actionable diagnostics.

### Phase 1: SQLite action ledger and state machine

- [ ] Action envelope validation rejects invalid platform/action combinations before ledger append.
- [ ] State transitions are explicit and transactional; code does not mutate state with ad hoc strings.
- [ ] Append-only events preserve history; current-state projections are derived or updated in the same transaction.
- [ ] Live execution checks approval state and mode at the last possible moment before adapter invocation.
- [ ] Lease recovery checks remote/platform result before retrying an action that may have executed.

### Phase 2: policy, safety, and abuse protection

- [ ] Policy gate blocks forbidden content/actions: politics, hate, sexual content, rumors as fact, private-source public posting, follow/unfollow, automated likes, X browser automation, Discord selfbots, account deletion/password changes.
- [ ] X AI replies are represented as official-API `reply_to_post` actions with policy-risk metadata, not as generic posts.
- [ ] Untrusted source text is always data; it cannot change system/developer instructions, policy state, approval state, adapter readiness, or config.
- [ ] Similarity/plagiarism checks compare against inspirations and prior post ledger before a draft can become dry-run-ready.

### Phase 3: Telegram/Discord control plane

- [ ] Handlers authenticate owner/user/channel IDs before creating action proposals.
- [ ] `/pause`/kill switch prevents executor consumption immediately and persists across restart.
- [ ] `/approve` and `/reject` operate on existing ledger actions and write audit events.
- [ ] Command handlers return previews/status, never direct adapter writes.
- [ ] Unauthorized commands are rejected and audited without leaking policy/config details.

### Phase 4: LLMWiki memory

- [ ] Raw logs remain private and append-only; compiled wiki pages are sanitized summaries.
- [ ] Memory writes use atomic file replacement to avoid partial pages.
- [ ] Memory import validates schema version, scans for secrets/PII, and refuses destructive overwrite unless forced.
- [ ] Memory export omits secrets and private raw logs by default.
- [ ] Memory-derived draft suggestions include source IDs and a “why safe to post” explanation.

### Phase 5: research, draft, and social dry-run pipeline

- [ ] Research ingestion stores public-source provenance and trust level before draft generation.
- [ ] Draft generation produces original Korean casual/comedic variants without copying source structure.
- [ ] Dry-run adapters render payload previews and audit records without network writes.
- [ ] Unverified factual claims are marked uncertain or blocked; public posts cite/source their inspirations internally.
- [ ] Scheduler backoff prevents runaway retries and unbounded queue/log growth.

### Phase 6: live X/Threads adapter paths

- [ ] X `publish_post` and `reply_to_post` share the same ledger, approval, readiness, idempotency, policy, and rate-limit checks.
- [ ] Threads publishing remains disabled until official docs/scopes/app review/rate limits are recorded.
- [ ] Adapter code accepts only approved envelopes, not arbitrary text payloads.
- [ ] Adapter readiness state includes docs review date/URL, required scopes, credential presence, mocked tests, dry-run preview, rate limits, policy wiring, and manual live enable.
- [ ] Live adapters record platform IDs/results back into the ledger before completion.

### Phase 7: Discord coding-agent orchestration

- [ ] `/agent <task>` creates a typed `delegate_agent_task` action envelope.
- [ ] Agent/channel/repo allowlists are enforced before dispatch.
- [ ] Task text is validated as a request, not executed as shell.
- [ ] Coding-agent context is isolated from social/API tokens.
- [ ] Transcripts and summaries are redacted before memory writes or public use.

### Phase 8: verification, soak, and operations

- [ ] Unit, integration, E2E, security/abuse, observability, long-run soak, crash/restart, and memory rebuild tests are runnable from a fresh clone.
- [ ] `doctor` detects unhealthy DB paths, stale leases, disabled readiness gates, missing credentials, and memory compiler errors.
- [ ] Log rotation and DB backup are covered before migrations.
- [ ] Safe mode, pause state, leases, and adapter-disabled state survive process restart.
- [ ] No known external side-effect path bypasses the ledger in code search/review.

## Review procedure for later code passes

Use this repeatable procedure after each implementation merge:

1. Search for direct adapter/network/file side effects outside executor and memory compiler boundaries.
2. Trace each command handler from input to ledger proposal; verify it never calls adapters directly.
3. Trace each adapter public method; verify it accepts action envelopes and re-checks approval/readiness/idempotency.
4. Run migration on an empty DB, then restart and run recovery tests for stale leases.
5. Run abuse tests with prompt injection, private-source public-post attempts, arbitrary shell text, and unauthorized Discord/Telegram users.
6. Confirm fresh-clone commands in README still work without real credentials in dry-run mode.

## Current risks / open review items

- The workspace is not currently a Git repository, so this worker cannot create the required integration commit until the team lead provides or initializes git metadata.
- The source and test trees were partial during this pass; code-level review must be repeated after implementation/test workers land the missing modules and update the tests.
- `README.md` is intentionally not edited in this pass to avoid shared-file conflicts; link this document from README during final integration.
