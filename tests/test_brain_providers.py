import json
import tempfile
import unittest
from pathlib import Path

from social_agent.brain import BrainProviderError, ClaudeCliProvider, CodexCliProvider, FakeHermesGateway, FakeProcessRunner, HermesGateway, ProcessResult
from social_agent.ledger import ActionLedger
from social_agent.models import ApprovalState


class BrainProviderTests(unittest.TestCase):
    def test_codex_cli_provider_uses_stdin_and_stores_profile_not_secret(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            runner = FakeProcessRunner([ProcessResult(0, "draft result sk-abcdefghijklmnop", "")])
            provider = CodexCliProvider(ledger, command=("codex", "exec"), profile_id="codex-local", runner=runner, artifact_dir=Path(td) / "artifacts")

            task = provider.create_task("draft with secret sk-abcdefghijklmnop", ["research.safe"], requester="tester")
            result = provider.run_task(task.task_id)

            self.assertEqual(result.status, "completed")
            self.assertEqual(ledger.state(task.action_id), "dry_run_completed")
            invocation = runner.invocations[0]
            self.assertNotIn("draft with secret", " ".join(invocation["argv"]))
            self.assertIn("[REDACTED_SECRET]", invocation["input_text"])
            why = ledger.why(task.action_id)
            self.assertEqual(why["provider_tasks"][0]["credential_profile_id"], "codex-local")
            self.assertEqual(why["provider_tasks"][0]["allowed_tools"], ["research.safe"])
            artifact_text = Path(result.artifact_paths[0]).read_text(encoding="utf-8")
            self.assertIn("[REDACTED_SECRET]", artifact_text)
            with ledger.connect() as conn:
                dump = "\n".join(str(row[0]) for row in conn.execute("SELECT envelope_json FROM actions"))
            self.assertNotIn("sk-abcdefghijklmnop", dump)

    def test_provider_profile_rejects_raw_token_shapes(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            with self.assertRaises(BrainProviderError):
                ClaudeCliProvider(ledger, profile_id="OAUTH_TOKEN=secret")

    def test_hermes_gateway_passes_only_sanitized_tool_allowlist(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            runner = FakeProcessRunner([ProcessResult(0, "ok", "")])
            gateway = HermesGateway(ledger, command=("hermes", "run"), profile_id="hermes-local", runner=runner, artifact_dir=Path(td) / "artifacts")
            task = gateway.create_task("do safe work", ["research.safe", "draft.post"], requester="tester")
            gateway.run_task(task.task_id)
            argv = runner.invocations[0]["argv"]
            self.assertEqual(argv.count("--allow-tool"), 2)
            self.assertIn("research.safe", argv)
            self.assertIn("draft.post", argv)
            with self.assertRaises(BrainProviderError):
                gateway.create_task("bad", ["tool;rm -rf /"], requester="tester")

    def test_brain_task_cannot_run_without_ledger_action(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            gateway = HermesGateway(ledger, runner=FakeProcessRunner(), artifact_dir=Path(td) / "artifacts")
            task = gateway.create_task("hello", [], requester="tester")
            with ledger.connect() as conn:
                conn.execute("DELETE FROM actions WHERE action_id=?", (task.action_id,))
            with self.assertRaises(BrainProviderError):
                gateway.run_task(task.task_id)

    def test_nonzero_cli_exit_blocks_action_and_keeps_digest_linked_artifact(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            runner = FakeProcessRunner([ProcessResult(2, "", "failed")])
            provider = CodexCliProvider(ledger, runner=runner, artifact_dir=Path(td) / "artifacts")
            task = provider.create_task("please run", [], requester="tester")
            result = provider.run_task(task.task_id)
            self.assertEqual(result.status, "blocked")
            self.assertEqual(ledger.state(task.action_id), ApprovalState.BLOCKED.value)
            why = ledger.why(task.action_id)
            self.assertEqual(why["provider_tasks"][0]["status"], "blocked")
            self.assertTrue(result.artifact_paths)
            self.assertTrue(result.result_digest)

    def test_fake_hermes_gateway_is_deterministic_without_live_cli(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "agent.sqlite3")
            gateway = FakeHermesGateway(ledger, response="fake draft", artifact_dir=Path(td) / "artifacts")
            task = gateway.create_task("draft", ["draft"], requester="tester")
            result = gateway.run_task(task.task_id)
            payload = json.loads(Path(result.artifact_paths[0]).read_text(encoding="utf-8"))
            self.assertEqual(payload["stdout"], "fake draft")
            self.assertFalse(any("hermes" == part for part in gateway.fake_runner.invocations[0]["argv"]))


if __name__ == "__main__":
    unittest.main()
