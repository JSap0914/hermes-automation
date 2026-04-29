import tempfile
import unittest
from pathlib import Path

from social_agent.adapters import FakeSocialHttpTransport, InstagramOfficialAdapter, XOfficialAdapter, AdapterError
from social_agent.config import AdapterConfig
from social_agent.ledger import ActionLedger, LedgerError
from social_agent.memory import WikiMemoryProvider
from social_agent.messaging import InboundMessage, MessagingControlPlane
from social_agent.models import ActionType, ApprovalState, Platform, Sink, SourceProvenance, SourceType, Target, TrustLevel, make_action
from social_agent.orchestrator import FakeClaudeCliProvider, FakeCodexCliProvider, FakeHermesGateway, ProviderSecurityError
from social_agent.research import InsaneSearchSandbox, SafePublicResearchProvider
from social_agent.policy import PolicyGate


def public_prov():
    return SourceProvenance(SourceType.PUBLIC_WEB, TrustLevel.VERIFIED, [Sink.MEMORY, Sink.DRAFT, Sink.PUBLIC_POST])


class HermesFirstTests(unittest.TestCase):
    def test_fake_hermes_gateway_creates_ledgered_digest_artifact_result(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            gateway = FakeHermesGateway(ledger, artifact_dir=Path(td) / "artifacts")
            task_id = gateway.create_task("research hello sk-secret123456", ["research", "draft"], public_prov(), "owner", credential_profile_id="codex-local")
            result = gateway.run_task(task_id)
            self.assertEqual(result["status"], "completed")
            self.assertTrue(result["artifact_paths"])
            why = ledger.why(result["action_id"])
            self.assertEqual(why["provider"]["provider_name"], "hermes")
            self.assertEqual(why["provider"]["credential_profile_id"], "codex-local")
            action = ledger.get_action(result["action_id"])
            self.assertNotIn("sk-secret", action.content.text)

    def test_provider_profile_rejects_raw_secret_values(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            with self.assertRaises(ProviderSecurityError):
                FakeCodexCliProvider(ledger, profile_id="sk-live-abcdef1234567890")
            provider = FakeClaudeCliProvider(ledger, profile_id="claude-local")
            self.assertFalse(provider.provider_metadata()["stores_raw_secret"])

    def test_brain_task_without_ledger_record_cannot_run(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            gateway = FakeHermesGateway(ledger, artifact_dir=Path(td) / "artifacts")
            with self.assertRaises(LedgerError):
                gateway.run_task("missing-task")

    def test_memory_provider_ledger_gates_hermes_origin_writes_and_searches_by_sink(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            provider = WikiMemoryProvider(wiki_dir=Path(td) / "wiki", ledger=ledger)
            item = provider.write_memory_item(source_ids=["src-1"], text="public note token=secretvalue123", confidence="high", retention_class="normal", allowed_retrieval_sinks=["memory", "draft"], origin="hermes")
            text = item.path.read_text(encoding="utf-8")
            self.assertIn("[REDACTED_SECRET]", text)
            self.assertEqual(ledger.status().get("dry_run_ready"), 1)
            self.assertTrue(provider.search_memory("public note", sink="draft"))

    def test_research_provider_records_public_provenance_and_sandbox_disabled(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            provider = SafePublicResearchProvider(ledger)
            result = provider.ingest(url="https://example.com/a", title="A", text="source text")
            self.assertEqual(result.trust_level, "unverified")
            self.assertEqual(ledger.status()["sources"], 1)
            with self.assertRaises(PermissionError):
                InsaneSearchSandbox(ledger).search("bypass")
            with self.assertRaises(ValueError):
                InsaneSearchSandbox(ledger, enabled=True, allow_bypass_modes=True)

    def test_messaging_normalizes_to_control_command_without_adapter_write(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            plane = MessagingControlPlane(ledger, allowed_users={"owner"}, allowed_channels={"control"})
            denied = plane.handle_inbound(InboundMessage("telegram", "intruder", "control", "/status"))
            self.assertTrue(denied.rejected)
            accepted = plane.handle_inbound(InboundMessage("telegram", "owner", "control", "/research topic"))
            self.assertTrue(accepted.accepted)
            self.assertFalse(accepted.adapter_called)
            env = ledger.get_action(accepted.action_id)
            self.assertEqual(env.action_type, ActionType.CONTROL_COMMAND)

    def test_official_adapters_dry_run_and_live_readiness_gate(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            env = make_action(action_type=ActionType.PUBLISH_POST, platform=Platform.X, text="safe post", source_ids=["src"], provenance=public_prov(), account_or_channel_id="acct", mode="live", state=ApprovalState.APPROVED_FOR_LIVE, metadata={"correlation_id": "corr-1"})
            ledger.create_action(env)
            transport = FakeSocialHttpTransport()
            not_ready = XOfficialAdapter(ledger, AdapterConfig(enabled=True, live_enabled=True, readiness={"docs_reviewed": False}), transport=transport)
            with self.assertRaises(AdapterError):
                not_ready.execute(env)
            ready_flags = {k: True for k in AdapterConfig().readiness}
            ready = XOfficialAdapter(ledger, AdapterConfig(enabled=True, live_enabled=True, readiness=ready_flags), transport=transport)
            result = ready.execute(env)
            self.assertTrue(result["network_write"])
            self.assertEqual(transport.write_count, 1)

            ig = make_action(action_type=ActionType.PUBLISH_POST, platform=Platform.INSTAGRAM, text="safe image caption", source_ids=["src"], provenance=public_prov(), account_or_channel_id="ig-acct")
            ledger.create_action(ig)
            preview = InstagramOfficialAdapter(ledger, AdapterConfig(enabled=True), transport=FakeSocialHttpTransport()).render_preview(ig)
            self.assertTrue(preview.dry_run)
            self.assertFalse(preview.payload["network_write"])


if __name__ == "__main__":
    unittest.main()
