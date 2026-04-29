import tempfile
import unittest
from pathlib import Path

from social_agent.adapters import AdapterError, Executor, FakeSocialHttpTransport, OfficialInstagramAdapter, OfficialThreadsAdapter, OfficialXAdapter
from social_agent.config import AdapterConfig, AppConfig
from social_agent.ledger import ActionLedger
from social_agent.models import ApprovalState, Sink, SourceProvenance, SourceType, TrustLevel, make_action


def public_provenance():
    return SourceProvenance(SourceType.PUBLIC_WEB, TrustLevel.VERIFIED, (Sink.MEMORY, Sink.DRAFT, Sink.PUBLIC_POST))


def ready_config(profile: str = "profile-local-test") -> AdapterConfig:
    return AdapterConfig(
        enabled=True,
        live_enabled=True,
        credential_profile_id=profile,
        artifact_dir="memory/artifacts/test",
        readiness={
            "docs_reviewed": True,
            "scopes_documented": True,
            "mocked_tests_passed": True,
            "dry_run_preview_passed": True,
            "policy_wired": True,
            "rate_limits_configured": True,
            "idempotency_tests_passed": True,
            "manual_live_enable": True,
        },
    )


class OfficialSocialAdapterTests(unittest.TestCase):
    def make_action(self, *, platform: str, mode: str = "dry_run", state: ApprovalState | str | None = None, action_type: str = "publish_post"):
        return make_action(
            action_type=action_type,
            platform=platform,
            text=f"{platform} official adapter test",
            source_ids=["src-1"],
            provenance=public_provenance(),
            account_or_channel_id=f"{platform}-acct",
            reply_to_post_id="post-1" if action_type == "reply_to_post" else None,
            mode=mode,
            state=state,
        )

    def test_official_adapters_render_dry_run_without_fake_http_calls(self):
        adapters = [
            OfficialXAdapter(config=ready_config("x-profile")),
            OfficialThreadsAdapter(config=ready_config("threads-profile")),
            OfficialInstagramAdapter(config=ready_config("instagram-profile")),
        ]
        for adapter in adapters:
            with self.subTest(platform=adapter.name):
                envelope = self.make_action(platform=adapter.name)
                preview = adapter.dry_run(envelope)
                self.assertTrue(preview["dry_run"])
                self.assertTrue(preview["preview"])
                self.assertFalse(preview["network_write"])
                self.assertTrue(preview["official_api"])
                self.assertEqual(preview["credential_profile_id"], f"{adapter.name}-profile")
                self.assertEqual(adapter.transport.calls, [])

    def test_live_execution_requires_a_ledger_record_even_when_ready(self):
        adapter = OfficialXAdapter(config=ready_config("x-profile"))
        envelope = self.make_action(platform="x", mode="live", state=ApprovalState.APPROVED_FOR_LIVE)

        with self.assertRaisesRegex(AdapterError, "ledger"):
            adapter.execute(envelope)

        self.assertEqual(adapter.transport.calls, [])

    def test_live_execution_names_missing_readiness_gate_and_does_not_call_transport(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "social.sqlite3")
            config = ready_config("threads-profile")
            config.readiness["rate_limits_configured"] = False
            adapter = OfficialThreadsAdapter(ledger=ledger, config=config)
            envelope = self.make_action(platform="threads", mode="live")
            ledger.create_action(envelope)
            approved = ledger.transition(envelope.action_id, ApprovalState.APPROVED_FOR_LIVE, approver="owner")

            with self.assertRaisesRegex(AdapterError, "rate_limits_configured"):
                adapter.execute(approved)

            self.assertEqual(adapter.transport.calls, [])

    def test_live_execution_uses_fake_http_once_after_ledger_and_readiness_gates(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "social.sqlite3")
            transport = FakeSocialHttpTransport(json_body={"id": "ig-remote-1"})
            adapter = OfficialInstagramAdapter(ledger=ledger, config=ready_config("instagram-profile"), transport=transport)
            envelope = self.make_action(platform="instagram", mode="live")
            ledger.create_action(envelope)
            approved = ledger.transition(envelope.action_id, ApprovalState.APPROVED_FOR_LIVE, approver="owner")

            result = adapter.execute(approved)

            self.assertFalse(result["dry_run"])
            self.assertTrue(result["network_write"])
            self.assertEqual(result["remote_id"], "ig-remote-1")
            self.assertEqual(len(transport.calls), 1)
            self.assertEqual(transport.calls[0]["headers"]["Idempotency-Key"], approved.execution["idempotency_key"])
            self.assertEqual(transport.calls[0]["headers"]["X-Credential-Profile"], "instagram-profile")

    def test_executor_blocks_action_on_fake_http_failure(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = AppConfig(database_path=Path(td) / "social.sqlite3")
            cfg.adapters["x"] = ready_config("x-profile")
            ledger = ActionLedger(cfg.database_path)
            envelope = self.make_action(platform="x", mode="live")
            ledger.create_action(envelope)
            ledger.transition(envelope.action_id, ApprovalState.APPROVED_FOR_LIVE, approver="owner")
            executor = Executor(ledger, cfg)
            executor.x.transport = FakeSocialHttpTransport(status_code=503, json_body={"error": "remote secret body should not persist"})

            with self.assertRaisesRegex(AdapterError, "status 503"):
                executor.execute(envelope.action_id)

            self.assertEqual(ledger.state(envelope.action_id), "blocked")
            self.assertEqual(len(executor.x.transport.calls), 1)


if __name__ == "__main__":
    unittest.main()
