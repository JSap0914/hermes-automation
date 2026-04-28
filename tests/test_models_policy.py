import unittest

from social_agent.ledger import ActionLedger, LedgerError
from social_agent.models import SourceProvenance, ValidationError, make_action
from social_agent.policy import PolicyGate


def public_prov():
    return SourceProvenance("public_web", "verified", ["memory", "draft", "public_post"], "https://example.com")


class ModelsPolicyTests(unittest.TestCase):
    def test_envelope_requires_hash_target_sink_and_source_ids(self):
        with self.assertRaises(ValidationError):
            make_action(action_type="publish_post", platform="x", text="hi", source_ids=[], provenance=public_prov(), account_or_channel_id="acct")
        private = SourceProvenance("private_dm", "unknown", ["memory", "draft"])
        with self.assertRaises(ValidationError):
            make_action(action_type="publish_post", platform="x", text="private", source_ids=["s1"], provenance=private, account_or_channel_id="acct")
        with self.assertRaises(ValidationError):
            make_action(action_type="reply_to_post", platform="x", text="reply", source_ids=["s1"], provenance=public_prov(), account_or_channel_id="acct")

    def test_policy_blocks_abuse_and_allows_casual_korean_profanity(self):
        gate = PolicyGate()
        blocked = make_action(action_type="publish_post", platform="x", text="election rumor says 확실히 망했다", source_ids=["s1"], provenance=public_prov(), account_or_channel_id="acct")
        self.assertEqual(gate.evaluate(blocked).classification, "blocked")

        casual = make_action(action_type="publish_post", platform="x", text="이 라이브러리 개웃기네 생산성 미쳤다", source_ids=["s1"], provenance=public_prov(), account_or_channel_id="acct")
        decision = gate.evaluate(casual)
        self.assertEqual(decision.classification, "allowed")
        self.assertTrue(decision.metadata["casual_profanity_allowed"])

    def test_x_reply_is_official_api_live_gated_and_bulk_rejected(self):
        reply = make_action(action_type="reply_to_post", platform="x", text="좋은 포인트네요", source_ids=["s1"], provenance=public_prov(), account_or_channel_id="acct", reply_to_post_id="post-1")
        decision = PolicyGate().evaluate(reply)
        self.assertEqual(decision.classification, "needs_human_approval")
        self.assertTrue(decision.metadata["official_api_required"])
        self.assertTrue(decision.metadata["live_gated"])

        bulk = make_action(action_type="reply_to_post", platform="x", text="좋은 포인트네요", source_ids=["s1"], provenance=public_prov(), account_or_channel_id="acct", reply_to_post_id="post-1", metadata={"bulk": True})
        self.assertEqual(PolicyGate().evaluate(bulk).classification, "blocked")

    def test_ledger_prevents_live_execution_without_approval(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(f"{td}/agent.sqlite3")
            action = make_action(action_type="publish_post", platform="x", text="safe post", source_ids=["s1"], provenance=public_prov(), account_or_channel_id="acct", mode="live")
            action = PolicyGate().apply(action)
            ledger.create_action(action)
            with self.assertRaises(LedgerError):
                ledger.transition(action.action_id, "executing")
            ledger.transition(action.action_id, "approved_for_live", actor="owner")
            ledger.transition(action.action_id, "executing")

    def test_policy_rejected_never_reaches_live_state(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(f"{td}/agent.sqlite3")
            action = make_action(action_type="publish_post", platform="x", text="delete account and change password", source_ids=["s1"], provenance=public_prov(), account_or_channel_id="acct", mode="live")
            action = PolicyGate().apply(action)
            self.assertEqual(action.state, "policy_rejected")
            ledger.create_action(action)
            with self.assertRaises(LedgerError):
                ledger.transition(action.action_id, "approved_for_live", actor="owner")


if __name__ == "__main__":
    unittest.main()
