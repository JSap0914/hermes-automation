from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from social_agent.config import AppConfig, load_config
from social_agent.ledger import ActionLedger
from social_agent.memory import MemoryError, WikiMemoryProvider
from social_agent.messaging import AgentMessengerAdapter, HermesMessagingGateway, MessageEvent, MessagingError
from social_agent.models import ActionType
from social_agent.research import InsaneSearchSandboxProvider, ResearchError, SafePublicResearchProvider


class MemoryResearchMessagingProviderTests(unittest.TestCase):
    def test_agent_origin_memory_write_creates_ledgered_redacted_artifact(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            provider = WikiMemoryProvider(wiki_dir=Path(td) / "wiki", ledger=ledger)

            item = provider.write_memory_item(
                title="Hermes note",
                text="Remember this safe fact. token sk-abcdefghijklmnop",
                source_ids=["src-1"],
                confidence="high",
                retention_class="normal",
                allowed_retrieval_sinks=["memory", "draft"],
                origin="hermes",
            )

            self.assertTrue(item.path.exists())
            self.assertEqual(ledger.get_action(item.ledger_action_id).action_type, ActionType.AGENT_MEMORY_WRITE)
            self.assertEqual(ledger.state(item.ledger_action_id), "dry_run_completed")
            self.assertNotIn("sk-", item.path.read_text(encoding="utf-8"))
            self.assertEqual(len(provider.search_memory("safe fact", sink="draft")), 1)
            self.assertEqual(provider.search_memory("safe fact", sink="public_post"), [])

    def test_agent_memory_write_requires_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            provider = WikiMemoryProvider(wiki_dir=Path(td) / "wiki", ledger=None)
            with self.assertRaises(MemoryError):
                provider.write_memory_item(title="bad", text="from agent", source_ids=["src"], origin="hermes")

    def test_safe_research_provider_records_public_sources_and_rejects_private_or_secret_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            provider = SafePublicResearchProvider(
                ledger,
                search_backend=lambda query, limit: [{"url": "https://example.com/release", "title": "Release", "text": "public notes"}],
            )

            results = provider.search("release notes")
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].provenance.trust_level.value, "unverified")
            self.assertEqual(ledger.status()["sources"], 1)

            with self.assertRaises(ResearchError):
                SafePublicResearchProvider(ledger, provider_profile_id="token=secretvalue")
            with self.assertRaises(ResearchError):
                provider.ingest_public_source(url="file:///etc/passwd", title="bad", text="bad")
            with self.assertRaises(ResearchError):
                provider.ingest_public_source(url="http://localhost/admin", title="bad", text="bad")

    def test_insane_search_sandbox_disabled_and_bypass_modes_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            delegate = SafePublicResearchProvider(ledger)

            with self.assertRaises(ResearchError):
                InsaneSearchSandboxProvider(delegate).search("anything")
            with self.assertRaises(ResearchError):
                InsaneSearchSandboxProvider(delegate, enabled=True, allow_bypass_modes=True).search("anything")

    def test_messaging_inbound_normalizes_to_control_command_and_outbound_is_previewed(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = AppConfig(database_path=Path(td) / "agent.sqlite3")
            cfg.adapters["discord"].allowed_users = ["owner"]
            cfg.adapters["discord"].allowed_channels = ["control"]
            ledger = ActionLedger(cfg.runtime.database_path)
            gateway = HermesMessagingGateway(ledger, cfg, provider_profile_id="hermes-local", adapter_name="discord")

            rejected = gateway.ingest_event(MessageEvent("discord", "intruder", "control", "/status"))
            self.assertTrue(rejected.rejected)

            receipt = gateway.ingest_event(MessageEvent("discord", "owner", "control", "/status", message_id="m-1"))
            self.assertTrue(receipt.ok)
            env = ledger.get_action(receipt.action_id)
            self.assertEqual(env.action_type, ActionType.CONTROL_COMMAND)
            self.assertEqual(env.metadata["provider_profile_id"], "hermes-local")

            preview = gateway.preview_reply(action_id=receipt.action_id, text="status ok token sk-abcdefghijklmnop")
            self.assertTrue(preview.dry_run)
            self.assertFalse(preview.payload["network_write"])
            self.assertNotIn("sk-", preview.payload["text"])

            with self.assertRaises(MessagingError):
                gateway.send_private_reply(action_id=receipt.action_id, text="live reply")

    def test_agent_messenger_optional_paths_stay_disabled_and_token_extraction_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = AppConfig(database_path=Path(td) / "agent.sqlite3")
            ledger = ActionLedger(cfg.runtime.database_path)
            adapter = AgentMessengerAdapter(ledger, cfg, enabled=False)
            receipt = adapter.ingest_event(MessageEvent("discord", "owner", "dev-agent-test", "/status"))
            self.assertTrue(receipt.rejected)
            self.assertIn("disabled", receipt.reason)
            with self.assertRaises(MessagingError):
                AgentMessengerAdapter(ledger, cfg, allow_desktop_token_extraction=True)

    def test_config_keeps_unsafe_private_paths_disabled(self):
        cfg = load_config("config.example.yaml")
        self.assertFalse(cfg.research.allow_authenticated_scraping)
        self.assertFalse(cfg.research.allow_cookie_browsing)
        self.assertFalse(cfg.research.allow_bypass_modes)
        self.assertFalse(cfg.messaging.allow_desktop_token_extraction)
        self.assertFalse(cfg.experimental.experimental_cookie_write)


if __name__ == "__main__":
    unittest.main()
