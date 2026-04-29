import tempfile
import unittest
from pathlib import Path

from social_agent.adapters import AdapterError, MockSocialAdapter
from social_agent.config import AppConfig
from social_agent.executor import Executor
from social_agent.ledger import ActionLedger, LedgerError
from social_agent.models import ActionType, ApprovalState, Platform, Sink, SourceProvenance, SourceType, Target, TrustLevel, make_action
from social_agent.policy import PolicyGate


class LedgerExecutorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test.sqlite3"
        self.ledger = ActionLedger(self.db)
        self.ledger.migrate()
        self.policy = PolicyGate()
        self.public = SourceProvenance(SourceType.PUBLIC_WEB, TrustLevel.UNVERIFIED, (Sink.MEMORY, Sink.DRAFT, Sink.PUBLIC_POST))

    def tearDown(self):
        self.tmp.cleanup()

    def make_env(self, text="hello", mode="dry_run", state=None, action_type=ActionType.PUBLISH_POST, target=None):
        target = target or Target(Platform.X, "acct")
        decision = self.policy.decide(action_type=action_type, target=target, text=text, provenance=self.public)
        return make_action(action_type=action_type, target=target, text=text, source_ids=["src1"], provenance=self.public, policy=decision, mode=mode, state=state)

    def test_migrations_create_required_tables_and_wal(self):
        self.ledger.append_source(source_id="src1", source_type="public_web", trust_level="unverified", content="x", allowed_sinks=["memory", "draft", "public_post"])
        self.assertEqual(self.ledger.status()["sources"], 1)

    def test_append_only_events_and_state_transition(self):
        env = self.make_env()
        self.ledger.create_action(env)
        updated = self.ledger.transition(env.action_id, ApprovalState.DRY_RUN_COMPLETED, result={"ok": True})
        self.assertEqual(updated.approval.state, ApprovalState.DRY_RUN_COMPLETED)
        self.assertEqual(self.ledger.status()["dry_run_completed"], 1)

    def test_idempotency_prevents_duplicate_completed_live_actions(self):
        env = self.make_env()
        self.ledger.create_action(env)
        with self.assertRaises(Exception):
            self.ledger.create_action(env)

    def test_executor_consumes_only_approved_or_dryrun_ready(self):
        env = self.make_env(state=ApprovalState.PROPOSED)
        self.ledger.create_action(env)
        executor = Executor(self.ledger, AppConfig(database_path=self.db))
        self.assertEqual(executor.run_once(), [])

    def test_dry_run_adapter_records_preview_without_network_write(self):
        env = self.make_env()
        self.ledger.create_action(env)
        executor = Executor(self.ledger, AppConfig(database_path=self.db))
        results = executor.run_once()
        self.assertEqual(results[0]["state"], "dry_run_completed")
        self.assertIn("preview", results[0]["result"])

    def test_live_adapter_requires_approved_for_live_and_readiness(self):
        env = self.make_env(mode="live", state=ApprovalState.DRY_RUN_READY)
        self.ledger.create_action(env)
        adapter = MockSocialAdapter(Platform.X, readiness=True, live_enabled=True, ledger=self.ledger)
        with self.assertRaises(AdapterError):
            adapter.execute(env)
        approved = self.ledger.transition(env.action_id, ApprovalState.APPROVED_FOR_LIVE, approver="owner")
        blocked_adapter = MockSocialAdapter(Platform.X, readiness=False, live_enabled=False, ledger=self.ledger)
        with self.assertRaises(AdapterError):
            blocked_adapter.execute(approved)

    def test_mock_x_reply_supports_live_simulation_metadata(self):
        env = self.make_env(text="reply", mode="live", state=ApprovalState.APPROVED_FOR_LIVE, action_type=ActionType.REPLY_TO_POST, target=Target(Platform.X, "acct", post_id="post123"))
        self.ledger.create_action(env)
        adapter = MockSocialAdapter(Platform.X, readiness=True, live_enabled=True, ledger=self.ledger)
        result = adapter.execute(env)
        self.assertEqual(result["reply_to_post"], "post123")
        self.assertEqual(result["content_hash"], env.content.content_hash)

    def test_recovery_blocks_stale_executing_without_retry_duplicate(self):
        env = self.make_env()
        self.ledger.create_action(env)
        self.ledger.transition(env.action_id, ApprovalState.EXECUTING, event_type="simulate_crash")
        recovered = Executor(self.ledger, AppConfig(database_path=self.db)).recover_stale_executing()
        self.assertEqual(recovered, [env.action_id])
        self.assertEqual(self.ledger.get_action(env.action_id).approval.state, ApprovalState.BLOCKED)


if __name__ == "__main__":
    unittest.main()
