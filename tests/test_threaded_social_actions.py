import tempfile
import unittest
from pathlib import Path

from social_agent.adapters import AdapterError, Executor, FakeSocialHttpTransport
from social_agent.config import AdapterConfig, AppConfig
from social_agent.ledger import ActionLedger
from social_agent.models import ApprovalState, Platform
from social_agent.threading import SocialThreadPlanner

def ready_config(profile: str) -> AdapterConfig:
    return AdapterConfig(
        enabled=True,
        live_enabled=True,
        credential_profile_id=profile,
        artifact_dir="memory/artifacts/threaded-test",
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


class ThreadedSocialActionTests(unittest.TestCase):
    def test_x_thread_dry_run_creates_ordered_ledger_group_without_network_writes(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "social.sqlite3")
            planner = SocialThreadPlanner(ledger)
            plan = planner.create_thread(
                platform=Platform.X,
                account_id="x-main",
                texts=["첫 번째 글", "두 번째 글", "세 번째 글"],
                source_ids=["src-thread"],
                created_by="owner",
                mode="dry_run",
            )

            self.assertEqual(plan.platform, "x")
            self.assertEqual(plan.total, 3)
            self.assertEqual([item.sequence_index for item in plan.items], [0, 1, 2])
            self.assertEqual(ledger.group_status(plan.group_id)["states"], {"dry_run_ready": 3})

            cfg = AppConfig(database_path=Path(td) / "social.sqlite3")
            cfg.adapters["x"] = ready_config("x-profile")
            executor = Executor(ledger, cfg)
            results = executor.execute_group(plan.group_id)

            self.assertEqual(len(results), 3)
            self.assertTrue(all(result.dry_run for result in results))
            self.assertEqual(executor.x.transport.write_count, 0)
            group = ledger.get_action_group(plan.group_id)
            self.assertEqual([item["action_type"] for item in group["items"]], ["publish_post", "reply_to_post", "reply_to_post"])
            self.assertEqual(group["items"][1]["metadata"]["predecessor_action_id"], group["items"][0]["action_id"])
            self.assertEqual(group["items"][2]["metadata"]["predecessor_action_id"], group["items"][1]["action_id"])
            for item in group["items"]:
                preview = ledger.why(item["action_id"])["adapter_result"]
                self.assertFalse(preview["network_write"])
                self.assertEqual(preview["thread_group_id"], plan.group_id)

    def test_live_thread_resolves_previous_remote_id_and_blocks_orphans(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "social.sqlite3")
            planner = SocialThreadPlanner(ledger)
            plan = planner.create_thread(
                platform="threads",
                account_id="threads-main",
                texts=["root", "child"],
                source_ids=["src-thread"],
                created_by="owner",
                mode="live",
            )
            cfg = AppConfig(database_path=Path(td) / "social.sqlite3")
            cfg.adapters["threads"] = ready_config("threads-profile")
            executor = Executor(ledger, cfg)
            executor.threads.transport = FakeSocialHttpTransport(json_body={"id": "remote-root"})

            for item in plan.items:
                ledger.transition(item.action_id, ApprovalState.APPROVED_FOR_LIVE, approver="owner")

            first = executor.execute(plan.items[0].action_id)
            self.assertEqual(first.remote_id, "remote-root")
            executor.threads.transport.json_body = {"id": "remote-child"}
            second = executor.execute(plan.items[1].action_id)

            self.assertEqual(second.remote_id, "remote-child")
            self.assertEqual(len(executor.threads.transport.calls), 2)
            self.assertEqual(executor.threads.transport.calls[1]["payload"]["reply_to_post_id"], "remote-root")

            orphan = planner.create_thread(
                platform="x",
                account_id="x-main",
                texts=["root", "orphan"],
                source_ids=["src-thread"],
                mode="live",
            )
            cfg.adapters["x"] = ready_config("x-profile")
            executor = Executor(ledger, cfg)
            for item in orphan.items:
                ledger.transition(item.action_id, ApprovalState.APPROVED_FOR_LIVE, approver="owner")
            with self.assertRaisesRegex(AdapterError, "predecessor"):
                executor.execute(orphan.items[1].action_id)
            self.assertEqual(executor.x.transport.write_count, 0)

    def test_multi_platform_campaign_requires_all_dry_run_previews_before_live_group(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "social.sqlite3")
            planner = SocialThreadPlanner(ledger)
            campaign = planner.create_campaign(
                posts={"x": ["x root", "x child"], "threads": ["threads root", "threads child"]},
                account_ids={"x": "x-main", "threads": "threads-main"},
                source_ids=["src-campaign"],
                mode="dry_run",
            )
            cfg = AppConfig(database_path=Path(td) / "social.sqlite3")
            cfg.adapters["x"] = ready_config("x-profile")
            cfg.adapters["threads"] = ready_config("threads-profile")
            executor = Executor(ledger, cfg)

            with self.assertRaisesRegex(AdapterError, "dry-run previews"):
                executor.approve_group_for_live(campaign.group_id, approver="owner")

            executor.execute_group(campaign.group_id)
            approved = executor.approve_group_for_live(campaign.group_id, approver="owner")
            self.assertEqual(approved, 4)
            self.assertEqual(ledger.group_status(campaign.group_id)["states"], {"approved_for_live": 4})


if __name__ == "__main__":
    unittest.main()
