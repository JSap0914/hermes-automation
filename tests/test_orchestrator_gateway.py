import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from social_agent.config import load_config
from social_agent.ledger import ActionLedger, LedgerError
from social_agent.models import ActionType, SourceProvenance, SourceType, Sink, TrustLevel
from social_agent.orchestrator import BrainProvider, FakeHermesGateway, OrchestratorGateway
from social_agent.storage import migrate_database


class OrchestratorGatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db = root / "ledger.sqlite3"
        self.artifacts = root / "artifacts"
        self.ledger = ActionLedger(self.db)
        self.gateway = FakeHermesGateway(self.ledger, artifact_dir=self.artifacts, provider_profile_id="fake-local-profile")
        self.provenance = SourceProvenance(SourceType.MANUAL_PROMPT, TrustLevel.UNKNOWN, (Sink.MEMORY, Sink.DRAFT, Sink.PRIVATE_REPLY))

    def tearDown(self):
        self.tmp.cleanup()

    def test_fake_gateway_implements_contracts_and_creates_ledger_linked_task(self):
        self.assertIsInstance(self.gateway, BrainProvider)
        self.assertIsInstance(self.gateway, OrchestratorGateway)

        task_id = self.gateway.create_task(
            "research release notes with API_KEY=supersecret123",
            ["ledger_gateway.create_action"],
            self.provenance,
            "owner",
        )
        with self.ledger.connect() as conn:
            task = conn.execute("SELECT * FROM agent_tasks WHERE task_id=?", (task_id,)).fetchone()
            action = conn.execute("SELECT * FROM actions WHERE action_id=?", (task["action_id"],)).fetchone()

        self.assertEqual(task["provider_name"], "fake_hermes")
        self.assertEqual(task["provider_profile_id"], "fake-local-profile")
        self.assertEqual(json.loads(task["allowed_tools_json"]), ["ledger_gateway.create_action"])
        self.assertEqual(action["action_type"], ActionType.AGENT_TOOL_CALL.value)
        self.assertNotIn("supersecret123", action["envelope_json"])
        self.assertIn("[REDACTED_SECRET]", action["envelope_json"])

    def test_direct_social_write_tool_is_denied_before_task_creation(self):
        with self.assertRaises(LedgerError):
            self.gateway.create_task("post now", ["x.publish_post"], self.provenance, "owner")
        with self.ledger.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM actions").fetchone()[0], 0)

    def test_run_task_requires_existing_ledger_action(self):
        migrate_database(self.db)
        with self.ledger.connect() as conn:
            conn.execute(
                """
                INSERT INTO agent_tasks(task_id, action_id, status, provider_name, provider_version, provider_profile_id,
                                        prompt_digest, allowed_tools_json, artifact_paths_json, provenance_json,
                                        requester, correlation_id, metadata_json, created_at, updated_at)
                VALUES ('orphan', 'missing-action', 'queued', 'fake_hermes', 'test', 'profile',
                        'digest', '[]', '[]', '{}', 'owner', 'corr', '{}',
                        strftime('%Y-%m-%dT%H:%M:%SZ','now'), strftime('%Y-%m-%dT%H:%M:%SZ','now'))
                """
            )
        with self.assertRaises(LedgerError):
            self.gateway.run_task("orphan")

    def test_run_task_records_only_artifact_paths_digests_and_why_metadata(self):
        task_id = self.gateway.create_task("draft a safe status update", ["ledger_gateway.record_artifact"], self.provenance, "owner")
        result = self.gateway.run_task(task_id)

        self.assertEqual(result.status, "completed")
        self.assertEqual(len(result.artifact_paths), 1)
        artifact_path = Path(result.artifact_paths[0])
        self.assertTrue(artifact_path.exists())
        artifact_payload = json.loads(artifact_path.read_text(encoding="utf-8"))
        self.assertEqual(artifact_payload["provider"]["provider_profile_id"], "fake-local-profile")
        self.assertNotIn("transcript", result.to_dict())

        artifacts = self.gateway.list_artifacts(task_id)
        self.assertEqual(artifacts[0].digest, result.result_digest)

        why = self.ledger.why(result.action_id)
        self.assertEqual(why["agent_task"]["provider_name"], "fake_hermes")
        self.assertEqual(why["agent_task"]["provider_profile_id"], "fake-local-profile")
        self.assertEqual(why["agent_task"]["allowed_tools"], ["ledger_gateway.record_artifact"])
        self.assertEqual(why["agent_task"]["artifact_paths"], list(result.artifact_paths))
        self.assertEqual(why["artifacts"][0]["digest"], result.result_digest)
        self.assertEqual(why["adapter_result"], {"artifact_paths": list(result.artifact_paths), "correlation_id": result.correlation_id, "result_digest": result.result_digest, "task_id": task_id})

    def test_config_sections_store_profile_ids_not_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.yaml"
            cfg_path.write_text(
                """
brain:
  provider: fake_hermes
  provider_profile_id: local-profile
providers:
  fake_hermes:
    enabled: true
    profile_id: local-profile
memory:
  provider: markdown_wiki
research:
  provider: public_sources
experimental:
  private_session_enabled: false
""",
                encoding="utf-8",
            )
            cfg = load_config(cfg_path)
            self.assertEqual(cfg.brain.provider_profile_id, "local-profile")
            self.assertEqual(cfg.provider("fake_hermes").profile_id, "local-profile")

            cfg_path.write_text(
                """
brain:
  provider_profile_id: sk-secret123456789
""",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_config(cfg_path)

    def test_schema_migration_adds_agent_metadata_columns_to_existing_database(self):
        old_schema = """
        CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
        CREATE TABLE agent_tasks (
          task_id TEXT PRIMARY KEY,
          action_id TEXT NOT NULL,
          status TEXT NOT NULL,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        """
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "old.sqlite3"
            con = sqlite3.connect(db)
            con.executescript(old_schema)
            con.commit()
            con.close()

            migrate_database(db)
            con = sqlite3.connect(db)
            columns = {row[1] for row in con.execute("PRAGMA table_info(agent_tasks)").fetchall()}
            tables = {row[0] for row in con.execute("select name from sqlite_master where type='table'")}
            con.close()

            for column in {"provider_name", "provider_version", "provider_profile_id", "prompt_digest", "result_digest", "allowed_tools_json", "artifact_paths_json", "correlation_id"}:
                self.assertIn(column, columns)
            self.assertIn("agent_artifacts", tables)


if __name__ == "__main__":
    unittest.main()
