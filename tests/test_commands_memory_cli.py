import json
import subprocess
import sys
import tempfile
import unittest

from social_agent.commands import CommandContext, CommandError, CommandPlane, DiscordAgentManager
from social_agent.config import AppConfig
from social_agent.ledger import ActionLedger
from social_agent.memory import MemoryError, WikiMemory, redact_secrets


def cfg_for(td):
    cfg = AppConfig()
    cfg.runtime.database_path = f"{td}/agent.sqlite3"
    cfg.runtime.wiki_dir = f"{td}/wiki"
    cfg.adapters["discord"].allowed_channels = ["dev-agent-test"]
    cfg.adapters["discord"].allowed_users = ["owner"]
    cfg.adapters["telegram"].owner_ids = ["owner"]
    return cfg


class CommandsMemoryCliTests(unittest.TestCase):
    def test_command_plane_authorization_and_post_now_creates_proposal(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_for(td)
            ledger = ActionLedger(cfg.runtime.database_path)
            plane = CommandPlane(ledger, cfg)
            self.assertEqual(plane.handle(CommandContext("telegram", "intruder"), "/status")["error"], "unauthorized")
            result = plane.handle(CommandContext("telegram", "owner"), "/post-now hello")
            self.assertTrue(result["ok"])
            self.assertEqual(ledger.state(result["action_id"]), "dry_run_ready")

    def test_discord_agent_rejects_shell_and_path_traversal(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = cfg_for(td)
            ledger = ActionLedger(cfg.runtime.database_path)
            manager = DiscordAgentManager(ledger, cfg)
            with self.assertRaises(CommandError):
                manager.create_task("fix bug && rm -rf /", user_id="owner", channel_id="dev-agent-test")
            with self.assertRaises(CommandError):
                manager.create_task("edit ../secrets", user_id="owner", channel_id="dev-agent-test")
            action_id = manager.create_task("summarize failing tests in repo", user_id="owner", channel_id="dev-agent-test")
            self.assertEqual(ledger.state(action_id), "dry_run_ready")

    def test_memory_redacts_and_import_refuses_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            text, changed = redact_secrets("token sk-abcdefghijklmnop")
            self.assertTrue(changed)
            self.assertIn("REDACTED", text)
            wiki = WikiMemory(f"{td}/wiki")
            page = wiki.write_summary("voice", "safe summary sk-abcdefghijklmnop", source_ids=["s1"])
            self.assertNotIn("sk-", page.read_text())
            bundle = f"{td}/bundle.json"
            with open(bundle, "w", encoding="utf-8") as f:
                json.dump({"schema_version": 1, "wiki_pages": {"bad.md": "TOKEN=secret"}}, f)
            with self.assertRaises(MemoryError):
                wiki.import_bundle(bundle)

    def test_cli_migrate_doctor_and_run_once(self):
        with tempfile.TemporaryDirectory() as td:
            db = f"{td}/agent.sqlite3"
            env = {"SOCIAL_AGENT_DB": db, "PYTHONPATH": "src"}
            migrate = subprocess.run([sys.executable, "-m", "social_agent", "migrate"], cwd=".", env=env, text=True, capture_output=True, check=True)
            self.assertTrue(json.loads(migrate.stdout)["ok"])
            doctor = subprocess.run([sys.executable, "-m", "social_agent", "doctor", "--json"], cwd=".", env=env, text=True, capture_output=True, check=True)
            self.assertTrue(json.loads(doctor.stdout)["ok"])
            run = subprocess.run([sys.executable, "-m", "social_agent", "run", "--dry-run", "--once"], cwd=".", env={**env, "SOCIAL_AGENT_DB": f"{td}/run.sqlite3"}, text=True, capture_output=True, check=True)
            self.assertTrue(json.loads(run.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
