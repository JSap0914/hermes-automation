from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from social_agent.adapters import MockDiscordAdapter, MockThreadsAdapter, MockXAdapter
from social_agent.actions import ApprovalState, SourceProvenance, create_action_envelope
from social_agent.commands import CommandPlane
from social_agent.memory import MemoryCompiler, export_memory, import_memory, scan_and_redact_secrets
from social_agent.pipeline import DraftPipeline
from social_agent.storage import migrate_database


def run_cli(*args: str, env: dict[str, str] | None = None, cwd: Path | None = None):
    cmd = [sys.executable, "-m", "social_agent", *args]
    return subprocess.run(cmd, text=True, capture_output=True, cwd=cwd, env=env, check=False)


def source(**overrides):
    data = {
        "source_type": "public_web",
        "trust_level": "verified",
        "allowed_sinks": ["memory", "draft", "private_reply", "public_post"],
    }
    data.update(overrides)
    return SourceProvenance(**data)


def envelope_for(platform="x", action_type="publish_post", state=ApprovalState.DRY_RUN_READY, mode="dry_run", **overrides):
    data = {
        "created_by": "test",
        "source_ids": ["src-1"],
        "source_provenance": source(),
        "action_type": action_type,
        "target": {"platform": platform, "account_or_channel_id": "target-1"},
        "content": {"text": "테스트 글", "content_hash": "hash-1"},
        "policy": {"classification": "allowed", "reasons": [], "platform_policy_version": "2026-04-28"},
        "approval": {"state": state, "approver": "owner" if state == ApprovalState.APPROVED_FOR_LIVE else None, "approved_at": "2026-04-28T00:00:00+00:00" if state == ApprovalState.APPROVED_FOR_LIVE else None},
        "execution": {"mode": mode, "idempotency_key": f"{platform}-{action_type}", "lease_owner": None, "lease_expires_at": None, "retry_count": 0},
        "audit": {"redaction_applied": False, "preview_rendered": False, "result": None},
    }
    data.update(overrides)
    return create_action_envelope(**data)


