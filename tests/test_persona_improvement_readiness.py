import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from social_agent.config import AppConfig, PersonaConfig
from social_agent.doctor import run_doctor
from social_agent.improvement import ImprovementError, ImprovementProposalStore, OutcomeCollector
from social_agent.ledger import ActionLedger
from social_agent.models import ActionType, ApprovalState, Sink, SourceProvenance, SourceType, TrustLevel, make_action
from social_agent.persona import render_persona_prompt
from social_agent.pipeline import DraftPipeline


def public_provenance():
    return SourceProvenance(SourceType.PUBLIC_WEB, TrustLevel.VERIFIED, (Sink.MEMORY, Sink.DRAFT, Sink.PUBLIC_POST))


class PersonaImprovementReadinessTests(unittest.TestCase):
    def test_persona_prompt_redacts_voice_guide_and_tags_drafts(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = AppConfig(database_path=Path(td) / "social.sqlite3")
            cfg.persona = PersonaConfig(voice_guide_path=str(Path(td) / "voice-guide.md"), version="v-test")
            Path(cfg.persona.voice_guide_path).write_text("use concise jokes but never expose sk-secret123456", encoding="utf-8")

            prompt = render_persona_prompt(cfg, platform="x")
            self.assertEqual(prompt["version"], "v-test")
            self.assertIn("platform_override[x]", prompt["prompt_context"])
            self.assertIn("[REDACTED_SECRET]", prompt["prompt_context"])

            pipeline = DraftPipeline(config=cfg)
            result = pipeline.ingest_public_source(url="https://example.com", title="Hermes", text="source").generate_korean_drafts(tone="casual_comedic", count=1).create_dry_run_action(platform="x")
            self.assertEqual(result.envelope.metadata["persona_version"], "v-test")
            self.assertTrue(result.envelope.metadata["persona_digest"])

    def test_outcome_learning_is_staged_and_requires_ledgered_promotion(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "social.sqlite3")
            env = make_action(action_type=ActionType.PUBLISH_POST, platform="x", text="hello", source_ids=["src"], provenance=public_provenance(), account_or_channel_id="x-main")
            ledger.create_action(env, actor="test")
            ledger.transition(env.action_id, ApprovalState.DRY_RUN_COMPLETED, actor="test", result={"remote_id": None})

            outcome = OutcomeCollector(ledger).record(action_id=env.action_id, metrics={"score": 1, "token": "secret-value"}, notes="good sk-secret123456")
            store = ImprovementProposalStore(ledger, proposal_dir=Path(td) / "proposals", voice_guide_path=Path(td) / "voice-guide.md")
            proposal = store.propose_from_outcomes(title="test-learning")
            self.assertEqual(proposal.status, "proposed")
            self.assertIn(outcome.outcome_id, proposal.evidence["outcome_ids"])
            self.assertFalse((Path(td) / "voice-guide.md").exists())

            with self.assertRaises(ImprovementError):
                store.promote(proposal.proposal_id, ledger_action_id=env.action_id)

            promotion_id = store.create_promotion_action(proposal.proposal_id)
            ledger.transition(promotion_id, ApprovalState.DRY_RUN_COMPLETED, actor="owner", result={"reviewed": True})
            promoted = store.promote(proposal.proposal_id, ledger_action_id=promotion_id)
            self.assertEqual(promoted.status, "promoted")
            self.assertIn(proposal.proposal_id, (Path(td) / "voice-guide.md").read_text(encoding="utf-8"))


    def test_promotion_rejects_unrelated_memory_write_action(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "social.sqlite3")
            env = make_action(action_type=ActionType.PUBLISH_POST, platform="x", text="hello", source_ids=["src"], provenance=public_provenance(), account_or_channel_id="x-main")
            ledger.create_action(env, actor="test")
            ledger.transition(env.action_id, ApprovalState.DRY_RUN_COMPLETED, actor="test", result={"remote_id": None})
            OutcomeCollector(ledger).record(action_id=env.action_id, metrics={"score": 1}, notes="good")
            store = ImprovementProposalStore(ledger, proposal_dir=Path(td) / "proposals", voice_guide_path=Path(td) / "voice-guide.md")
            proposal = store.propose_from_outcomes(title="test-learning")

            unrelated = make_action(
                action_type=ActionType.AGENT_MEMORY_WRITE,
                target={"platform": "local", "account_or_channel_id": "other", "agent_name": "self_improvement"},
                text="unrelated memory write",
                source_ids=["other-source"],
                provenance=SourceProvenance(SourceType.LOCAL_NOTE, TrustLevel.UNKNOWN, (Sink.MEMORY,)),
                metadata={"improvement_proposal_id": "different", "target_path": str(Path(td) / "voice-guide.md")},
            )
            ledger.create_action(unrelated, actor="owner")
            ledger.transition(unrelated.action_id, ApprovalState.DRY_RUN_COMPLETED, actor="owner", result={"reviewed": True})

            with self.assertRaises(ImprovementError):
                store.promote(proposal.proposal_id, ledger_action_id=unrelated.action_id)
            self.assertFalse((Path(td) / "voice-guide.md").exists())

    def test_doctor_reports_persona_and_live_readiness_details(self):
        cfg = AppConfig()
        cfg.adapters["x"].enabled = True
        cfg.adapters["x"].live_enabled = True
        result = run_doctor(cfg)
        names = {check["name"]: check for check in result["checks"]}
        self.assertIn("persona_profile", names)
        self.assertIn("x_readiness", names)
        self.assertIn("codex_cli_provider", names)
        self.assertIn("manual_live_enable", names["x_readiness"]["detail"])
        self.assertFalse(result["ok"])

    def test_cli_persona_outputs_digest(self):
        completed = subprocess.run(
            ["python3", "-m", "social_agent", "persona", "--platform", "threads"],
            text=True,
            capture_output=True,
            check=False,
            env={"PYTHONPATH": "src"},
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["command"], "persona")
        self.assertTrue(payload["digest"])
        self.assertIn("platform_override[threads]", payload["prompt_context"])


if __name__ == "__main__":
    unittest.main()
