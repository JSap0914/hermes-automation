import tempfile
import unittest
from pathlib import Path

from social_agent.adapters import AdapterError, Executor, MockXAdapter
from social_agent.config import AppConfig
from social_agent.ledger import ActionLedger
from social_agent.models import SourceProvenance, make_action
from social_agent.pipeline import DraftPipeline
from social_agent.policy import PolicyGate


def public_prov():
    return SourceProvenance("public_web", "verified", ["memory", "draft", "public_post"], "https://example.com")


class AdapterPipelineTests(unittest.TestCase):
    def test_adapter_cannot_bypass_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(f"{td}/agent.sqlite3")
            action = make_action(action_type="publish_post", platform="x", text="safe", source_ids=["s1"], provenance=public_prov(), account_or_channel_id="acct")
            with self.assertRaises(AdapterError):
                MockXAdapter(ledger).publish_post(action)

    def test_dry_run_executor_renders_preview_and_completes(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = AppConfig()
            cfg.runtime.database_path = f"{td}/agent.sqlite3"
            cfg.runtime.wiki_dir = f"{td}/wiki"
            ledger = ActionLedger(cfg.runtime.database_path)
            action = make_action(action_type="publish_post", platform="x", text="safe dry-run", source_ids=["s1"], provenance=public_prov(), account_or_channel_id="acct")
            action = PolicyGate(cfg.policy).apply(action)
            ledger.create_action(action)
            result = Executor(ledger, cfg).execute(action.action_id)
            self.assertTrue(result.dry_run)
            self.assertEqual(ledger.state(action.action_id), "dry_run_completed")
            self.assertEqual(result.payload["idempotency_key"], action.execution["idempotency_key"])

    def test_live_x_reply_blocked_until_readiness_flags(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = AppConfig()
            cfg.runtime.database_path = f"{td}/agent.sqlite3"
            ledger = ActionLedger(cfg.runtime.database_path)
            action = make_action(action_type="reply_to_post", platform="x", text="좋은 포인트네요", source_ids=["s1"], provenance=public_prov(), account_or_channel_id="acct", reply_to_post_id="post-1", mode="live")
            action = PolicyGate(cfg.policy).apply(action)
            ledger.create_action(action)
            ledger.transition(action.action_id, "approved_for_live", actor="owner")
            with self.assertRaises(AdapterError):
                Executor(ledger, cfg).execute(action.action_id)

    def test_source_to_draft_dry_run_wiki_e2e(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = AppConfig()
            cfg.runtime.database_path = f"{td}/agent.sqlite3"
            cfg.runtime.wiki_dir = f"{td}/wiki"
            ledger = ActionLedger(cfg.runtime.database_path)
            result = DraftPipeline(ledger, cfg).source_to_dry_run_to_wiki("A local-first AI tool shipped a safer workflow.")
            self.assertTrue(result["action_id"])
            self.assertTrue(result["preview"]["dry_run"])
            self.assertTrue((Path(td) / "wiki" / "drafts.md").exists())


if __name__ == "__main__":
    unittest.main()