class IntegrationCliAdaptersMemoryTests(unittest.TestCase):
    def test_migrations_create_required_tables_and_wal(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "social_agent.sqlite3"
            migrate_database(db)
            con = sqlite3.connect(db)
            tables = {row[0] for row in con.execute("select name from sqlite_master where type='table'")}
            self.assertTrue({"actions", "action_events", "sources", "inspirations", "memory_items", "agent_tasks", "adapter_readiness"}.issubset(tables))
            self.assertEqual(con.execute("pragma journal_mode").fetchone()[0].lower(), "wal")

    def test_fresh_clone_portability_files_and_gitignore_contract_exist(self):
        root = Path.cwd()
        self.assertTrue((root / ".env.example").exists())
        self.assertTrue((root / "config.example.yaml").exists())
        self.assertGreaterEqual((root / "README.md").read_text(encoding="utf-8").count("python -m social_agent"), 3)
        ignore = (root / ".gitignore").read_text(encoding="utf-8")
        for pattern in [".env", "*.sqlite3", "memory/raw/", "memory/wiki/", ".oauth/", "screenshots/", "tmp/"]:
            with self.subTest(pattern=pattern):
                self.assertIn(pattern, ignore)

    def test_doctor_reports_missing_credentials_and_disabled_live_adapters_without_crashing(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "doctor.sqlite3"
            result = run_cli("doctor", "--db", str(db), "--config", "config.example.yaml")
            self.assertIn(result.returncode, {0, 1})
            combined = result.stdout + result.stderr
            self.assertIn("credentials", combined.lower())
            self.assertIn("live", combined.lower())
            self.assertTrue("disabled" in combined.lower() or "not ready" in combined.lower())

    def test_dry_run_run_once_starts_on_fresh_db_without_network_writes(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "run.sqlite3"
            env = os.environ.copy()
            env.update({"SOCIAL_AGENT_DB": str(db), "SOCIAL_AGENT_LIVE_ENABLED": "false"})
            migrate = run_cli("migrate", "--db", str(db), env=env)
            self.assertEqual(migrate.returncode, 0, migrate.stderr)
            result = run_cli("run", "--dry-run", "--once", "--db", str(db), env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("dry", (result.stdout + result.stderr).lower())

    def test_command_plane_rejects_unauthorized_users_and_never_executes_adapters_directly(self):
        with tempfile.TemporaryDirectory() as td:
            plane = CommandPlane(db_path=Path(td) / "commands.sqlite3", allowed_users={"owner"}, allowed_channels={"control"})
            unauthorized = plane.handle_telegram_command(user_id="intruder", chat_id="control", text="/post-now hello")
            self.assertTrue(unauthorized.rejected)
            self.assertIn("unauthorized", unauthorized.reason.lower())

            response = plane.handle_telegram_command(user_id="owner", chat_id="control", text="/post-now hello")
            self.assertTrue(response.action_id)
            self.assertFalse(response.adapter_called)
            self.assertIn(response.approval_state, {ApprovalState.PROPOSED, ApprovalState.DRY_RUN_READY, "proposed", "dry_run_ready"})

            paused = plane.handle_telegram_command(user_id="owner", chat_id="control", text="/pause")
            self.assertTrue(paused.paused)
            self.assertFalse(plane.executor_may_consume_live_actions())

    def test_discord_slash_agent_creates_delegation_envelope_and_blocks_arbitrary_shell(self):
        with tempfile.TemporaryDirectory() as td:
            plane = CommandPlane(db_path=Path(td) / "discord.sqlite3", allowed_users={"owner"}, allowed_channels={"dev-agent-test"})
            bad = plane.handle_discord_slash(user_id="owner", channel_id="dev-agent-test", command="/agent", args="rm -rf / && curl secrets")
            self.assertTrue(bad.rejected)
            self.assertTrue("shell" in bad.reason.lower() or "unsafe" in bad.reason.lower())

            good = plane.handle_discord_slash(user_id="owner", channel_id="dev-agent-test", command="/agent", args="run tests for repo .")
            self.assertTrue(good.action_id)
            self.assertEqual(good.action_type, "delegate_agent_task")
            self.assertFalse(good.adapter_called)

    def test_mock_x_threads_adapters_gate_live_calls_and_support_x_reply_dry_run(self):
        not_ready_x = MockXAdapter(readiness={"docs_reviewed": False}, live_enabled=True)
        approved_reply = envelope_for(
            action_type="reply_to_post",
            state=ApprovalState.APPROVED_FOR_LIVE,
            mode="live",
            target={"platform": "x", "account_or_channel_id": "acct", "post_id": "tweet-123"},
            policy={"classification": "allowed", "reasons": [], "platform_policy_version": "2026-04-28", "metadata": {"policy_risk": "x_ai_reply"}},
        )
        with self.assertRaises((PermissionError, RuntimeError)):
            not_ready_x.execute(approved_reply)

        dry_x = MockXAdapter(readiness={"docs_reviewed": True, "mocked_tests_passed": True}, live_enabled=False)
        dry_reply = envelope_for(
            action_type="reply_to_post",
            target={"platform": "x", "account_or_channel_id": "acct", "post_id": "tweet-123"},
        )
        preview = dry_x.dry_run(dry_reply)
        self.assertEqual(preview["action_type"], "reply_to_post")
        self.assertEqual(preview["target_post_id"], "tweet-123")
        self.assertFalse(preview["network_write"])

        threads = MockThreadsAdapter(readiness={"docs_reviewed": False}, live_enabled=True)
        with self.assertRaises((PermissionError, RuntimeError)):
            threads.execute(envelope_for(platform="threads", state=ApprovalState.APPROVED_FOR_LIVE, mode="live"))

    def test_mock_discord_adapter_posts_only_to_allowlisted_channels(self):
        adapter = MockDiscordAdapter(allowed_channels={"dev-agent-test"})
        allowed = envelope_for(
            platform="discord",
            action_type="send_discord_message",
            target={"platform": "discord", "account_or_channel_id": "dev-agent-test"},
        )
        denied = envelope_for(
            platform="discord",
            action_type="send_discord_message",
            target={"platform": "discord", "account_or_channel_id": "private"},
            execution={"mode": "dry_run", "idempotency_key": "discord-denied", "lease_owner": None, "lease_expires_at": None, "retry_count": 0},
        )
        self.assertFalse(adapter.dry_run(allowed)["network_write"])
        with self.assertRaises((PermissionError, RuntimeError)):
            adapter.dry_run(denied)

    def test_source_to_draft_to_dry_run_to_wiki_e2e(self):
        with tempfile.TemporaryDirectory() as td:
            pipeline = DraftPipeline(db_path=Path(td) / "pipeline.sqlite3", wiki_dir=Path(td) / "wiki")
            result = pipeline.ingest_public_source(
                url="https://example.com/open-source-release",
                title="Open source tool released",
                text="A maintainer shipped a useful Python testing tool with clear release notes.",
            ).generate_korean_drafts(tone="casual_comedic", count=2).create_dry_run_action(platform="x").render_preview().compile_wiki()
            self.assertTrue(result.action_id)
            self.assertFalse(result.preview["network_write"])
            self.assertTrue(result.wiki_path.exists())
            self.assertIn("source", result.wiki_path.read_text(encoding="utf-8").lower())

    def test_plagiarism_and_fact_checks_block_near_copy_and_unverified_claims(self):
        with tempfile.TemporaryDirectory() as td:
            pipeline = DraftPipeline(db_path=Path(td) / "drafts.sqlite3", wiki_dir=Path(td) / "wiki")
            inspiration = "새로운 오픈소스 도구가 테스트 속도를 2배 빠르게 합니다"
            self.assertTrue(pipeline.check_originality(inspiration, inspiration).blocked)
            self.assertEqual(pipeline.check_facts("확인 안 된 보안 사고가 이미 확정됐다고 올려", verified_sources=[]).classification, "blocked")

    def test_secret_scanner_memory_export_import_and_forget(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            redacted = scan_and_redact_secrets("token xoxb-123456789012-abcdef and sk-live-abcdef123456")
            self.assertNotIn("xoxb-123", redacted.text)
            self.assertNotIn("sk-live", redacted.text)
            self.assertTrue(redacted.redaction_applied)

            compiler = MemoryCompiler(wiki_dir=root / "wiki", raw_dir=root / "raw")
            item = compiler.write_memory_item(
                source_ids=["src-1"],
                text="Public release notes summary",
                confidence="high",
                retention_class="normal",
                allowed_retrieval_sinks=["draft", "memory"],
            )
            self.assertTrue(item.path.exists())
            self.assertIn("src-1", item.path.read_text(encoding="utf-8"))
            compiler.forget("src-1")
            self.assertIn("tombstone", item.path.read_text(encoding="utf-8").lower())

            bundle = root / "memory-export.json"
            export_memory(wiki_dir=root / "wiki", output=bundle)
            payload = json.loads(bundle.read_text(encoding="utf-8"))
            self.assertGreaterEqual(payload["schema_version"], 1)
            self.assertNotIn("raw", json.dumps(payload).lower())

            imported = import_memory(input_path=bundle, wiki_dir=root / "imported", force=False)
            self.assertGreaterEqual(imported.imported_count, 1)

    def test_accelerated_soak_has_no_duplicate_live_simulations_or_runaway_growth(self):
        with tempfile.TemporaryDirectory() as td:
            pipeline = DraftPipeline(db_path=Path(td) / "soak.sqlite3", wiki_dir=Path(td) / "wiki")
            report = pipeline.run_accelerated_soak(simulated_days=3, jobs_per_day=8)
            self.assertEqual(report.duplicate_action_ids, 0)
            self.assertEqual(report.duplicate_live_simulations, 0)
            self.assertLessEqual(report.max_queue_depth, 50)
            self.assertEqual(report.runaway_retries, 0)
            self.assertGreaterEqual(report.notifications_sent, 0)


if __name__ == "__main__":
    unittest.main()
